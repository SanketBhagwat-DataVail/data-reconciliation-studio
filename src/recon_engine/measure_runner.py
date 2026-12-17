"""Runner step for measure checks (Phase 2a, PB3): read both grids in place, compare.

- A Power BI side is read by its connector into memory (connectors/powerbi.py).
- A Databricks table side runs `SELECT <dims>, <aggregates> ... GROUP BY ALL`, pinned to
  the table version the model's last refresh read, so both sides describe the same
  moment. If the table no longer has that version, the check can't compare.
- Nothing is staged: the grids are collected, compared (measure_compare.py), and only
  the differences and the evidence are stored.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any

from recon_engine import checks as ck
from recon_engine.connectors.base import connector_for, grain_for
from recon_engine.measure_compare import (
    GridResult,
    MeasureSpec,
    compare_grids,
    grid_sql,
    parse_refresh_time,
    pinned_version,
    same_data_version,
)
from recon_engine.models import PowerBIModelSide, ReconConfig

ENGINE = "measure_grid"
# A grid larger than this is not a measure grid any more; ask for a coarser grain.
MAX_GRID_ROWS = 2_000_000


class CouldNotCompare(Exception):
    """The sides can't be compared as they stand (e.g. the pinned version is gone)."""


@dataclass
class MeasureRun:
    checks: list[ck.CheckResult]
    records: list[tuple] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)
    versions: dict[str, int | None] = field(default_factory=dict)
    rows: dict[str, int] = field(default_factory=dict)
    complete: bool = True
    warnings: list[str] = field(default_factory=list)


def side_label(side: Any) -> str:
    if isinstance(side, PowerBIModelSide):
        return f"powerbi:{side.workspace_id}/{side.dataset_id}"
    return side.full_name


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def _collect(df: Any, what: str) -> list[dict[str, Any]]:
    rows = df.limit(MAX_GRID_ROWS + 1).collect()
    if len(rows) > MAX_GRID_ROWS:
        raise ValueError(f"the {what} grid has over {MAX_GRID_ROWS:,} rows; use a coarser grain")
    return [r.asDict() for r in rows]


def _history(spark: Any, full_name: str) -> list[tuple[int, dt.datetime, str]] | None:
    """(version, commit time in UTC, operation) of a Delta table; None if it has no
    history (a view, a foreign table)."""
    try:
        rows = (
            spark.sql(f"DESCRIBE HISTORY {_quoted(full_name)}")
            .select("version", "timestamp", "operation")
            .collect()
        )
    except Exception:  # noqa: BLE001
        return None
    # The session time zone is UTC during a measure run, so naive values are UTC.
    return [
        (int(r["version"]), r["timestamp"].replace(tzinfo=dt.UTC), r["operation"] or "")
        for r in rows
        if r["timestamp"]
    ]


def _connection_client_id(spark: Any, connection: str) -> str | None:
    """The application (client) ID a connection signs in with: who read the model.
    DESCRIBE CONNECTION shows non-secret options as "client_id -> <id>, ..."."""
    try:
        rows = spark.sql(f"DESCRIBE CONNECTION `{connection}`").collect()
    except Exception:  # noqa: BLE001 - evidence is best effort; the read already worked
        return None
    options = next((r["info_value"] for r in rows if r["info_name"] == "Options"), "") or ""
    m = re.search(r"client_id -> ([^,\s]+)", options)
    return m.group(1) if m else None


def _quoted(full_name: str) -> str:
    return ".".join("`" + p.replace("`", "``") + "`" for p in full_name.split("."))


def _read_table(
    spark: Any, config: ReconConfig, name: str, side: Any, refresh_end: str | None
) -> tuple[list[dict], dict[str, Any], int | None]:
    grain = grain_for(config, name)
    started = _now()
    history = _history(spark, side.full_name)
    version = pinned = None
    pinned_to = None
    same_as: list[str] = []
    if history is not None:
        if refresh_end:
            pinned = pinned_version(
                [(v, ts) for v, ts, _ in history], parse_refresh_time(refresh_end)
            )
            pinned_to = refresh_end
            if pinned is None:
                oldest = min(ts for _, ts, _ in history).isoformat(timespec="seconds")
                raise CouldNotCompare(
                    f"the model was refreshed at {refresh_end}, before the oldest version"
                    f" {side.full_name} still has ({oldest})"
                )
            version, same_as = same_data_version([(v, op) for v, _, op in history], pinned)
        else:
            version = max(v for v, _, _ in history)
    flt = getattr(config, f"{name}_filter")
    sql = grid_sql(
        side.full_name,
        [(d.alias, d.column) for d in grain.dimensions],
        [(m.alias, m.expression) for m in grain.measures],
        version,
        flt,
    )
    try:
        rows = _collect(spark.sql(sql), name)
    except Exception as e:  # noqa: BLE001
        text = str(e)
        gone = ("VACUUM", "FILE_NOT_FOUND", "FILENOTFOUND", "TIME_TRAVEL_BEYOND", "RETENTION")
        if version is not None and pinned_to and any(g in text.upper() for g in gone):
            raise CouldNotCompare(
                f"{side.full_name} version {version} (current at the model refresh,"
                f" {pinned_to}) was vacuumed"
            ) from e
        raise
    evidence = {
        "connector": "databricks",
        "table": side.full_name,
        "query": sql,
        "delta_version": version,
        "pinned_to_model_refresh": pinned_to,
        "version_at_refresh": pinned,
        # Later commits read instead of the version at the refresh: they kept the rows.
        "same_data_as_refresh_via": same_as,
        "rows": len(rows),
        "started_at": started,
        "finished_at": _now(),
    }
    return rows, evidence, version


def run(spark: Any, config: ReconConfig) -> MeasureRun:
    mc = config.measure_check
    assert mc is not None
    spark.conf.set("spark.sql.session.timeZone", "UTC")
    sides = {"source": config.source, "target": config.target}
    out = MeasureRun(checks=[])
    out.evidence["run_as"] = spark.sql("SELECT current_user() AS u").collect()[0]["u"]
    grids: dict[str, list[dict]] = {}

    # Models first: their last refresh decides which table version is read.
    refresh_end = None
    for name, side in sides.items():
        if isinstance(side, PowerBIModelSide):
            read = connector_for(side).read(spark, side, grain_for(config, name))
            grids[name] = _collect(read.df, name)
            out.evidence[name] = {
                **read.evidence,
                "service_principal": _connection_client_id(spark, side.connection),
            }
            refresh = read.evidence.get("model_refresh") or {}
            if refresh.get("later_refresh_failed"):
                out.warnings.append(
                    f"the {name} model's latest refresh failed; it holds data from"
                    f" {refresh.get('end_time')}"
                )
            refresh_end = refresh_end or refresh.get("end_time")
            out.rows[name] = len(grids[name])
    if refresh_end is None and any(isinstance(s, PowerBIModelSide) for s in sides.values()):
        out.warnings.append(
            "the model has no completed refresh (DirectQuery, or never refreshed): the"
            " table was read at its current version"
        )

    try:
        for name, side in sides.items():
            if not isinstance(side, PowerBIModelSide):
                rows, evidence, version = _read_table(spark, config, name, side, refresh_end)
                grids[name] = rows
                out.evidence[name] = evidence
                out.versions[name] = version
                out.rows[name] = len(rows)
    except CouldNotCompare as e:
        out.checks.append(ck.skipped("measure_compare", str(e)))
        return out

    res: GridResult = compare_grids(
        grids["source"],
        grids["target"],
        [d.alias for d in mc.dimensions],
        [MeasureSpec(m.alias, m.abs_tol, m.rel_tol) for m in mc.measures],
        blank_equals_zero=mc.blank_equals_zero,
        model_sides=frozenset(n for n, s in sides.items() if isinstance(s, PowerBIModelSide)),
        masked=frozenset(c.lower() for c in config.masked_columns),
        cap=config.mismatch_sample_cap,
    )
    out.records = res.records
    out.complete = res.complete
    out.checks += _checks(config, res)
    return out


def _checks(config: ReconConfig, res: GridResult) -> list[ck.CheckResult]:
    th = config.thresholds
    out = [
        ck.missing_check("target", res.missing_in_target, res.source_rows, th.max_missing_pct),
        ck.missing_check("source", res.missing_in_source, res.target_rows, th.max_missing_pct),
    ]
    if res.unmatched_in_model or any(
        isinstance(s, PowerBIModelSide)
        for s in (
            config.source,
            config.target,
        )
    ):
        out.append(
            ck.CheckResult(
                "unmatched_in_model",
                res.unmatched_in_model == 0,
                observed=res.unmatched_in_model,
                limit=0,
                unit="rows",
                details={"note": "rows of the model's (Blank) member: facts with no dimension"},
            )
        )
    p = ck.pct(res.rows_mismatched, res.common)
    out.append(
        ck.CheckResult(
            "rows_mismatched",
            p <= th.max_mismatch_pct,
            observed=res.rows_mismatched,
            limit=th.max_mismatch_pct,
            unit="rows",
            details={"pct": p, "common_rows": res.common, "grain": "measure grid"},
        )
    )
    for alias, n in res.per_measure.items():
        mp = ck.pct(n, res.common)
        out.append(
            ck.CheckResult(
                f"measure:{alias}",
                mp <= th.max_mismatch_pct,
                observed=n,
                limit=th.max_mismatch_pct,
                unit="rows",
                details={"pct": mp},
            )
        )
    return out
