import datetime as dt

import pytest

from recon_engine.connectors.powerbi import (
    Dimension,
    Measure,
    PowerBIError,
    bracket,
    build_distinct_values_query,
    build_grid_query,
    check_grid_limits,
    column_ref,
    dax_literal,
    parse_grid_response,
    plan_slices,
)

MONTH = Dimension("Date", "Month", "month")
REGION = Dimension("Orders", "Region", "region")
SALES = Measure("Sales Amount", "sales")
COUNT = Measure("Order Count", "orders")


def test_grid_query_has_no_filters_and_aliases_measures():
    dax = build_grid_query([MONTH, REGION], [SALES, COUNT])
    assert dax == (
        "EVALUATE\nSUMMARIZECOLUMNS(\n"
        "    'Date'[Month],\n"
        "    'Orders'[Region],\n"
        '    "sales", [Sales Amount],\n'
        '    "orders", [Order Count]\n'
        ")"
    )
    assert "FILTER" not in dax and "CALCULATETABLE" not in dax


def test_names_are_escaped():
    assert column_ref("O'Brien Sales", "Amt]x") == "'O''Brien Sales'[Amt]]x]"
    assert bracket("a]b") == "[a]]b]"
    dax = build_grid_query([], [Measure('Say "hi"]', 'al"ias')])
    assert '"al""ias", [Say "hi"]]]' in dax


@pytest.mark.parametrize("bad", ["", "  ", "a\nb", "x\x00"])
def test_bad_names_rejected(bad):
    with pytest.raises(ValueError):
        column_ref("T", bad)


def test_duplicate_aliases_and_missing_measures_rejected():
    with pytest.raises(ValueError):
        build_grid_query([MONTH], [Measure("Sales Amount", "month")])
    with pytest.raises(ValueError):
        build_grid_query([MONTH], [])


def test_slice_uses_treatas_with_literals():
    dax = build_grid_query([MONTH, REGION], [SALES], slice_on=REGION, slice_values=["East", 'W"st'])
    assert 'TREATAS({"East", "W""st"}, \'Orders\'[Region])' in dax
    with pytest.raises(ValueError):
        build_grid_query([MONTH], [SALES], slice_on=MONTH, slice_values=[])


def test_dax_literals():
    assert dax_literal(None) == "BLANK()"
    assert dax_literal(True) == "TRUE()"
    assert dax_literal(42) == "42"
    assert dax_literal(dt.date(2026, 1, 5)) == "DATE(2026,1,5)"
    assert dax_literal(dt.datetime(2026, 1, 5, 7, 8, 9)) == "DATE(2026,1,5)+TIME(7,8,9)"
    with pytest.raises(TypeError):
        dax_literal(object())


def test_distinct_values_query():
    assert build_distinct_values_query(REGION) == "EVALUATE\nVALUES('Orders'[Region])"


def _payload(rows):
    return {"results": [{"tables": [{"rows": rows}]}]}


def test_parse_maps_columns_to_aliases_and_blank_to_none():
    rows = parse_grid_response(
        _payload(
            [
                {
                    "Date[Month]": "2026-01",
                    "Orders[Region]": "East",
                    "[sales]": 10.5,
                    "[orders]": 2,
                },
                {"Date[Month]": "2026-01", "Orders[Region]": "West", "[orders]": 1},
            ]
        ),
        [MONTH, REGION],
        [SALES, COUNT],
    )
    assert rows == [
        {"month": "2026-01", "region": "East", "sales": 10.5, "orders": 2},
        {"month": "2026-01", "region": "West", "sales": None, "orders": 1},
    ]


def test_parse_rejects_unknown_columns_and_errors():
    with pytest.raises(PowerBIError, match="unexpected columns"):
        parse_grid_response(_payload([{"X[y]": 1}]), [MONTH], [SALES])
    with pytest.raises(PowerBIError, match="DatasetExecuteQueriesError"):
        parse_grid_response(
            {"error": {"code": "DatasetExecuteQueriesError", "message": "bad"}}, [MONTH], [SALES]
        )
    with pytest.raises(PowerBIError, match="one table"):
        parse_grid_response({"results": [{"tables": []}]}, [MONTH], [SALES])


def test_limits_fail_instead_of_truncating():
    check_grid_limits(99_999, 3)
    with pytest.raises(PowerBIError):
        check_grid_limits(100_000, 3)
    with pytest.raises(PowerBIError):
        check_grid_limits(250_000 // 1, 4)


def test_plan_slices_stays_under_half_the_limit():
    values = list(range(100))
    slices = plan_slices(values, est_rows_per_value=2_000, n_columns=4)
    assert [v for s in slices for v in s] == values
    assert all(len(s) * 2_000 <= 50_000 for s in slices)
    with pytest.raises(PowerBIError):
        plan_slices(values, est_rows_per_value=60_000, n_columns=4)


def test_truncated_response_from_the_service_fails():
    """Recorded in PB0 (2026-12-15): over a limit, executeQueries answers HTTP 200 with the
    rows up to the limit and an error on the table. It must never be read as a full grid."""
    rows = [{"Orders[Month]": "2024-01-01T00:00:00", "[sales]": 1.0}] * 3
    for code, message in [
        (
            "DaxRowCountNotSupported",
            "More than 100000 rows have been encountered. Only 100000 rows are allowed"
            " given the number of columns returned which is 1.",
        ),
        (
            "DaxByteCountNotSupported",
            "More than 15728640 bytes have been encountered. Only 15728640 bytes are allowed.",
        ),
    ]:
        payload = {
            "results": [{"tables": [{"rows": rows, "error": {"code": code, "message": message}}]}]
        }
        with pytest.raises(PowerBIError, match=code):
            parse_grid_response(payload, [Dimension("Orders", "Month", "month")], [SALES])
