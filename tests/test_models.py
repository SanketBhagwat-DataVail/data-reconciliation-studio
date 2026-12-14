import pytest
from pydantic import ValidationError

from recon_engine.models import ReconConfig


def base(**overrides) -> dict:
    cfg = {
        "name": "orders_silver_vs_gold",
        "source": {"catalog": "sandbox", "schema": "recon_test", "table": "orders_source"},
        "target": {"catalog": "sandbox", "schema": "recon_test", "table": "orders_target"},
        "join_keys": ["order_id"],
    }
    cfg.update(overrides)
    return cfg


def test_minimal_config_defaults():
    cfg = ReconConfig.model_validate(base())
    assert cfg.source.full_name == "sandbox.recon_test.orders_source"
    assert cfg.checks.row_count and cfg.checks.column_compare
    assert cfg.engine == "auto"


def test_json_round_trip_is_lossless():
    cfg = ReconConfig.model_validate(
        base(
            tolerances=[{"column": "amount", "abs_tol": 0.01}],
            checks={
                "aggregates": [{"function": "sum", "columns": ["amount"], "group_by": ["region"]}]
            },
            options={"ignore_case": True},
            column_mapping=[
                {
                    "source": "cust_nm",
                    "target": "customer_name",
                    "source_transform": "trim(cust_nm)",
                }
            ],
            source_filter="order_date >= '2026-01-01'",
        )
    )
    again = ReconConfig.from_json(cfg.to_json())
    assert again == cfg
    assert '"schema": "recon_test"' in cfg.to_json()


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"join_keys": []}, "column_compare needs join_keys"),
        ({"join_keys": ["id", "ID"]}, "duplicate columns"),
        ({"exclude_columns": ["order_id"]}, "join keys cannot be excluded"),
        ({"source_filter": "1=1; drop table x"}, "single read-only expression"),
        ({"source_filter": "status = 'x' -- comment"}, "single read-only expression"),
        ({"target_filter": "  "}, "empty"),
        ({"name": "bad name"}, "invalid identifier"),
        ({"full_detail": True, "engine": "lakebridge"}, "full_detail needs the datacompy"),
        (
            {"tolerances": [{"column": "a", "abs_tol": 1}, {"column": "A", "rel_tol": 1}]},
            "one tolerance per column",
        ),
        ({"unknown_field": 1}, "Extra inputs"),
        ({"thresholds": {"max_mismatch_pct": 150}}, "less than or equal to 100"),
    ],
)
def test_invalid_configs_rejected(overrides, message):
    with pytest.raises(ValidationError, match=message):
        ReconConfig.model_validate(base(**overrides))


def test_external_source_requires_connection():
    with pytest.raises(ValidationError, match="needs a Unity Catalog connection"):
        ReconConfig.model_validate(
            base(source={"system": "sqlserver", "catalog": "c", "schema": "dbo", "table": "t"})
        )
    ok = ReconConfig.model_validate(
        base(
            source={
                "system": "sqlserver",
                "catalog": "recon_test",
                "schema": "dbo",
                "table": "orders",
                "connection": "sqlserver_recon",
            }
        )
    )
    assert ok.source.connection == "sqlserver_recon"


def test_target_must_be_databricks():
    with pytest.raises(ValidationError, match="target must be a Databricks table"):
        ReconConfig.model_validate(
            base(
                target={
                    "system": "snowflake",
                    "catalog": "c",
                    "schema": "s",
                    "table": "t",
                    "connection": "x",
                }
            )
        )


def test_keyless_row_hash_allowed():
    cfg = ReconConfig.model_validate(
        base(join_keys=[], checks={"column_compare": False, "row_hash": True})
    )
    assert cfg.checks.row_hash


def test_config_is_immutable():
    cfg = ReconConfig.model_validate(base())
    with pytest.raises(ValidationError):
        cfg.name = "other"


def test_content_hash_ignores_formatting_but_not_content():
    import json

    from recon_engine.models import ReconConfig

    raw = {
        "name": "h",
        "source": {"catalog": "c", "schema": "s", "table": "a"},
        "target": {"catalog": "c", "schema": "s", "table": "b"},
        "join_keys": ["id"],
    }
    compact = ReconConfig.from_json(json.dumps(raw))
    pretty = ReconConfig.from_json(json.dumps(raw, indent=4).replace("\n", "\r\n"))
    assert compact.content_hash() == pretty.content_hash()
    changed = ReconConfig.from_json(json.dumps({**raw, "join_keys": ["id2"]}))
    assert changed.content_hash() != compact.content_hash()
