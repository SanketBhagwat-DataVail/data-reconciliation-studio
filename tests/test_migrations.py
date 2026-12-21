"""Migration progress: what counts as validated, row statistics, and the trend."""

from datetime import UTC, datetime

from backend import migrations as mg


def run(status, at="2026-12-21T10:00:00.000Z", version=1, active=False):
    return {
        "status": status,
        "version": version,
        "active": active,
        "started_at": at,
        "ended_at": at,
    }


def check(name, observed=0, verdict="PASSED", note=None, **details):
    return {
        "check_name": name,
        "observed": observed,
        "details": details,
        "verdict": verdict,
        "verdict_note": note,
    }


def test_title_of():
    assert mg.title_of("retail_order_lines") == "Retail order lines"
    assert mg.title_of("_") == "_"


def test_state_uses_the_last_finished_run():
    # A running or cancelled run doesn't change the verdict people already have.
    runs = [run("RUNNING", active=True), run("CANCELED"), run("PASSED"), run("FAILED")]
    s = mg.item_state(runs, 1)
    assert (s["bucket"], s["running"], s["outdated"]) == ("passed", True, False)


def test_state_without_a_verdict_and_after_a_change_of_settings():
    assert mg.item_state([], 1)["bucket"] == "not_checked"
    s = mg.item_state([run("PASSED", version=1)], 2)
    assert (s["bucket"], s["outdated"]) == ("not_checked", True)
    # An error gives no verdict: it must never look validated or be dropped.
    assert mg.item_state([run("ERROR"), run("PASSED")], 1)["bucket"] == "not_compared"


def test_row_stats():
    checks = [
        check("rows_mismatched", 10, common_rows=990),
        check("missing_in_target", 8),
        check("missing_in_source", 2),
    ]
    s = mg.row_stats(checks)
    assert s["different"] == 20 and s["match_pct"] == 98.0
    assert mg.row_stats([check("row_count", 0.1)]) is None
    assert mg.row_stats([check("rows_mismatched", 0, common_rows=0)])["match_pct"] == 100.0


def test_limits_are_listed_once():
    checks = [
        check("a", note="count is at least 5 (detail is a sample)"),
        check("b", note="detail is a sample; trailing spaces not compared"),
        check("c", verdict="NOT_COMPARED", note="duplicate keys"),
    ]
    assert mg.limits_of(checks) == ["detail is a sample", "trailing spaces not compared"]


def item(bucket, kind="rows", common=100, different=0, outdated=False):
    return {
        "bucket": bucket,
        "kind": kind,
        "outdated": outdated,
        "running": False,
        "rows": {"common": common, "different": different},
        "last_run": {"started_at": "2026-12-21T10:00:00.000Z"},
    }


def test_summary_counts_rows_of_current_row_checks_only():
    s = mg.summary(
        [
            item("passed"),
            item("limits", different=3),
            item("failed", kind="measure", common=165),
            item("not_checked", outdated=True),
            {**item("not_checked"), "rows": None, "last_run": None},
        ]
    )
    assert (s["total"], s["validated"], s["attention"]) == (5, 2, 1)
    assert (s["rows_compared"], s["rows_different"]) == (200, 3)
    assert mg.summary([])["last_run_at"] is None


def test_trend_by_hour_then_by_day():
    a = [run("PASSED", "2026-12-21T12:10:00.000Z"), run("FAILED", "2026-12-21T10:20:00.000Z")]
    t = mg.trend([a, []], datetime(2026, 12, 21, 12, 30, tzinfo=UTC))
    assert t["unit"] == "hour"
    assert [(p["failed"], p["passed"], p["not_checked"]) for p in t["points"]] == [
        (1, 0, 1),
        (1, 0, 1),
        (0, 1, 1),
    ]
    t = mg.trend([a], datetime(2026, 12, 25, 12, 30, tzinfo=UTC))
    assert t["unit"] == "day" and len(t["points"]) == 5
    assert all(p["passed"] == 1 for p in t["points"])
    assert mg.trend([[]], datetime.now(UTC))["points"] == []
