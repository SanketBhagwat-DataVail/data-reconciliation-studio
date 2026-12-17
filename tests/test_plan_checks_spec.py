import pytest

from recon_engine.checks import (
    duplicate_check,
    mismatch_checks,
    missing_check,
    row_count_check,
    schema_check,
    skipped,
)
from recon_engine.lakebridge_spec import lakebridge_table_kwargs, threshold_type
from recon_engine.models import ReconConfig
from recon_engine.plan import PlanError, plan_columns
from tests.test_models import base

SRC = {
    "order_id": "bigint",
    "amount": "decimal(18,2)",
    "status": "string",
    "cust_nm": "string",
    "legacy_flag": "string",
}
TGT = {
    "ORDER_ID": "bigint",
    "amount": "decimal(18,4)",
    "status": "string",
    "customer_name": "string",
    "etl_load_ts": "timestamp",
}


def cfg(**kw) -> ReconConfig:
    return ReconConfig.model_validate(base(**kw))


# ---------- plan ----------


def test_plan_common_columns_mapping_and_differences():
    plan = plan_columns(
        cfg(column_mapping=[{"source": "cust_nm", "target": "customer_name"}]), SRC, TGT
    )
    assert plan.key_columns == ["ORDER_ID"]  # resolved case-insensitively to target name
    assert plan.compare_columns == ["amount", "status", "customer_name"]
    assert plan.source_names["customer_name"] == "cust_nm"
    assert plan.only_in_source == ["legacy_flag"]
    assert plan.only_in_target == ["etl_load_ts"]
    assert plan.type_mismatches == [("amount", "decimal(18,2)", "decimal(18,4)")]
    assert "`cust_nm` AS `customer_name`" in plan.source_select


def test_plan_exclusions_remove_from_both_sides():
    plan = plan_columns(cfg(exclude_columns=["etl_load_ts", "legacy_flag"]), SRC, TGT)
    # Without a mapping, cust_nm/customer_name are unmatched on each side.
    assert plan.only_in_source == ["cust_nm"] and plan.only_in_target == ["customer_name"]
    assert "etl_load_ts" not in plan.all_columns and "legacy_flag" in plan.excluded


def test_plan_transform_skips_type_check():
    plan = plan_columns(
        cfg(
            column_mapping=[
                {
                    "source": "amount",
                    "target": "amount",
                    "source_transform": "cast(amount as decimal(18,4))",
                }
            ]
        ),
        SRC,
        TGT,
    )
    assert plan.type_mismatches == []
    assert "cast(amount as decimal(18,4)) AS `amount`" in plan.source_select


@pytest.mark.parametrize(
    "overrides, msg",
    [
        ({"join_keys": ["etl_load_ts"]}, "join key"),
        ({"tolerances": [{"column": "nope", "abs_tol": 1}]}, "tolerance"),
        ({"masked_columns": ["legacy_flag"]}, "masked"),
        ({"column_mapping": [{"source": "zzz", "target": "status"}]}, "mapping source"),
        ({"checks": {"aggregates": [{"function": "sum", "columns": ["x"]}]}}, "aggregate"),
    ],
)
def test_plan_rejects_unknown_columns(overrides, msg):
    with pytest.raises(PlanError, match=msg):
        plan_columns(cfg(**overrides), SRC, TGT)


# ---------- checks ----------


def test_row_count_and_missing_thresholds():
    rc = row_count_check(1000, 990, max_diff_pct=1.0)
    assert rc.passed and rc.observed == 1.0
    assert not row_count_check(1000, 989, 1.0).passed
    m = missing_check("target", 5, 1000, max_pct=0.5)
    assert m.passed and m.details["pct"] == 0.5
    assert not missing_check("target", 6, 1000, 0.5).passed


def test_schema_and_duplicate_checks():
    plan = plan_columns(cfg(), SRC, TGT)
    s = schema_check(plan)
    assert s.passed is False and "etl_load_ts" in s.details["only_in_target"]
    assert duplicate_check("source", 0, 0).passed
    d = duplicate_check("source", 10, 12)
    assert d.passed is False and d.details["surplus_rows"] == 12


def test_mismatch_checks_and_status():
    out = mismatch_checks(10, 1000, {"amount": 10, "status": 0}, max_pct=1.0, sampled=False)
    assert [c.name for c in out] == ["rows_mismatched", "column:amount", "column:status"]
    assert all(c.passed for c in out)
    assert skipped("x", "why").passed is None


# ---------- lakebridge spec ----------


def test_lakebridge_kwargs():
    config = cfg(
        column_mapping=[{"source": "cust_nm", "target": "customer_name"}],
        exclude_columns=["etl_load_ts"],
        tolerances=[{"column": "amount", "abs_tol": 0.011}, {"column": "status", "rel_tol": 0.05}],
        source_filter="order_id % 1000 <> 8",
        mismatch_sample_cap=100_000,
    )
    plan = plan_columns(config, SRC, TGT)
    kw, warnings = lakebridge_table_kwargs(config, plan, TGT)
    assert kw["join_columns"] == ["order_id"]
    assert kw["drop_columns"] == ["etl_load_ts", "legacy_flag"]
    assert kw["column_mapping"] == [{"source_name": "cust_nm", "target_name": "customer_name"}]
    assert kw["column_thresholds"][0] == {
        "column_name": "amount",
        "lower_bound": "-0.011",
        "upper_bound": "0.011",
        "type": "decimal",
    }
    assert kw["column_thresholds"][1]["upper_bound"] == "5%"
    assert kw["filters"] == {"source": "order_id % 1000 <> 8", "target": None}
    assert kw["sample_value"] == 50_000 and warnings


def test_threshold_type_names():
    assert threshold_type("decimal(18,2)") == "decimal"
    assert threshold_type("integer") == "int"
    assert threshold_type("timestamp") == "timestamp"


# ---------- Lakebridge source (C5) ----------

SQL_SOURCE = {
    "system": "sqlserver",
    "connection": "sales_sql",
    "catalog": "sales_sql",
    "schema": "dbo",
    "table": "orders",
}


def test_lakebridge_source_databricks():
    from recon_engine.lakebridge_spec import lakebridge_source

    assert lakebridge_source(cfg()) == {
        "dialect": "databricks",
        "catalog": "sandbox",
        "schema": "recon_test",
    }


def test_lakebridge_source_sqlserver_reads_the_database_through_the_connection():
    from recon_engine.lakebridge_spec import lakebridge_source

    assert lakebridge_source(cfg(source=SQL_SOURCE), "sales-db") == {
        "dialect": "tsql",
        "catalog": "sales-db",  # the SQL Server database, not the foreign catalog
        "schema": "dbo",
        "uc_connection_name": "sales_sql",
    }
    with pytest.raises(ValueError):
        lakebridge_source(cfg(source=SQL_SOURCE))
