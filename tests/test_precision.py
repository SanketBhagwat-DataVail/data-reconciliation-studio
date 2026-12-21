from recon_engine import checks as ck
from recon_engine import precision as pr
from recon_engine import verdicts as vd
from recon_engine.models import ReconConfig
from recon_engine.plan import plan_columns
from tests.test_routing import SQL_SOURCE

TYPES = {"order_id": "int", "created_at": "timestamp", "updated_at": "timestamp", "qty": "int"}


def cfg(**overrides) -> ReconConfig:
    raw = {
        "name": "orders",
        "source": SQL_SOURCE,
        "target": {"catalog": "sandbox", "schema": "recon_test", "table": "orders"},
        "join_keys": ["order_id"],
    }
    return ReconConfig.model_validate({**raw, **overrides})


def affected(config, cut, types=TYPES):
    return pr.affected_columns(config, plan_columns(config, TYPES, TYPES), cut, types)


def test_query_escapes_names():
    q = pr.precision_query("sales", "db", "dbo", "o'brien")
    assert q.startswith("SELECT column_name, digits FROM remote_query('sales', database => 'db'")
    assert "TABLE_NAME = N\\'o\\'\\'brien\\'" in q


def test_only_seven_digit_columns_are_cut():
    rows = [("Created_At", 7), ("updated_at", 3), ("loaded", 6), ("d", 0), ("qty", None)]
    assert pr.cut_source_columns(rows) == {"created_at"}
    assert pr.timestamp_columns(TYPES) == {"created_at", "updated_at"}


def test_affected_follows_mapping_and_transforms():
    assert affected(cfg(), {"created_at"}) == {"created_at"}
    renamed = cfg(
        column_mapping=[{"source": "created_at", "target": "updated_at"}],
        exclude_columns=["created_at"],
    )
    assert affected(renamed, {"created_at"}) == {"updated_at"}
    to_date = cfg(
        column_mapping=[
            {
                "source": "created_at",
                "target": "created_at",
                "source_transform": "to_date(created_at)",
                "target_transform": "to_date(created_at)",
            }
        ]
    )
    assert affected(to_date, {"created_at"}, {**TYPES, "created_at": "date"}) == set()
    assert affected(to_date, {"created_at"}) == {"created_at"}


def test_limits_reach_the_verdicts():
    plan = plan_columns(cfg(), TYPES, TYPES)
    checks = [
        ck.row_count_check(4, 4, 0),
        ck.missing_check("target", 0, 4, 0),
        *ck.mismatch_checks(0, 4, {"created_at": 0, "qty": 0}, 0, False),
        ck.CheckResult("aggregate:max(created_at) by qty", True, 0),
        ck.CheckResult("aggregate:count(created_at)", True, 0),
        ck.CheckResult("aggregate:sum(qty) by created_at", False, 1),
        ck.skipped("row_hash", "later"),
    ]
    limited = pr.limit_checks(checks, plan, {"created_at"})
    got = {
        c.name: vd.check_verdict(
            c.name, c.passed, c.observed, c.details, engine="datacompy", detail_complete=True
        )
        for c in limited
    }
    named = pr.SUB_MICROSECOND + " (created_at)"
    assert got == {
        "row_count": (vd.PASSED, None),
        "missing_in_target": (vd.PASSED, None),
        "rows_mismatched": (vd.PASSED_WITH_LIMITS, named),
        "column:created_at": (vd.PASSED_WITH_LIMITS, pr.SUB_MICROSECOND),
        "column:qty": (vd.PASSED, None),
        "aggregate:max(created_at) by qty": (vd.PASSED_WITH_LIMITS, named),
        "aggregate:count(created_at)": (vd.PASSED, None),
        "aggregate:sum(qty) by created_at": (vd.FAILED, named),
        "row_hash": (vd.NOT_COMPARED, "later"),
    }


def test_a_cut_join_key_limits_the_missing_rows():
    config = cfg(join_keys=["created_at"])
    plan = plan_columns(config, TYPES, TYPES)
    out = pr.limit_checks([ck.missing_check("source", 0, 4, 0)], plan, {"created_at"})
    assert out[0].details["limits"] == [pr.SUB_MICROSECOND + " (created_at)"]
