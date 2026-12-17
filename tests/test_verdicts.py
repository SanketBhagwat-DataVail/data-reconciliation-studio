from recon_engine import verdicts as vd
from recon_engine.results import DDL, ddl_columns, missing_columns


def v(name, passed, observed=0, details=None, engine="datacompy", complete=True, dups=None):
    return vd.check_verdict(
        name,
        passed,
        observed,
        details or {},
        engine=engine,
        detail_complete=complete,
        duplicates=dups,
    )


def test_plain_pass_and_fail():
    assert v("row_count", True) == (vd.PASSED, None)
    assert v("schema", False, 1) == (vd.FAILED, None)
    assert v("aggregate:sum(amount)", True, engine="lakebridge") == (vd.PASSED, None)


def test_lakebridge_row_checks_are_at_best_passed_with_limits():
    assert v("rows_mismatched", True, 0, engine="lakebridge") == (
        vd.PASSED_WITH_LIMITS,
        vd.TRAILING_SPACES,
    )
    assert v("column:amount", True, 0, engine="lakebridge")[0] == vd.PASSED_WITH_LIMITS
    # A failure stays a failure, with its limits as the note.
    assert v("missing_in_target", False, 5, engine="lakebridge") == (vd.FAILED, vd.TRAILING_SPACES)


def test_sampled_detail():
    assert v("missing_in_source", True, 12, complete=False) == (vd.PASSED_WITH_LIMITS, vd.SAMPLE)
    # Nothing found: the sample does not limit this check.
    assert v("missing_in_source", True, 0, complete=False) == (vd.PASSED, None)
    verdict, note = v(
        "column:status",
        True,
        3339,
        {"counted_from_sample": True},
        engine="lakebridge",
        complete=False,
    )
    assert verdict == vd.PASSED_WITH_LIMITS
    assert note == "trailing spaces not compared; count is at least 3,339 (detail is a sample)"


def test_couldnt_compare():
    assert v("row_hash", None, details={"skipped": "not in the MVP"}) == (
        vd.NOT_COMPARED,
        "not in the MVP",
    )
    assert v(
        "column_compare",
        None,
        details={"skipped": "duplicate join keys"},
        dups={"source": 10000, "target": 0},
    ) == (vd.NOT_COMPARED, "10,000 duplicate keys in the source")


def test_apply_and_run_verdict():
    checks = [
        {"check_name": "row_count", "passed": True, "observed": 0.0, "details": {}},
        {"check_name": "duplicate_keys_source", "passed": False, "observed": 7.0, "details": {}},
        {
            "check_name": "column_compare",
            "passed": None,
            "observed": None,
            "details": {"skipped": "duplicate join keys"},
        },
        {
            "check_name": "rows_mismatched",
            "passed": True,
            "observed": 0,
            "details": {},
            "verdict": "PASSED",  # stored by the runner: kept
            "verdict_note": None,
        },
    ]
    out = vd.apply(checks, "lakebridge", True)
    assert [c["verdict"] for c in out] == [vd.PASSED, vd.FAILED, vd.NOT_COMPARED, vd.PASSED]
    assert out[2]["verdict_note"] == "7 duplicate keys in the source"
    assert vd.run_verdict([c["verdict"] for c in out]) == vd.FAILED
    assert vd.run_verdict([vd.PASSED, vd.NOT_COMPARED, vd.PASSED_WITH_LIMITS]) == vd.NOT_COMPARED
    assert vd.run_verdict([vd.PASSED, vd.PASSED_WITH_LIMITS]) == vd.PASSED_WITH_LIMITS
    assert vd.run_verdict([]) == vd.PASSED


def test_legacy_run_status():
    assert vd.legacy_run_status("PASSED", "lakebridge", True) == vd.PASSED_WITH_LIMITS
    assert vd.legacy_run_status("PASSED", "datacompy", False) == vd.PASSED_WITH_LIMITS
    assert vd.legacy_run_status("PASSED", "datacompy", True) == vd.PASSED
    assert vd.legacy_run_status("FAILED", "lakebridge", True) == vd.FAILED
    assert vd.legacy_run_status("ERROR", None, None) == "ERROR"


def test_compared_line():
    run = {
        "source_table": "sandbox.recon_test.orders_source",
        "target_table": "sandbox.recon_test.orders_target",
        "source_rows": 9990000,
        "target_rows": 9984995,
        "source_version": 3,
        "target_version": 3,
        "started_at": "2026-12-14T09:05:11.123Z",
        "engine": "lakebridge",
    }
    line = vd.compared_line(run, {"join_keys": ["order_id"], "target_filter": "region = 'EAST'"})
    assert line == (
        "sandbox.recon_test.orders_source vs sandbox.recon_test.orders_target,"
        " 9,990,000 vs 9,984,995 rows, key order_id, target filtered,"
        " Delta versions 3 / 3, read 2026-12-14 09:05 UTC, engine lakebridge"
    )


def test_new_columns_reach_existing_tables():
    cols = [n for n, _ in ddl_columns(DDL["recon_check_result"])]
    assert cols[-2:] == ["verdict", "verdict_note"]
    old = cols[:-2]
    assert missing_columns(DDL["recon_check_result"], [c.upper() for c in old]) == [
        ("verdict", "STRING"),
        ("verdict_note", "STRING"),
    ]
    assert missing_columns(DDL["recon_check_result"], cols) == []
    # Types with angle brackets survive the split.
    assert ("routing_reasons", "ARRAY<STRING>") in ddl_columns(DDL["recon_run_summary"])


MEASURE_CONFIG = {
    "source": {"catalog": "sandbox", "schema": "recon_test", "table": "orders_target"},
    "target": {
        "kind": "powerbi_model",
        "connection": "recon_pbi",
        "workspace_id": "w",
        "dataset_id": "d",
        "workspace_name": "recon-pb0",
        "dataset_name": "recon_orders_demo",
    },
    "measure_check": {
        "dimensions": [{"alias": "month"}, {"alias": "region"}],
        "measures": [{"alias": "sales"}, {"alias": "orders"}],
    },
}


def test_measure_compared_line_names_the_layer_refresh_and_version():
    run = {
        "engine": "measure_grid",
        "source_table": "sandbox.recon_test.orders_target",
        "target_table": "powerbi:w/d",
        "source_rows": 165,
        "target_rows": 165,
        "started_at": "2026-12-17T10:36:32Z",
        "evidence": '{"source": {"connector": "databricks", "delta_version": 5,'
        ' "version_at_refresh": 3}, "target": {"connector": "powerbi",'
        ' "model_refresh": {"end_time": "2026-12-14T16:51:25.843Z"}}}',
    }
    line = vd.compared_line(run, MEASURE_CONFIG)
    assert line.startswith("Measure check (consumption layer): sandbox.recon_test.orders_target")
    assert "vs Power BI model recon-pb0 / recon_orders_demo" in line
    assert "165 vs 165 grid rows at month × region" in line
    assert "model refreshed 2026-12-14 16:51 UTC" in line
    assert "Delta version 5 (same rows as version 3, current at the refresh)" in line


def test_sampled_measure_cells_are_passed_with_limits():
    v, note = vd.check_verdict(
        "measure:sales", True, 3, {"pct": 0.1}, engine="measure_grid", detail_complete=False
    )
    assert v == vd.PASSED_WITH_LIMITS and note == vd.SAMPLE
