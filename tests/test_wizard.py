"""Configuration wizard logic (no warehouse): matching, types, keys, config checks."""

import sys
from unittest.mock import MagicMock

import pytest

from backend.wizard import (
    Issue,
    blocks_data_checks,
    compatible,
    free_name,
    has_errors,
    key_candidates,
    match_columns,
    parse_config,
    plan_issues,
    routing_issues,
    type_family,
    unmatched_source,
)
from recon_engine.models import check_expression

SOURCE = {
    "OrderID": "bigint",
    "CustomerName": "string",
    "amount": "decimal(12,2)",
    "status": "string",
    "legacy_flag": "boolean",
}
TARGET = {
    "order_id": "bigint",
    "customer_name": "string",
    "amount": "double",
    "status": "int",
    "etl_load_ts": "timestamp",
}


def base(**over):
    cfg = {
        "name": "orders",
        "source": {"catalog": "c", "schema": "s", "table": "src"},
        "target": {"catalog": "c", "schema": "s", "table": "tgt"},
        "join_keys": ["order_id"],
        "column_mapping": [
            {"source": "OrderID", "target": "order_id"},
            {"source": "CustomerName", "target": "customer_name"},
        ],
        "exclude_columns": ["status"],
    }
    cfg.update(over)
    return cfg


@pytest.mark.parametrize(
    "a,b,ok",
    [
        ("int", "bigint", True),
        ("decimal(12,2)", "double", True),
        ("date", "timestamp", True),
        ("string", "varchar(20)", True),
        ("string", "int", False),
        ("array<int>", "array<int>", True),
        ("array<int>", "array<string>", False),
    ],
)
def test_compatible(a, b, ok):
    assert compatible(a, b) is ok


def test_type_family():
    assert type_family("DECIMAL(38,0)") == "decimal"
    assert type_family("timestamp_ntz") == "timestamp"
    assert type_family("struct<a:int>") == "complex"


def test_match_columns_by_name_and_similar_name():
    rows = {r["target"]: r for r in match_columns(SOURCE, TARGET)}
    assert rows["order_id"]["source"] == "OrderID" and rows["order_id"]["match"] == "similar"
    assert rows["customer_name"]["match"] == "similar"
    assert rows["amount"]["match"] == "name" and rows["amount"]["compatible"]
    assert rows["status"]["compatible"] is False
    assert rows["etl_load_ts"]["source"] is None
    assert unmatched_source(SOURCE, list(rows.values())) == ["legacy_flag"]


def test_match_columns_never_reuses_a_source_column():
    rows = match_columns({"a_b": "int"}, {"ab": "int", "a_b": "int"})
    assert [r["source"] for r in rows] == [None, "a_b"]


def test_key_candidates_prefer_id_like_integer_columns():
    rows = match_columns(SOURCE, TARGET)
    cands = key_candidates(rows)
    assert cands[0] == "order_id"
    assert "amount" not in cands  # double on the target: floats are never keys
    assert "status" not in cands  # incompatible types


def test_parse_config_reports_field_errors():
    cfg, issues = parse_config(base(name="bad name", join_keys=[]))
    assert cfg is None
    fields = {i.field for i in issues}
    assert "name" in fields
    assert has_errors(issues)


def test_plan_issues_ok_with_info_for_unshared_and_retyped_columns():
    cfg, issues = parse_config(base())
    assert cfg and not issues
    plan, issues = plan_issues(cfg, SOURCE, TARGET)
    assert plan is not None and not has_errors(issues)
    text = " ".join(i.message for i in issues)
    assert "legacy_flag" in text and "etl_load_ts" in text
    assert any(i.severity == "info" and i.field == "amount" for i in issues)


def test_plan_issues_incompatible_type_is_an_error():
    cfg, _ = parse_config(base(exclude_columns=[]))
    _, issues = plan_issues(cfg, SOURCE, TARGET)
    assert any(i.severity == "error" and i.field == "status" for i in issues)


def test_plan_issues_tolerance_on_text_column_is_an_error():
    cfg, _ = parse_config(base(tolerances=[{"column": "customer_name", "abs_tol": 1}]))
    _, issues = plan_issues(cfg, SOURCE, TARGET)
    assert any(i.severity == "error" and "numeric" in i.message for i in issues)


def test_plan_issues_unknown_key_is_an_error():
    cfg, _ = parse_config(base(join_keys=["nope"]))
    plan, issues = plan_issues(cfg, SOURCE, TARGET)
    assert plan is None and has_errors(issues)


def test_routing_reported():
    cfg, _ = parse_config(base(options={"ignore_case": True}))
    routing, issues = routing_issues(cfg)
    assert routing["engine"] == "datacompy" and not has_errors(issues)


@pytest.mark.parametrize(
    "expr",
    [
        "id IN (SELECT id FROM other.s.t)",
        "secret('scope', 'key') IS NOT NULL",
        "read_files('/Volumes/x') IS NULL",
        "ai_query('m', status) = 'x'",
        "http_request('GET', 'http://x') IS NULL",
    ],
)
def test_expressions_cannot_reach_outside_the_row(expr):
    with pytest.raises(ValueError):
        check_expression(expr)


@pytest.mark.parametrize(
    "expr", ["order_id % 1000 <> 8", "trim(BOTH ' ' FROM status)", "upper(region) = 'EU'"]
)
def test_row_expressions_allowed(expr):
    assert check_expression(expr) == expr


SQL_SDK = "databricks.sdk.service.sql"


class PairWarehouse:
    """Answers the estimate with `near` for every pair and the exact count from `unique`."""

    def __init__(self, near: int, unique: set[tuple[str, str]]):
        self.near, self.unique = near, unique

    def query(self, sql: str) -> list[dict]:
        if "approx_count_distinct" in sql:
            return [{"n": 100, **{f"p{i}": self.near for i in range(10)}}]
        ok = any(f"`{a}`, `{b}`" in sql for a, b in self.unique)
        return [{"n": 100, "d": 100 if ok else 99, "z": 0}]


def test_unique_pair_looks_past_a_nearly_unique_pair(monkeypatch):
    # The SDK is only in the app's own environment; nothing here calls it.
    for name in ("databricks", "databricks.sdk", "databricks.sdk.service", SQL_SDK):
        monkeypatch.setitem(sys.modules, name, MagicMock())
    from backend.checks_sql import unique_pair

    names = ["order_id", "product_id", "line_no"]
    # (order_id, product_id) is nearly unique and comes first, but it isn't the key.
    wh = PairWarehouse(99, {("order_id", "line_no")})
    assert unique_pair(wh, "c.s.t", names) == ["order_id", "line_no"]
    assert unique_pair(PairWarehouse(99, set()), "c.s.t", names) is None
    assert unique_pair(PairWarehouse(10, {("order_id", "line_no")}), "c.s.t", names) is None
    assert unique_pair(wh, "c.s.t", ["order_id"]) is None


def test_name_errors_do_not_block_data_checks():
    taken = Issue("error", "A reconciliation named orders already exists.", "name")
    note = Issue("info", "Only in target, not compared: etl_load_ts")
    assert has_errors([taken, note])
    assert not blocks_data_checks([taken, note])
    assert blocks_data_checks([taken, Issue("error", "x doesn't exist", "source")])
    assert blocks_data_checks([Issue("error", "bad key", None)])


def test_free_name_skips_taken_names():
    assert free_name("orders", set()) == "orders"
    assert free_name("orders", {"orders_target"}) == "orders"
    assert free_name("orders", {"orders"}) == "orders_2"
    assert free_name("orders", {"orders", "orders_2", "orders_4"}) == "orders_3"
