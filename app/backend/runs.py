"""Linking runner results (Delta) to definitions (Lakebase), and the read queries.

A run belongs to a config version by `config_version_id` (runs submitted by the app,
M5) or else by `config_hash` (runs started from a config file, like the M2 runs).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

MAX_RUNS = 500


@dataclass(frozen=True)
class VersionRef:
    definition_id: str
    config_version_id: str
    version: int


def table_name(ref: dict) -> str:
    return f"{ref['catalog']}.{ref['schema']}.{ref['table']}".lower()


def tables_to_check(config: dict) -> list[str]:
    """Tables the user must be able to read to see this definition.

    External sources (e.g. SQL Server) are read through a UC connection; the grant
    check for those comes with run submission (M5), so only the target is probed here.
    """
    tables = [table_name(config["target"])]
    if config["source"].get("system", "databricks") == "databricks":
        tables.append(table_name(config["source"]))
    return tables


class VersionIndex:
    def __init__(self, versions: Iterable[dict]):
        self.by_id: dict[str, VersionRef] = {}
        self.by_hash: dict[str, VersionRef] = {}
        self.hash_of: dict[str, str] = {}
        for v in sorted(versions, key=lambda v: v["version"]):
            ref = VersionRef(v["definition_id"], v["config_version_id"], v["version"])
            self.by_id[v["config_version_id"]] = ref
            self.hash_of[v["config_version_id"]] = v["config_hash"]
            # Identical config text in two versions: the latest version wins.
            self.by_hash[v["config_hash"]] = ref

    def resolve(self, run: dict) -> VersionRef | None:
        """The version a run used. An id only counts if the run's config hash matches it,
        so a run started outside the app with a borrowed id can't pose as that version."""
        vid = run.get("config_version_id") or ""
        if vid in self.by_id and self.hash_of[vid] == run.get("config_hash"):
            return self.by_id[vid]
        return self.by_hash.get(run.get("config_hash") or "")


def _in_list(prefix: str, values: list[str], params: dict) -> str:
    names = []
    for i, v in enumerate(values):
        params[f"{prefix}{i}"] = v
        names.append(f":{prefix}{i}")
    return ", ".join(names) if names else "NULL"


def runs_query(
    table: Callable[[str], str], index: VersionIndex, definition_ids: set[str]
) -> tuple[str, dict]:
    """Runs for the given definitions, newest first, with check counts."""
    ids = sorted(
        r.config_version_id for r in index.by_id.values() if r.definition_id in definition_ids
    )
    hashes = sorted(h for h, r in index.by_hash.items() if r.definition_id in definition_ids)
    params: dict = {}
    sql = f"""
        SELECT s.run_id, s.config_name, s.config_version_id, s.config_hash, s.engine,
               s.status, s.error_message, s.source_rows, s.target_rows,
               s.detail_complete, s.started_at, s.ended_at,
               c.checks_total, c.checks_failed
        FROM {table("recon_run_summary")} s
        LEFT JOIN (
            SELECT run_id, count(*) AS checks_total,
                   count_if(passed = false) AS checks_failed
            FROM {table("recon_check_result")} GROUP BY run_id
        ) c ON c.run_id = s.run_id
        WHERE s.config_version_id IN ({_in_list("v", ids, params)})
           OR s.config_hash IN ({_in_list("h", hashes, params)})
        ORDER BY s.started_at DESC
        LIMIT {MAX_RUNS}
    """
    return sql, params


def attach(runs: list[dict], index: VersionIndex) -> list[dict]:
    """Add definition_id and version to each run; drop runs we cannot place."""
    out = []
    for run in runs:
        ref = index.resolve(run)
        if ref:
            out.append(
                {
                    **run,
                    "definition_id": ref.definition_id,
                    "version": ref.version,
                    "app_config_version_id": ref.config_version_id,
                }
            )
    return out
