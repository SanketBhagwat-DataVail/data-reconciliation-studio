"""Config contract version 2 (PB1): Power BI model sides and measure checks."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from recon_engine.models import PowerBIModelSide, ReconConfig, TableRef

WS = "e7e5a1da-8c2a-4301-96f4-94342b269294"
DS = "A53B02CC-42F3-4259-BAD0-AF20B8BC30EA"

# Hashes of the v1 configs before version 2 existed. Runs record these and the app
# links runs to config versions by them, so they must never change.
V1_HASHES = {
    "orders_datacompy.json": "b9bef69b34cd11262ce9fd6351d1ddd553febd52c2a0e10238355057d08d82fa",
    "orders_gate.json": "3d1e9a60742f6390b5c2738778e7899601cbfcab286e2392863abb171e852ece",
    "orders_lakebridge.json": "00d785e5928f08eec23592f44b5a05b1f79f0637d2d4db4a6727ae4287dc6b62",
}
MINIMAL_V1_HASH = "a9e578f3888d980890bf3e14a11ead3913f1ddc0bcbbfb8183bf20d6d4621677"
CONFIGS = Path(__file__).resolve().parents[1] / "configs"


def model_side(**overrides) -> dict:
    return {
        "kind": "powerbi_model",
        "connection": "recon_pbi",
        "workspace_id": WS,
        "dataset_id": DS,
        **overrides,
    }


def measure_config(**overrides) -> dict:
    cfg = {
        "name": "sales_by_month_region",
        "source": {"catalog": "sandbox", "schema": "recon_test", "table": "orders_target"},
        "target": model_side(),
        "measure_check": {
            "dimensions": [
                {
                    "alias": "month",
                    "source": {"column": "order_month"},
                    "target": {"table": "Orders", "column": "Month"},
                },
                {
                    "alias": "region",
                    "source": {"column": "region"},
                    "target": {"table": "Orders", "column": "Region"},
                },
            ],
            "measures": [
                {
                    "alias": "sales",
                    "source": "sum(amount)",
                    "target": "Sales Amount",
                    "abs_tol": 0.01,
                },
                {"alias": "orders", "source": "count(*)", "target": "Order Count"},
            ],
        },
    }
    cfg.update(overrides)
    return cfg


@pytest.mark.parametrize("name", sorted(V1_HASHES))
def test_v1_config_files_keep_their_hash(name):
    cfg = ReconConfig.from_json((CONFIGS / name).read_text())
    assert cfg.schema_version == 1
    assert cfg.content_hash() == V1_HASHES[name]
    assert "measure_check" not in cfg.to_json()


def test_v1_without_version_field_stays_v1():
    raw = {
        "name": "h",
        "source": {"catalog": "c", "schema": "s", "table": "a"},
        "target": {"catalog": "c", "schema": "s", "table": "b"},
        "join_keys": ["id"],
    }
    cfg = ReconConfig.model_validate(raw)
    assert cfg.schema_version == 1
    assert isinstance(cfg.source, TableRef)
    assert cfg.content_hash() == MINIMAL_V1_HASH
    # A stored v1 version reloads to the same object and hash.
    again = ReconConfig.from_json(cfg.to_json())
    assert again == cfg and again.content_hash() == MINIMAL_V1_HASH


def test_measure_config_parses_as_v2_with_no_row_checks():
    cfg = ReconConfig.model_validate(measure_config())
    assert cfg.schema_version == 2
    assert isinstance(cfg.target, PowerBIModelSide)
    assert cfg.target.dataset_id == DS.lower()
    assert cfg.has_model_side
    c = cfg.checks
    assert not (c.row_count or c.schema_ or c.column_compare or c.row_hash)
    assert cfg.measure_check.blank_equals_zero


def test_measure_config_round_trip_and_hash():
    cfg = ReconConfig.model_validate(measure_config())
    text = cfg.to_json()
    again = ReconConfig.from_json(text)
    assert again == cfg
    assert again.content_hash() == cfg.content_hash()
    data = json.loads(text)
    assert data["schema_version"] == 2
    assert data["target"]["kind"] == "powerbi_model"
    assert "kind" not in data["source"]  # table sides keep the v1 shape
    changed = ReconConfig.model_validate(
        measure_config(target=model_side(dataset_id="00000000-0000-0000-0000-000000000001"))
    )
    assert changed.content_hash() != cfg.content_hash()


def test_model_to_model_and_table_to_table_measure_checks():
    both_models = measure_config(source=model_side())
    both_models["measure_check"]["dimensions"][0]["source"] = {"table": "Orders", "column": "Month"}
    both_models["measure_check"]["dimensions"][1]["source"] = {
        "table": "Orders",
        "column": "Region",
    }
    for m in both_models["measure_check"]["measures"]:
        m["source"] = m["target"]
    assert ReconConfig.model_validate(both_models).source.kind == "powerbi_model"

    tables = measure_config(
        target={"catalog": "sandbox", "schema": "recon_test", "table": "orders_source"}
    )
    for d in tables["measure_check"]["dimensions"]:
        d["target"] = d["source"]
    for m in tables["measure_check"]["measures"]:
        m["target"] = m["source"]
    assert ReconConfig.model_validate(tables).schema_version == 2


def test_names_with_quotes_and_brackets_are_allowed_in_the_model():
    cfg = measure_config()
    cfg["measure_check"]["dimensions"][0]["target"] = {"table": "Order's", "column": "Month [x]"}
    cfg["measure_check"]["measures"][0]["target"] = "Sales ]] YTD"
    assert ReconConfig.model_validate(cfg)


def _mc_edit(path, value):
    cfg = measure_config()
    node = cfg["measure_check"]
    *parents, last = path
    for p in parents:
        node = node[p]
    node[last] = value
    return cfg


@pytest.mark.parametrize(
    "cfg, message",
    [
        (measure_config(schema_version=1), "need schema_version 2"),
        (
            {
                **measure_config(),
                "measure_check": None,
                "join_keys": ["id"],
            },
            "Power BI model side needs a measure_check",
        ),
        (measure_config(checks={"row_count": True}), "runs no row checks"),
        (measure_config(join_keys=["region"]), "uses its dimensions as the key"),
        (measure_config(engine="lakebridge"), "datacompy engine"),
        (measure_config(target_filter="1 = 1"), "queried unfiltered"),
        (measure_config(target=model_side(workspace_id="recon-pb0")), "GUID"),
        (measure_config(target=model_side(connection="bad name")), "invalid identifier"),
        (measure_config(target=model_side(extra=1)), "Extra inputs"),
        (_mc_edit(["dimensions", 0, "target"], {"column": "Month"}), "needs a table"),
        (
            _mc_edit(["dimensions", 0, "source"], {"table": "T", "column": "order_month"}),
            "takes no table",
        ),
        (_mc_edit(["dimensions", 0, "source"], {"column": "(select 1)"}), "row.s own columns"),
        (_mc_edit(["measures", 0, "source"], "(select max(x) from t)"), "row's own columns"),
        (_mc_edit(["measures", 0, "target"], "Sales\nAmount"), "control characters"),
        (_mc_edit(["measures", 1, "alias"], "MONTH"), "aliases must be unique"),
        (_mc_edit(["measures"], []), "at least 1 item"),
        (_mc_edit(["measures", 0, "abs_tol"], -1), "greater than or equal to 0"),
    ],
)
def test_invalid_measure_configs_rejected(cfg, message):
    with pytest.raises(ValidationError, match=message):
        ReconConfig.model_validate(cfg)


def test_external_source_cannot_feed_a_measure_check():
    cfg = measure_config(
        source={
            "system": "sqlserver",
            "catalog": "c",
            "schema": "dbo",
            "table": "t",
            "connection": "sqlserver_recon",
        }
    )
    with pytest.raises(ValidationError, match="Databricks tables or Power BI models"):
        ReconConfig.model_validate(cfg)


def test_table_dimension_may_be_an_expression():
    from recon_engine.models import ReconConfig

    cfg = _mc_edit(["dimensions", 0, "source"], {"column": "trunc(order_date, 'MM')"})
    ReconConfig.model_validate(cfg)
