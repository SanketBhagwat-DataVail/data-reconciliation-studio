"""Contract test (PB6): the code reads real, recorded Power BI answers.

The fixtures in tests/fixtures/powerbi were recorded from `recon_orders_demo` through the
`recon_pbi` connection (tests/integration/record_powerbi_responses.py). If Power BI
changes a response shape, re-record them: these tests then fail where the code needs a
change, instead of a run failing in production.
"""

import json
from pathlib import Path

import pytest

from backend import powerbi_side as pbs
from recon_engine.connectors.powerbi import (
    Dimension,
    Measure,
    PowerBIClient,
    PowerBIError,
    Response,
    last_refresh,
    parse_grid_response,
    response_from,
)

FIXTURES = Path(__file__).parent / "fixtures" / "powerbi"
WS = "e7e5a1da-8c2a-4301-96f4-94342b269294"
DS = "a53b02cc-42f3-4259-bad0-af20b8bc30ea"
DIMS = [Dimension("Orders", "Month", "month"), Dimension("Orders", "Region", "region")]
MEASURES = [Measure("Sales Amount", "sales"), Measure("Order Count", "orders")]


def recorded(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


class Replay:
    """A transport that answers with the recorded responses."""

    def __init__(self):
        self.sent = []

    def send(self, method, path, body):
        self.sent.append((method, path, body))
        if path == "/groups":
            name = "groups"
        elif path.endswith("/datasets"):
            name = "datasets"
        elif "/refreshes" in path:
            name = "refreshes"
        else:
            dax = body["queries"][0]["query"]
            name = next(
                (
                    n
                    for key, n in [
                        ("INFO.VIEW.TABLES", "info_tables"),
                        ("INFO.VIEW.COLUMNS", "info_columns"),
                        ("INFO.VIEW.MEASURES", "info_measures"),
                        ("__rows", "count"),
                        ("No Such Measure", "error_unknown_measure"),
                    ]
                    if key in dax
                ),
                "grid",
            )
        r = recorded(name)
        return Response(r["status"], json.dumps(r["body"]))


@pytest.fixture
def client():
    return PowerBIClient(Replay(), max_retries=0)


def test_every_recorded_answer_is_there():
    names = {p.stem for p in FIXTURES.glob("*.json")}
    assert names >= {
        "groups",
        "datasets",
        "refreshes",
        "grid",
        "count",
        "info_tables",
        "info_columns",
        "info_measures",
        "error_unknown_measure",
    }


def test_grid_answer_parses_to_the_grain():
    rows = parse_grid_response(recorded("grid")["body"], DIMS, MEASURES)
    assert len(rows) == 165
    assert set(rows[0]) == {"month", "region", "sales", "orders"}
    first = next(
        r for r in rows if r["region"] == "CENTRAL" and str(r["month"]).startswith("2024-01")
    )
    assert first["orders"] == 59862 and first["sales"] == pytest.approx(299383941.14)


def test_grid_columns_are_named_table_column_and_alias():
    row = recorded("grid")["body"]["results"][0]["tables"][0]["rows"][0]
    assert set(row) == {"Orders[Month]", "Orders[Region]", "[sales]", "[orders]"}
    assert row["Orders[Month]"].endswith("T00:00:00")  # dates arrive as midnight timestamps


def test_read_grid_counts_then_reads_in_one_page(client):
    grid = client.read_grid(WS, DS, DIMS, MEASURES)
    assert grid.counted_rows == 165 and len(grid.rows) == 165 and grid.pages == 1


def test_refresh_history_gives_the_last_completed_refresh(client):
    refresh = last_refresh(client.refresh_history(WS, DS))
    assert refresh["end_time"] == "2026-12-14T16:51:25.843Z"
    assert refresh["later_refresh_failed"] is False


def test_pickers_read_workspaces_and_models(client):
    assert pbs.workspaces(client) == [{"id": WS, "name": "recon-pb0"}]
    assert pbs.models(client, WS) == [{"id": DS, "name": "recon_orders_demo"}]


def test_model_metadata_from_the_info_views(client):
    meta = pbs.model_meta(client, WS, DS)
    assert [t["name"] for t in meta.tables] == ["Date", "Orders"]
    orders = next(t for t in meta.tables if t["name"] == "Orders")
    assert {"Month", "Region", "Status"} <= {c["name"] for c in orders["columns"]}
    assert not any(c["name"].startswith("RowNumber") for c in orders["columns"])
    ytd = meta.measure("Sales YTD")
    assert ytd is not None and ytd["time_intelligence"] == "year to date"


def test_a_dax_error_reads_as_the_service_message(client):
    with pytest.raises(PowerBIError) as e:
        client.execute_query(WS, DS, 'EVALUATE ROW("x", [No Such Measure])')
    msg = str(e.value)
    assert "DatasetExecuteQueriesError" in msg
    assert "The value for 'No Such Measure' cannot be determined" in msg
    assert "<oii>" not in msg


def test_a_failed_call_returned_as_a_row_is_read_like_a_raised_one():
    # On a SQL warehouse, http_request returns the failure as the row's text.
    body = json.dumps(recorded("error_unknown_measure")["body"]).replace("'", "\\'")
    text = (
        "[REMOTE_FUNCTION_HTTP_FAILED_ERROR] The remote HTTP request failed with code 400,"
        f" and error message 'HTTP request failed with status: {body}' SQLSTATE: 57012"
    )
    r = response_from(400, text)
    assert r.status == 400
    assert json.loads(r.text)["error"]["code"] == "DatasetExecuteQueriesError"
    assert response_from(200, '{"value": []}').text == '{"value": []}'
