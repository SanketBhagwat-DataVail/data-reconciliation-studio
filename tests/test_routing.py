import pytest

from recon_engine.models import Engine, ReconConfig
from recon_engine.routing import RoutingError, route
from tests.test_models import base


def cfg(**overrides) -> ReconConfig:
    return ReconConfig.model_validate(base(**overrides))


def test_join_keys_route_to_datacompy():
    assert route(cfg()).engine == Engine.DATACOMPY


def test_keyless_stays_lakebridge():
    d = route(cfg(join_keys=[], checks={"column_compare": False, "row_hash": True}))
    assert d.engine == Engine.LAKEBRIDGE and not d.warnings


def test_explicit_lakebridge_is_kept():
    assert route(cfg(engine="lakebridge")).engine == Engine.LAKEBRIDGE


def test_full_detail_routes_to_datacompy():
    assert route(cfg(full_detail=True)).engine == Engine.DATACOMPY


@pytest.mark.parametrize("opt", ["ignore_case", "ignore_spaces"])
def test_insensitive_compare_routes_to_datacompy(opt):
    assert route(cfg(options={opt: True})).engine == Engine.DATACOMPY


def test_insensitive_without_keys_stays_lakebridge_with_warning():
    d = route(
        cfg(
            join_keys=[],
            checks={"column_compare": False, "row_hash": True},
            options={"ignore_case": True},
        )
    )
    assert d.engine == Engine.LAKEBRIDGE and d.warnings


def test_explicit_lakebridge_with_ignore_case_warns():
    d = route(cfg(engine="lakebridge", options={"ignore_case": True}))
    assert d.engine == Engine.LAKEBRIDGE and d.warnings


def test_explicit_datacompy_without_keys_errors():
    with pytest.raises(RoutingError):
        route(
            cfg(
                engine="datacompy", join_keys=[], checks={"column_compare": False, "row_hash": True}
            )
        )


# ---------- SQL Server sources (S6, PLAN §8 #15) ----------

SQL_SOURCE = {
    "system": "sqlserver",
    "connection": "sales_sql",
    "catalog": "sales_sql",
    "schema": "dbo",
    "table": "orders",
}


def test_sqlserver_source_always_datacompy():
    from recon_engine.models import ReconConfig
    from tests.test_models import base

    for extra in ({}, {"options": {"ignore_case": True}}, {"full_detail": True}):
        d = route(ReconConfig.model_validate(base(source=SQL_SOURCE, **extra)))
        assert d.engine.value == "datacompy"


def test_sqlserver_source_refuses_lakebridge_and_keyless():
    from recon_engine.models import ReconConfig
    from tests.test_models import base

    with pytest.raises(RoutingError, match="not lakebridge"):
        route(ReconConfig.model_validate(base(source=SQL_SOURCE, engine="lakebridge")))
    keyless = base(
        source=SQL_SOURCE,
        join_keys=[],
        checks={"column_compare": False, "row_hash": True},
    )
    with pytest.raises(RoutingError, match="need join keys"):
        route(ReconConfig.model_validate(keyless))
