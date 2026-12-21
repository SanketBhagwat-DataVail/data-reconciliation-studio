"""Migrations: a named scope of tables (source -> target) and how far its checks got.

A migration holds items; an item is one table (or measure) in scope, with or without a
reconciliation. Progress always comes from real runs: an item counts as validated only
when the latest finished run of its *current* settings passed. Pure logic, no I/O.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from recon_engine import verdicts as vd

# How an item is counted. An ERROR gave no verdict, so it counts with "couldn't compare".
BUCKET = {
    vd.PASSED: "passed",
    vd.PASSED_WITH_LIMITS: "limits",
    vd.FAILED: "failed",
    vd.NOT_COMPARED: "not_compared",
    vd.ERROR: "not_compared",
}
NOT_CHECKED = "not_checked"
BUCKETS = ("passed", "limits", "failed", "not_compared", NOT_CHECKED)
HOURLY_UP_TO = timedelta(hours=48)
MAX_POINTS = 60


def title_of(name: str) -> str:
    """A readable title for a reconciliation's identifier: retail_orders -> Retail orders."""
    words = name.replace("_", " ").strip()
    return words[:1].upper() + words[1:] if words else name


def last_verdict(runs: list[dict]) -> dict | None:
    """The newest run that finished with a verdict or an error (`runs` newest first)."""
    return next((r for r in runs if r["status"] in BUCKET), None)


def item_state(runs: list[dict], version: int | None) -> dict:
    """Bucket, the run behind it, and whether a run is going now."""
    last = last_verdict(runs)
    outdated = bool(last and version and last.get("version") and last["version"] < version)
    return {
        "bucket": NOT_CHECKED if last is None or outdated else BUCKET[last["status"]],
        # The settings changed after the last run, so its verdict no longer counts.
        "outdated": outdated,
        "running": any(r.get("active") for r in runs),
        "last": last,
    }


def row_stats(checks: Iterable[dict]) -> dict | None:
    """Rows on both sides, changed and missing, and the share that matches exactly.
    None when the rows weren't compared one by one."""
    by_name = {c["check_name"]: c for c in checks}
    compared = by_name.get("rows_mismatched")
    details = (compared or {}).get("details")
    common = details.get("common_rows") if isinstance(details, dict) else None
    if compared is None or common is None:
        return None

    def found(name: str) -> int:
        return int((by_name.get(name) or {}).get("observed") or 0)

    changed = found("rows_mismatched")
    only_source = found("missing_in_target")
    only_target = found("missing_in_source") + found("unmatched_in_model")
    every = int(common) + only_source + only_target
    return {
        "common": int(common),
        "changed": changed,
        "only_source": only_source,
        "only_target": only_target,
        "different": changed + only_source + only_target,
        "match_pct": 100.0 * (int(common) - changed) / every if every else 100.0,
    }


def limits_of(checks: Iterable[dict]) -> list[str]:
    out: list[str] = []
    for c in checks:
        if c["verdict"] == vd.NOT_COMPARED or not c.get("verdict_note"):
            continue
        for part in c["verdict_note"].split("; "):
            text = vd.SAMPLE if part.startswith("count is at least") else part
            if text not in out:
                out.append(text)
    return out


def summary(items: list[dict]) -> dict:
    """The headline numbers of a migration."""
    n = dict.fromkeys(BUCKETS, 0)
    for i in items:
        n[i["bucket"]] += 1
    # Measure grids are aggregates, so their cells don't count as rows. Neither do rows
    # compared with settings that have changed since.
    compared = [i for i in items if i["rows"] and i["kind"] == "rows" and not i["outdated"]]
    last = [i["last_run"]["started_at"] for i in items if i["last_run"]]
    return {
        "total": len(items),
        "counts": n,
        "validated": n["passed"] + n["limits"],
        "attention": n["failed"] + n["not_compared"],
        "running": sum(i["running"] for i in items),
        "rows_compared": sum(i["rows"]["common"] for i in compared),
        "rows_different": sum(i["rows"]["different"] for i in compared),
        "last_run_at": max((x for x in last if x), default=None),
    }


def _time(value) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def trend(histories: list[list[dict]], now: datetime) -> dict:
    """Items per bucket over time, for the tables in scope now.

    Hourly while the first run is less than two days old, daily after that. Each point is
    the state at the end of its hour or day; the last one is now.
    """
    ends = []  # per item: (finished at, bucket), oldest first
    for runs in histories:
        rows = [
            (t, BUCKET[r["status"]])
            for r in runs
            if r["status"] in BUCKET and (t := _time(r.get("ended_at") or r.get("started_at")))
        ]
        ends.append(sorted(rows, key=lambda x: x[0]))
    first = min((rows[0][0] for rows in ends if rows), default=None)
    if first is None:
        return {"unit": "hour", "points": []}
    hourly = now - first <= HOURLY_UP_TO
    step = timedelta(hours=1) if hourly else timedelta(days=1)
    start = first.replace(minute=0, second=0, microsecond=0)
    if not hourly:
        start = start.replace(hour=0)
    points = []
    while start < now:
        end = min(start + step, now)
        n = dict.fromkeys(BUCKETS, 0)
        for rows in ends:
            done = [b for at, b in rows if at <= end]
            n[done[-1] if done else NOT_CHECKED] += 1
        points.append({"at": start.isoformat(), **n})
        start += step
    return {"unit": "hour" if hourly else "day", "points": points[-MAX_POINTS:]}
