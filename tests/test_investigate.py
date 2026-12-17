import csv
import io

import pytest

from app.backend import investigate as inv

CHECKS = [
    {"check_name": "missing_in_target", "observed": 100.0, "details": {"pct": 0.1}},
    {"check_name": "missing_in_source", "observed": 40.0, "details": {"pct": 0.04}},
    {"check_name": "duplicate_keys_source", "observed": 3.0, "details": {"surplus_rows": 3}},
    {
        "check_name": "column:amount",
        "observed": 250.0,
        "details": {"pct": 0.25, "counted_from_sample": False},
    },
    {
        "check_name": "column:status",
        "observed": 30.0,
        "details": {"pct": 0.03, "counted_from_sample": False},
    },
]


def stored(t, c, n):
    return {"mismatch_type": t, "column_name": c, "rows": n}


def test_groups_complete_and_sampled():
    g = inv.groups(
        [
            stored("value_mismatch", "status", 30),
            stored("value_mismatch", "amount", 100),  # capped
            stored("missing_in_target", None, 100),
            stored("missing_in_source", None, 40),
            stored("duplicate_key_source", None, 3),
        ],
        CHECKS,
    )
    by = {(x["mismatch_type"], x["column_name"]): x for x in g}
    assert by[("value_mismatch", "amount")]["total"] == 250
    assert by[("value_mismatch", "amount")]["complete"] is False
    assert by[("value_mismatch", "status")]["complete"] is True
    assert by[("missing_in_target", None)]["total"] == 100
    assert by[("duplicate_key_source", None)]["complete"] is True
    # Largest full count first.
    assert g[0]["column_name"] == "amount"

    hot = inv.hotspots(g)
    assert [h["column_name"] for h in hot] == ["amount", "status"]
    assert hot[0]["pct"] == 0.25


def test_groups_lower_bound_from_lakebridge_sample():
    checks = [
        {
            "check_name": "column:amount",
            "observed": 10.0,
            "details": {"pct": 0.01, "counted_from_sample": True},
        }
    ]
    (g,) = inv.groups([stored("value_mismatch", "amount", 10)], checks)
    assert g["total_is_lower_bound"] is True
    assert g["complete"] is False


def test_groups_unknown_total():
    (g,) = inv.groups([stored("value_mismatch", "ghost", 5)], [])
    assert g["total"] is None and g["complete"] is None


def test_detail_note():
    assert inv.detail_note("datacompy", True, 10_000).startswith("Complete")
    assert "10,000" in inv.detail_note("datacompy", False, 10_000)
    assert "lower bounds" in inv.detail_note("lakebridge", False, 5)
    assert inv.detail_note(None, None, None).startswith("Unknown")


def test_where_clause():
    where, params = inv.where_clause(None, None, None)
    assert where == "run_id = :run_id" and params == {}
    where, params = inv.where_clause("value_mismatch", "amount", "  42 ")
    assert ":mismatch_type" in where and ":column_name" in where and ":key" in where
    assert params == {"mismatch_type": "value_mismatch", "column_name": "amount", "key": "42"}
    # Values never reach the SQL text.
    where, _ = inv.where_clause(None, "x' OR 1=1 --", "' OR 1=1 --")
    assert "OR 1=1" not in where
    with pytest.raises(inv.FilterError):
        inv.where_clause("drop table", None, None)
    with pytest.raises(inv.FilterError):
        inv.where_clause(None, None, "k" * (inv.KEY_MAX + 1))


def test_page_sql_bounds():
    sql = inv.page_sql("`c`.`s`.`recon_mismatch`", "run_id = :run_id", 50, 100)
    assert sql.endswith("LIMIT 50 OFFSET 100")
    with pytest.raises(inv.FilterError):
        inv.page_sql("t", "w", 0, 0)
    with pytest.raises(inv.FilterError):
        inv.page_sql("t", "w", 10, -1)


def test_csv_export_guards_formulas():
    rows = [
        {
            "mismatch_type": "value_mismatch",
            "column_name": "amount",
            "key_json": '{"order_id":"1"}',
            "source_value": '=HYPERLINK("x")',
            "target_value": "-5",
            "is_sampled": True,
        },
        {
            "mismatch_type": "missing_in_target",
            "column_name": None,
            "key_json": '{"order_id":"2"}',
            "source_value": '{"order_id":"2","email":"ab12"}',
            "target_value": None,
            "is_sampled": False,
        },
    ]
    text = "".join(inv.csv_chunks("77", iter([rows[:1], rows[1:]])))
    out = list(csv.reader(io.StringIO(text)))
    assert out[0] == inv.EXPORT_COLUMNS
    assert out[1][4] == '\'=HYPERLINK("x")'
    assert out[1][5] == "-5"  # numbers stay numbers
    assert inv.csv_cell("-1+cmd") == "'-1+cmd"
    assert inv.csv_cell("@SUM(A1)") == "'@SUM(A1)"
    assert out[1][6] == "true"
    assert out[2][2] == "" and out[2][5] == ""
    assert out[2][4] == '{"order_id":"2","email":"ab12"}'


def test_overall_complete():
    done = {"complete": True}
    part = {"complete": False}
    assert inv.overall_complete(False, [done]) is False  # the run's flag wins
    assert inv.overall_complete(None, [done, done]) is True  # e.g. stopped at the key gate
    assert inv.overall_complete(None, [done, part]) is False
    assert inv.overall_complete(None, [done, {"complete": None}]) is None
    assert inv.overall_complete(None, []) is None


# ---------- measure checks (PB5) ----------


def test_measure_groups_take_their_counts_from_the_measure_checks():
    stored = [
        {"mismatch_type": "measure_mismatch", "column_name": "sales", "rows": 165},
        {"mismatch_type": "unmatched_in_model", "column_name": None, "rows": 1},
    ]
    checks = [
        {"check_name": "measure:sales", "observed": 165, "details": {"pct": 100.0}},
        {"check_name": "unmatched_in_model", "observed": 1, "details": {}},
    ]
    g = {x["mismatch_type"]: x for x in inv.groups(stored, checks)}
    assert g["measure_mismatch"]["total"] == 165 and g["measure_mismatch"]["complete"]
    assert g["unmatched_in_model"]["total"] == 1
    assert inv.where_clause("measure_mismatch", "sales", None)[1] == {
        "mismatch_type": "measure_mismatch",
        "column_name": "sales",
    }


def test_difference_is_target_minus_source_with_percentage():
    row = {"mismatch_type": "measure_mismatch", "source_value": "48779", "target_value": "49786"}
    d, pct = inv.difference(row)
    assert d == 1007 and pct == pytest.approx(2.0644, abs=1e-4)
    assert inv.difference({**row, "source_value": "0"}) == (49786, None)
    assert inv.difference({**row, "target_value": "[hidden]"}) == (None, None)
    assert inv.difference({**row, "mismatch_type": "missing_in_target"}) == (None, None)
    assert inv.with_difference([row])[0]["difference"] == 1007


def test_measure_csv_adds_difference_columns():
    rows = [
        {
            "mismatch_type": "measure_mismatch",
            "column_name": "orders",
            "key_json": '{"month": "2024-01-01", "region": "CENTRAL"}',
            "source_value": "48779",
            "target_value": "49786",
            "is_sampled": False,
        }
    ]
    text = "".join(inv.csv_chunks("r1", [rows], measure=True))
    header, line = list(csv.reader(io.StringIO(text)))
    assert header == inv.MEASURE_EXPORT_COLUMNS
    assert dict(zip(header, line, strict=True))["difference"] == "1007.0"
    big = {**rows[0], "source_value": "293318331.85", "target_value": "299383941.14"}
    assert inv.difference(big)[0] == 6065609.29
    assert dict(zip(header, line, strict=True))["difference_pct"] == "2.064413"


def test_hotspots_sql_and_groups():
    sql = inv.hotspots_sql("c.s.recon_mismatch", "run_id = :run_id")
    assert "explode(from_json(key_json, 'map<string,string>'))" in sql
    assert f"<= {inv.HOTSPOT_TOP}" in sql
    out = inv.hotspot_groups(
        [
            {"dimension": "month", "value": "2024-01-01", "cells": 10, "abs_difference": 5.0},
            {"dimension": "region", "value": "EAST", "cells": 3, "abs_difference": None},
        ]
    )
    assert [g["dimension"] for g in out] == ["month", "region"]
    assert out[1]["values"] == [{"value": "EAST", "cells": 3, "abs_difference": None}]


def test_evidence_csv_flattens_sides_and_queries():
    ev = {
        "run_as": "someone",
        "target": {"connector": "powerbi", "queries": ["EVALUATE 1", "=EVALUATE 2"]},
        "source": {"delta_version": 5, "model": {"end_time": "t"}},
    }
    rows = inv.evidence_rows(ev)
    assert ("run", "run_as", "someone") in rows
    assert ("target", "queries[2]", "=EVALUATE 2") in rows
    assert ("source", "model.end_time", "t") in rows
    text = inv.evidence_csv("r1", ev)
    assert "'=EVALUATE 2" in text  # formula guard


def test_measure_detail_note():
    assert "cell" in inv.detail_note("measure_grid", True, None)
    assert "cells are stored" in inv.detail_note("measure_grid", False, 10_000)
