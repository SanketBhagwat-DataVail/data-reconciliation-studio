"""PB3: comparing measure grids (pure logic)."""

import datetime as dt
import json
from decimal import Decimal

import pytest

from recon_engine.measure_compare import (
    MEASURE_MISMATCH,
    UNMATCHED_IN_MODEL,
    MeasureSpec,
    compare_grids,
    grid_sql,
    key_value,
    parse_refresh_time,
    pinned_version,
    within,
)

DIMS = ["month", "region"]
SALES = [MeasureSpec("sales")]


def row(month, region, sales):
    return {"month": month, "region": region, "sales": sales}


def test_keys_match_across_date_types_and_numbers():
    assert key_value(dt.date(2025, 1, 1)) == key_value(dt.datetime(2025, 1, 1)) == "2025-01-01"
    assert key_value("2025-01-01T00:00:00") == "2025-01-01"
    assert key_value(dt.datetime(2025, 1, 1, 12, 30)) == "2025-01-01T12:30:00"
    assert key_value(3) == key_value(3.0) == key_value(Decimal("3.00")) == 3
    assert key_value(None) is None


def test_equal_grids_from_databricks_and_power_bi():
    src = [row(dt.date(2025, 1, 1), "EU", Decimal("10.50")), row(dt.date(2025, 2, 1), "EU", 4)]
    tgt = [row(dt.datetime(2025, 1, 1), "EU", 10.5), row(dt.datetime(2025, 2, 1), "EU", 4.0)]
    r = compare_grids(src, tgt, DIMS, SALES)
    assert (r.common, r.rows_mismatched, r.missing_in_source, r.missing_in_target) == (2, 0, 0, 0)
    assert r.records == [] and r.complete


def test_value_difference_and_tolerances():
    src = [row("2025-01", "EU", 100.0)]
    tgt = [row("2025-01", "EU", 101.0)]
    r = compare_grids(src, tgt, DIMS, SALES)
    assert r.rows_mismatched == 1 and r.per_measure == {"sales": 1}
    kind, key, col, sv, tv = r.records[0]
    assert (kind, col, sv, tv) == (MEASURE_MISMATCH, "sales", "100", "101")
    assert json.loads(key) == {"month": "2025-01", "region": "EU"}
    assert compare_grids(src, tgt, DIMS, [MeasureSpec("sales", abs_tol=1)]).rows_mismatched == 0
    assert compare_grids(src, tgt, DIMS, [MeasureSpec("sales", rel_tol=0.01)]).rows_mismatched == 0


def test_float_noise_is_not_a_difference():
    assert within(0.1 + 0.2, 0.3, MeasureSpec("x"))
    assert not within(0.3001, 0.3, MeasureSpec("x"))


def test_missing_rows_both_ways():
    src = [row("a", "EU", 1), row("b", "EU", 2)]
    tgt = [row("b", "EU", 2), row("c", "EU", 3)]
    r = compare_grids(src, tgt, DIMS, SALES)
    assert (r.missing_in_target, r.missing_in_source, r.common) == (1, 1, 1)
    kinds = sorted(x[0] for x in r.records)
    assert kinds == ["missing_in_source", "missing_in_target"]


def test_blank_equals_zero_for_dropped_rows_and_blank_values():
    # The model dropped the all-blank row; the table has it with zeros.
    src = [row("a", "EU", 0), row("b", "EU", None)]
    tgt = [row("b", "EU", 0.0)]
    r = compare_grids(src, tgt, DIMS, SALES)
    assert (r.missing_in_target, r.rows_mismatched, r.common) == (0, 0, 2)
    strict = compare_grids(src, tgt, DIMS, SALES, blank_equals_zero=False)
    assert strict.missing_in_target == 1 and strict.rows_mismatched == 1


def test_blank_member_only_in_the_model_is_unmatched_in_model():
    src = [row("a", "EU", 5)]
    tgt = [row("a", "EU", 5), row("a", None, 7)]
    r = compare_grids(src, tgt, DIMS, SALES, model_sides=frozenset({"target"}))
    assert r.unmatched_in_model == 1 and r.missing_in_source == 0
    assert r.records[0][0] == UNMATCHED_IN_MODEL
    # The same row on a table side is an ordinary missing row.
    r2 = compare_grids(src, tgt, DIMS, SALES)
    assert r2.missing_in_source == 1 and r2.unmatched_in_model == 0


def test_null_keys_match_each_other():
    r = compare_grids([row("a", None, 1)], [row("a", None, 1)], DIMS, SALES)
    assert r.common == 1 and r.records == []


def test_duplicate_keys_are_refused():
    with pytest.raises(ValueError, match="two rows"):
        compare_grids(
            [row(dt.date(2025, 1, 1), "EU", 1), row(dt.datetime(2025, 1, 1), "EU", 2)],
            [],
            DIMS,
            SALES,
        )


def test_records_capped_counts_complete():
    src = [row(str(i), "EU", i) for i in range(5)]
    tgt = [row(str(i), "EU", i + 1) for i in range(5)]
    r = compare_grids(src, tgt, DIMS, SALES, cap=2)
    assert r.rows_mismatched == 5 and len(r.records) == 2 and not r.complete


def test_masked_measure_values_are_hashed():
    r = compare_grids([row("a", "EU", 1)], [row("a", "EU", 2)], DIMS, SALES, masked={"sales"})
    assert len(r.records[0][3]) == 64 and r.records[0][3] != "1"


def test_no_dimensions_compares_totals():
    r = compare_grids([{"sales": 10}], [{"sales": 10.0}], [], SALES)
    assert r.common == 1 and r.rows_mismatched == 0


# --- pinning and SQL -------------------------------------------------------------------

UTC = dt.UTC


def test_pinned_version_is_the_last_commit_before_the_refresh():
    hist = [
        (1, dt.datetime(2026, 12, 1, tzinfo=UTC)),
        (2, dt.datetime(2026, 12, 10, tzinfo=UTC)),
        (3, dt.datetime(2026, 12, 20, tzinfo=UTC)),
    ]
    assert pinned_version(hist, dt.datetime(2026, 12, 14, tzinfo=UTC)) == 2
    assert pinned_version(hist, dt.datetime(2027, 1, 1, tzinfo=UTC)) == 3  # unchanged since
    assert pinned_version(hist, dt.datetime(2026, 11, 1, tzinfo=UTC)) is None  # too old


def test_parse_refresh_time():
    t = parse_refresh_time("2026-12-14T09:12:33.45Z")
    assert t.tzinfo is not None and t.hour == 9


def test_grid_sql():
    sql = grid_sql(
        "sandbox.recon_test.orders_target",
        [("month", "trunc(order_date, 'MM')"), ("region", "region")],
        [("sales", "sum(amount)")],
        3,
        "status <> 'X'",
    )
    assert sql == (
        "SELECT trunc(order_date, 'MM') AS `month`, region AS `region`,"
        " CAST(sum(amount) AS DOUBLE) AS `sales`"
        " FROM `sandbox`.`recon_test`.`orders_target` VERSION AS OF 3"
        " WHERE status <> 'X' GROUP BY ALL"
    )
    assert "GROUP BY" not in grid_sql("a.b.c", [], [("s", "sum(x)")], None, None)


def test_same_data_version_skips_only_file_tidying_commits():
    from recon_engine.measure_compare import same_data_version

    hist = [(3, "OPTIMIZE"), (4, "VACUUM START"), (5, "VACUUM END"), (6, "WRITE"), (7, "OPTIMIZE")]
    assert same_data_version(hist, 3) == (5, ["VACUUM START", "VACUUM END"])
    assert same_data_version(hist, 6) == (7, ["OPTIMIZE"])
    assert same_data_version([(1, "WRITE"), (2, "MERGE")], 1) == (1, [])
