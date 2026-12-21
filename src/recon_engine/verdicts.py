"""The four verdicts (PLAN.md §2, step 6), per check and per run. Pure logic.

    PASSED              compared fully, within the thresholds
    FAILED              differences above the thresholds
    NOT_COMPARED        "Couldn't compare": stopped, with the reason
    PASSED_WITH_LIMITS  within the thresholds, but the comparison had a stated limit

Known limits, never hidden (PLAN.md §3):
- Lakebridge never compares trailing spaces, so a row-level check it ran is at best
  "Passed with limits: trailing spaces not compared".
- SQL Server date-times with 7 digits arrive cut to microseconds: "differences below a
  microsecond not compared" (recon_engine.precision puts it in the check's details).
- Sampled detail: "detail is a sample"; per-column counts from a sample are "at least N".
- Duplicate keys stop the row-by-row comparison: "Couldn't compare: N duplicate keys".

The runner stores these with each run. The app derives them the same way for runs
written before verdicts existed.
"""

from __future__ import annotations

PASSED = "PASSED"
FAILED = "FAILED"
NOT_COMPARED = "NOT_COMPARED"
PASSED_WITH_LIMITS = "PASSED_WITH_LIMITS"
ERROR = "ERROR"  # the run itself stopped with an exception (not a check verdict)

ROW_LEVEL = ("missing_in_", "rows_mismatched", "column:", "measure:", "unmatched_in_model")
MEASURE_ENGINE = "measure_grid"
TRAILING_SPACES = "trailing spaces not compared"
SAMPLE = "detail is a sample"
_RANK = {FAILED: 3, NOT_COMPARED: 2, PASSED_WITH_LIMITS: 1, PASSED: 0}


def _dup_reason(duplicates: dict[str, int]) -> str | None:
    parts = [f"{n:,} duplicate keys in the {side}" for side, n in duplicates.items() if n]
    return " and ".join(parts) or None


def check_verdict(
    name: str,
    passed: bool | None,
    observed: float | None,
    details: dict | None,
    *,
    engine: str | None,
    detail_complete: bool | None,
    duplicates: dict[str, int] | None = None,
) -> tuple[str, str | None]:
    """(verdict, note) for one check. The note lists reasons or limits, if any."""
    details = details if isinstance(details, dict) else {}
    if passed is None:
        reason = details.get("skipped") or "not compared"
        if name == "column_compare":
            reason = _dup_reason(duplicates or {}) or reason
        return NOT_COMPARED, str(reason)

    limits: list[str] = [str(x) for x in details.get("limits") or []]
    if name.startswith(ROW_LEVEL):
        if engine == "lakebridge":
            limits.append(TRAILING_SPACES)
        found = int(observed or 0)
        if details.get("counted_from_sample") and found:
            limits.append(f"count is at least {found:,} ({SAMPLE})")
        elif detail_complete is False and found:
            limits.append(SAMPLE)
    note = "; ".join(limits) or None
    if passed is False:
        return FAILED, note
    return (PASSED_WITH_LIMITS if limits else PASSED), note


def duplicates_of(checks: list[dict]) -> dict[str, int]:
    out = {}
    for c in checks:
        if c["check_name"].startswith("duplicate_keys_") and c.get("observed"):
            out[c["check_name"].removeprefix("duplicate_keys_")] = int(c["observed"])
    return out


def apply(checks: list[dict], engine: str | None, detail_complete: bool | None) -> list[dict]:
    """Add `verdict` and `verdict_note` to check rows (check_name, passed, observed, details)
    that don't have one yet."""
    dups = duplicates_of(checks)
    out = []
    for c in checks:
        if c.get("verdict"):
            out.append(c)
            continue
        v, note = check_verdict(
            c["check_name"],
            c["passed"],
            c.get("observed"),
            c.get("details"),
            engine=engine,
            detail_complete=detail_complete,
            duplicates=dups,
        )
        out.append({**c, "verdict": v, "verdict_note": note})
    return out


def run_verdict(check_verdicts: list[str]) -> str:
    """The worst verdict of a run's checks (a run without checks: PASSED)."""
    return max(check_verdicts, key=lambda v: _RANK.get(v, 0), default=PASSED)


def legacy_run_status(status: str | None, engine: str | None, detail_complete: bool | None):
    """Run status for a summary row written before verdicts (no check rows at hand)."""
    if status == PASSED and (engine == "lakebridge" or detail_complete is False):
        return PASSED_WITH_LIMITS
    return status


def _n(v) -> str:
    return "?" if v is None else f"{int(v):,}"


def side_name(side: dict | None, fallback: str | None) -> str:
    """A config side as a reader knows it: a table name, or the Power BI model's name."""
    if isinstance(side, dict) and side.get("kind") == "powerbi_model":
        names = [side.get("workspace_name"), side.get("dataset_name") or side.get("dataset_id")]
        return "Power BI model " + " / ".join(n for n in names if n)
    return str(fallback)


def _measure_line(run: dict, config: dict) -> str:
    """What a measure check compared: sides, grain, measures, the model's refresh and the
    Delta version read for it, and that it is the consumption layer."""
    import json

    mc = config.get("measure_check") or {}
    evidence = run.get("evidence")
    if isinstance(evidence, str):
        try:
            evidence = json.loads(evidence)
        except ValueError:
            evidence = None
    evidence = evidence if isinstance(evidence, dict) else {}
    dims = [d.get("alias") for d in mc.get("dimensions") or []]
    measures = [m.get("alias") for m in mc.get("measures") or []]
    parts = [
        "Measure check (consumption layer): "
        f"{side_name(config.get('source'), run.get('source_table'))} vs"
        f" {side_name(config.get('target'), run.get('target_table'))}",
        f"{_n(run.get('source_rows'))} vs {_n(run.get('target_rows'))} grid rows at"
        f" {' × '.join(dims) or 'the grand total'}",
        "measures " + ", ".join(measures),
    ]
    for name in ("source", "target"):
        side = evidence.get(name) or {}
        refresh = (side.get("model_refresh") or {}).get("end_time")
        if side.get("connector") == "powerbi":
            parts.append(
                f"model refreshed {str(refresh).replace('T', ' ')[:16]} UTC"
                if refresh
                else "model has no completed refresh"
            )
        elif side.get("delta_version") is not None:
            text = f"Delta version {side['delta_version']}"
            at = side.get("version_at_refresh")
            if at is not None and at != side["delta_version"]:
                text += f" (same rows as version {at}, current at the refresh)"
            parts.append(text)
    started = run.get("started_at")
    if started:
        parts.append(f"read {str(started).replace('T', ' ')[:16]} UTC")
    return ", ".join(parts)


def compared_line(run: dict, config: dict | None) -> str:
    """One line: what was compared, e.g. for a sign-off reader."""
    config = config if isinstance(config, dict) else {}
    if run.get("engine") == MEASURE_ENGINE:
        return _measure_line(run, config)
    n = _n

    parts = [
        f"{run.get('source_table')} vs {run.get('target_table')}",
        f"{n(run.get('source_rows'))} vs {n(run.get('target_rows'))} rows",
    ]
    keys = config.get("join_keys") or []
    if keys:
        parts.append("key " + ", ".join(keys))
    filters = [s for s in ("source", "target") if config.get(f"{s}_filter")]
    if filters:
        parts.append(" and ".join(filters) + " filtered")
    if run.get("source_version") is not None or run.get("target_version") is not None:
        parts.append(f"Delta versions {run.get('source_version')} / {run.get('target_version')}")
    started = run.get("started_at")
    if started:
        parts.append(f"read {str(started).replace('T', ' ')[:16]} UTC")
    if run.get("engine"):
        parts.append(f"engine {run['engine']}")
    return ", ".join(parts)
