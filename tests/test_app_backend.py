"""App backend logic that needs no Databricks or Postgres: access filtering, run linking."""

import pytest

from backend.access import AccessCache, is_no_access, probe_sql, readable_tables
from backend.runs import VersionIndex, attach, runs_query, tables_to_check


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class SqlFail(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


def test_probe_sql_quotes_and_rejects_bad_names():
    assert probe_sql("sandbox.recon_test.orders") == (
        "SELECT 1 FROM `sandbox`.`recon_test`.`orders` WHERE 1 = 0"
    )
    for bad in ["a.b", "a.b.c.d", "a.b.c; DROP TABLE x", "a.`b`.c"]:
        with pytest.raises(ValueError):
            probe_sql(bad)


def test_readable_tables_filters_caches_and_fails_closed():
    calls = []

    def probe(t):
        calls.append(t)
        if t == "c.s.secret":
            raise SqlFail("[INSUFFICIENT_PERMISSIONS] User does not have SELECT on Table")
        if t == "c.s.flaky":
            raise SqlFail("warehouse unavailable")

    clock = Clock()
    cache = AccessCache(300, clock)
    warnings: list[str] = []
    ok = readable_tables("u", ["c.s.open", "C.S.Secret", "c.s.flaky"], probe, cache, warnings)
    assert ok == {"c.s.open"}
    assert len(warnings) == 1 and "c.s.flaky" in warnings[0]

    # Cached answers are reused; the unexpected failure is retried.
    calls.clear()
    readable_tables("u", ["c.s.open", "c.s.secret", "c.s.flaky"], probe, cache, [])
    assert calls == ["c.s.flaky"]

    # Another user is probed separately; entries expire.
    calls.clear()
    readable_tables("v", ["c.s.open"], probe, cache, [])
    assert calls == ["c.s.open"]
    clock.t = 301
    calls.clear()
    readable_tables("u", ["c.s.open"], probe, cache, [])
    assert calls == ["c.s.open"]


def test_no_access_classification():
    assert is_no_access("[TABLE_OR_VIEW_NOT_FOUND] The table or view `a`.`b`.`c` cannot be found")
    assert not is_no_access("Statement timed out")


def cfg(system="databricks"):
    return {
        "source": {"system": system, "catalog": "C1", "schema": "s", "table": "src"},
        "target": {"catalog": "c2", "schema": "s", "table": "tgt"},
    }


def test_tables_to_check():
    assert tables_to_check(cfg()) == ["c2.s.tgt", "c1.s.src"]
    assert tables_to_check(cfg("sqlserver")) == ["c2.s.tgt"]


VERSIONS = [
    {"config_version_id": "v1", "definition_id": "d1", "version": 1, "config_hash": "h1"},
    {"config_version_id": "v2", "definition_id": "d1", "version": 2, "config_hash": "h2"},
    {"config_version_id": "v3", "definition_id": "d2", "version": 1, "config_hash": "h3"},
]


def test_runs_link_by_version_id_then_hash():
    index = VersionIndex(VERSIONS)
    runs = [
        {"run_id": "a", "config_version_id": "v2", "config_hash": "h2"},
        {"run_id": "b", "config_version_id": "configs/x.json@h1", "config_hash": "h1"},
        {"run_id": "c", "config_version_id": "other", "config_hash": "unknown"},
        # A borrowed id with other content links by its content, not by the id.
        {"run_id": "d", "config_version_id": "v3", "config_hash": "h1"},
        {"run_id": "e", "config_version_id": "v3", "config_hash": "zzz"},
    ]
    out = attach(runs, index)
    assert [(r["run_id"], r["definition_id"], r["version"]) for r in out] == [
        ("a", "d1", 2),
        ("b", "d1", 1),
        ("d", "d1", 1),
    ]


def test_runs_query_is_parameterized_per_definition():
    sql, params = runs_query(lambda n: f"t.{n}", VersionIndex(VERSIONS), {"d1"})
    assert sorted(params.values()) == ["h1", "h2", "v1", "v2"]
    assert "v3" not in params.values() and "h3" not in params.values()
    assert "IN (:v0, :v1)" in sql and "IN (:h0, :h1)" in sql
    _, none = runs_query(lambda n: n, VersionIndex(VERSIONS), set())
    assert none == {}
