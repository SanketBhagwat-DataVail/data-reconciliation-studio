"""Linking runner results (Delta) to definitions (Lakebase), and the read queries.

A run belongs to a config version by `config_version_id` (runs submitted by the app,
M5) or else by `config_hash` (runs started from a config file, like the M2 runs).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from .access import CONNECTION_PREFIX

MAX_RUNS = 5000
# Newest runs kept per settings version, so a busy schedule can't crowd out other checks.
RUNS_PER_VERSION = 100


@dataclass(frozen=True)
class VersionRef:
    definition_id: str
    config_version_id: str
    version: int


def table_name(ref: dict) -> str:
    return f"{ref['catalog']}.{ref['schema']}.{ref['table']}".lower()


def is_model(ref: dict) -> bool:
    return ref.get("kind") == "powerbi_model"


def side_label(ref: dict) -> str:
    """How a side is shown: a table's full name, or a Power BI model by its name."""
    if is_model(ref):
        names = [ref.get("workspace_name"), ref.get("dataset_name") or ref["dataset_id"]]
        return "Power BI: " + " / ".join(n for n in names if n)
    return f"{ref['catalog']}.{ref['schema']}.{ref['table']}"


def tables_to_check(config: dict) -> list[str]:
    """What the user must be able to read to see this definition: its Databricks
    tables, and `connection:<name>` for each Power BI side (USE CONNECTION).

    External sources (e.g. SQL Server) are read through a UC connection; the grant
    check for those comes with run submission (M5), so they aren't probed here.
    """
    out = []
    for side in ("source", "target"):
        ref = config[side]
        if is_model(ref):
            out.append(CONNECTION_PREFIX + ref["connection"].lower())
        elif ref.get("system", "databricks") == "databricks":
            out.append(table_name(ref))
    return out


def connections_of(config: dict) -> list[str]:
    """The Unity Catalog connections a config reads through (for the audit log)."""
    return sorted(
        {
            ref["connection"]
            for ref in (config.get("source"), config.get("target"))
            if ref and ref.get("connection")
        }
    )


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
               s.source_version, s.target_version, s.detail_complete, s.started_at, s.ended_at,
               c.checks_total, c.checks_failed
        FROM {table("recon_run_summary")} s
        LEFT JOIN (
            SELECT run_id, count(*) AS checks_total,
                   count_if(passed = false) AS checks_failed
            FROM {table("recon_check_result")} GROUP BY run_id
        ) c ON c.run_id = s.run_id
        WHERE s.config_version_id IN ({_in_list("v", ids, params)})
           OR s.config_hash IN ({_in_list("h", hashes, params)})
        QUALIFY row_number() OVER (PARTITION BY s.config_hash ORDER BY s.started_at DESC)
            <= {RUNS_PER_VERSION}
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
