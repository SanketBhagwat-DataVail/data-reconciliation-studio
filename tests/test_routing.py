import pytest

from recon_engine.models import Engine, ReconConfig
from recon_engine.routing import RoutingError, route
from tests.test_models import base


def cfg(**overrides) -> ReconConfig:
    return ReconConfig.model_validate(base(**overrides))


def test_default_is_lakebridge():
    assert route(cfg()).engine == Engine.LAKEBRIDGE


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
