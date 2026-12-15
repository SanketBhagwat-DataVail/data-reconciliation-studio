"""PB2: the Power BI client and connector against a fake transport.

Responses use the shapes recorded in PB0: dimensions as `Table[Column]`, measures as
`[alias]`, dates as ISO strings, and limits reported on HTTP 200 as a table error."""

import datetime as dt
import json

import pytest

from recon_engine.connectors.base import grain_for
from recon_engine.connectors.powerbi import (
    ROWS_ALIAS,
    Dimension,
    LimitExceeded,
    Measure,
    PowerBIClient,
    PowerBIError,
    PowerBIModelConnector,
    Response,
    UCConnectionTransport,
    build_count_query,
    build_slice_counts_query,
    grid_columns,
    last_refresh,
    normalize_rows,
    pack_slices,
    page_rows_limit,
)
from recon_engine.models import ReconConfig

MONTH = Dimension("Orders", "Month", "month")
REGION = Dimension("Orders", "Region", "region")
SALES = Measure("Sales Amount", "sales")
WS, DS = "e7e5a1da-8c2a-4301-96f4-94342b269294", "a53b02cc-42f3-4259-bad0-af20b8bc30ea"

MONTHS = [f"2024-{m:02d}-01T00:00:00" for m in range(1, 7)]
REGIONS = ["East", "North", "West"]
GRID = [
    {"Orders[Month]": m, "Orders[Region]": r, "[sales]": 100.5 * i + j}
    for i, m in enumerate(MONTHS)
    for j, r in enumerate(REGIONS)
]


def table(rows, error=None):
    t = {"rows": rows}
    if error:
        t["error"] = error
    return json.dumps({"results": [{"tables": [t]}]})


class FakeModel:
    """Answers the connector's DAX like the service would, from GRID."""

    def __init__(self, byte_limit_rows=None, drop_rows=0, refreshes=None):
        self.byte_limit_rows = byte_limit_rows
        self.drop_rows = drop_rows
        self.refreshes = list(refreshes or [])
        self.calls = []

    def send(self, method, path, body):
        self.calls.append((method, path, body))
        if path.endswith("/refreshes?$top=5"):
            hist = self.refreshes.pop(0) if self.refreshes else []
            return Response(200, json.dumps({"value": hist}))
        dax = body["queries"][0]["query"]
        rows = GRID
        if "TREATAS" in dax:
            wanted = {f"DATE({m[:4]},{int(m[5:7])},{int(m[8:10])})+TIME(0,0,0)" for m in MONTHS}
            wanted = {w for w in wanted if w in dax}
            rows = [
                r
                for r in GRID
                if f"DATE({r['Orders[Month]'][:4]},{int(r['Orders[Month]'][5:7])},"
                f"{int(r['Orders[Month]'][8:10])})+TIME(0,0,0)" in wanted
            ]
        if dax.startswith("EVALUATE\nROW("):
            return Response(200, table([{f"[{ROWS_ALIAS}]": len(GRID)}]))
        if "GROUPBY(" in dax:
            out = [
                {"Orders[Month]": m, f"[{ROWS_ALIAS}]": sum(r["Orders[Month]"] == m for r in GRID)}
                for m in MONTHS
            ]
            return Response(200, table(out))
        if self.byte_limit_rows and len(rows) > self.byte_limit_rows:
            err = {"code": "DaxByteCountNotSupported", "message": "More than 15728640 bytes"}
            return Response(200, table(rows[: self.byte_limit_rows], err))
        return Response(200, table(rows[self.drop_rows :]))


def client(transport, **kw):
    return PowerBIClient(transport, sleep=lambda s: None, **kw)


def test_count_and_slice_queries_wrap_the_grid_query():
    count = build_count_query([MONTH, REGION], [SALES])
    assert count.startswith('EVALUATE\nROW("__rows", COUNTROWS(SUMMARIZECOLUMNS(')
    slices = build_slice_counts_query([MONTH, REGION], [SALES])
    assert slices.startswith("EVALUATE\nGROUPBY(SUMMARIZECOLUMNS(")
    assert slices.endswith("'Orders'[Month], \"__rows\", COUNTX(CURRENTGROUP(), 1))")


def test_page_limit_counts_values():
    assert page_rows_limit(3) == 100_000
    assert page_rows_limit(11) == 90_909  # measured in PB0


def test_pack_slices_keeps_order_and_cap():
    pages = pack_slices([("a", 4), ("b", 3), ("c", 2), ("d", 5)], cap=7)
    assert pages == [["a", "b"], ["c", "d"]]
    with pytest.raises(PowerBIError, match="coarser grain"):
        pack_slices([("a", 8)], cap=7)


def test_small_grid_is_one_query():
    fake = FakeModel()
    read = client(fake).read_grid(WS, DS, [MONTH, REGION], [SALES])
    assert read.pages == 1 and read.counted_rows == len(GRID) == len(read.rows)
    assert len(read.queries) == 2  # count, grid


def test_large_grid_is_paged_by_first_dimension_and_adds_up():
    fake = FakeModel()
    read = client(fake).read_grid(WS, DS, [MONTH, REGION], [SALES], page_rows=7)
    assert read.pages == 3  # 3 rows per month, 2 months per page
    assert sorted(map(str, read.rows)) == sorted(
        map(str, client(FakeModel()).read_grid(WS, DS, [MONTH, REGION], [SALES]).rows)
    )
    assert all("TREATAS" in q for q in read.queries[2:])


def test_page_over_the_byte_limit_is_split():
    fake = FakeModel(byte_limit_rows=4)
    read = client(fake).read_grid(WS, DS, [MONTH, REGION], [SALES], page_rows=9)
    assert len(read.rows) == len(GRID)
    assert read.pages == 6  # every page fell back to one month


def test_unpaged_grid_over_the_limit_fails():
    with pytest.raises(LimitExceeded, match="DaxByteCountNotSupported"):
        client(FakeModel(byte_limit_rows=4)).read_grid(WS, DS, [], [SALES])


def test_rows_must_add_up_to_the_count():
    with pytest.raises(PowerBIError, match="read 16 rows but the grid has 18"):
        client(FakeModel(drop_rows=2)).read_grid(WS, DS, [MONTH, REGION], [SALES])


class Flaky:
    def __init__(self, answers):
        self.answers = list(answers)

    def send(self, method, path, body):
        return self.answers.pop(0)


def test_throttled_request_waits_and_retries():
    waits = []
    c = PowerBIClient(
        Flaky([Response(429, ""), Response(429, "", 5.0), Response(200, '{"value": []}')]),
        sleep=waits.append,
    )
    assert c.list_workspaces() == []
    assert waits == [60.0, 5.0]  # UC http_request gives no Retry-After: wait 60


def test_retries_run_out_and_errors_carry_the_service_message():
    c = PowerBIClient(Flaky([Response(429, "")] * 3), sleep=lambda s: None, max_retries=2)
    with pytest.raises(PowerBIError, match="HTTP 429"):
        c.list_workspaces()
    body = json.dumps({"error": {"code": "PowerBINotAuthorizedException", "message": "no"}})
    with pytest.raises(PowerBIError, match="PowerBINotAuthorizedException"):
        PowerBIClient(Flaky([Response(401, body)])).list_workspaces()


def test_pacing_stays_under_the_per_minute_budget():
    now = [0.0]
    waits = []

    def sleep(s):
        waits.append(s)
        now[0] += s

    c = PowerBIClient(
        Flaky([Response(200, '{"value": []}')] * 5),
        per_minute=3,
        sleep=sleep,
        clock=lambda: now[0],
    )
    for _ in range(5):
        c.list_workspaces()
        now[0] += 1
    # Sends at 0, 1, 2; the 4th waits until 60; the 5th (at 61) is back in budget.
    assert waits == [57.0]


def test_last_refresh_is_the_latest_completed_one():
    hist = [
        {"status": "Failed", "startTime": "2026-12-15T10:00:00Z"},
        {"status": "Completed", "endTime": "2026-12-14T09:00:02Z", "refreshType": "ViaApi"},
        {"status": "Completed", "endTime": "2026-12-13T09:00:02Z"},
    ]
    assert last_refresh(hist) == {
        "end_time": "2026-12-14T09:00:02Z",
        "refresh_type": "ViaApi",
        "later_refresh_failed": True,
    }
    assert last_refresh([]) is None


def test_rows_are_typed_for_spark():
    rows = [
        {"month": "2024-01-01T00:00:00", "region": "East", "n": 3, "sales": 10},
        {"month": None, "region": None, "n": 4, "sales": None},
    ]
    dims = [Dimension("O", "Month", "month"), Dimension("O", "Region", "region")]
    dims.append(Dimension("O", "N", "n"))
    cols = grid_columns(rows, dims, [SALES])
    assert cols == [
        ("month", "timestamp_ntz"),
        ("region", "string"),
        ("n", "bigint"),
        ("sales", "double"),
    ]
    assert normalize_rows(rows, cols) == [
        (dt.datetime(2024, 1, 1), "East", 3, 10.0),
        (None, None, 4, None),
    ]


def measure_config():
    return ReconConfig.model_validate(
        {
            "name": "sales",
            "source": {"catalog": "sandbox", "schema": "recon_test", "table": "orders_target"},
            "target": {
                "kind": "powerbi_model",
                "connection": "recon_pbi",
                "workspace_id": WS,
                "dataset_id": DS,
            },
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
                "measures": [{"alias": "sales", "source": "sum(amount)", "target": "Sales Amount"}],
            },
        }
    )


class FakeSpark:
    def createDataFrame(self, rows, schema):
        return {"rows": rows, "schema": schema}


def test_connector_reads_the_model_side_with_evidence():
    cfg = measure_config()
    grain = grain_for(cfg, "target")
    done = {"status": "Completed", "endTime": "2026-12-14T09:00:02Z"}
    fake = FakeModel(refreshes=[[done], [done]])
    conn = PowerBIModelConnector(lambda spark, name: client(fake), page_rows=7)
    read = conn.read(FakeSpark(), cfg.target, grain)
    assert read.df["schema"] == "`month` timestamp_ntz, `region` string, `sales` double"
    assert len(read.df["rows"]) == len(GRID)
    ev = read.evidence
    assert ev["connection"] == "recon_pbi" and ev["dataset_id"] == DS
    assert ev["model_refresh"]["end_time"] == "2026-12-14T09:00:02Z"
    assert ev["pages"] == 3 and ev["rows"] == len(GRID) and len(ev["queries"]) == 5
    assert grain_for(cfg, "source").measures[0].expression == "sum(amount)"


def test_connector_fails_when_the_model_refreshes_during_the_read():
    cfg = measure_config()
    before = {"status": "Completed", "endTime": "2026-12-14T09:00:02Z"}
    after = {"status": "Completed", "endTime": "2026-12-15T09:00:02Z"}
    fake = FakeModel(refreshes=[[before], [after, before]])
    conn = PowerBIModelConnector(lambda spark, name: client(fake))
    with pytest.raises(PowerBIError, match="refreshed during the read"):
        conn.read(FakeSpark(), cfg.target, grain_for(cfg, "target"))


class RecordingSpark:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def sql(self, text, args=None):
        self.calls.append((text, args))
        if self.error:
            raise RuntimeError(self.error)

        class Result:
            def collect(self):
                return [{"r": {"status_code": 200, "text": '{"value": []}'}}]

        return Result()


def test_uc_transport_sends_query_strings_as_params_and_bodies_as_parameters():
    spark = RecordingSpark()
    t = UCConnectionTransport(spark, "recon_pbi")
    assert t.send("GET", "/groups/x/datasets/y/refreshes?$top=5", None).status == 200
    sql, args = spark.calls[0]
    assert "conn => 'recon_pbi'" in sql and "params => from_json(:params" in sql
    assert args == {
        "method": "GET",
        "path": "/groups/x/datasets/y/refreshes",
        "params": '{"$top": "5"}',
    }
    t.send("POST", "/q", {"queries": [{"query": "EVALUATE 'a''b'"}]})
    sql, args = spark.calls[1]
    assert "json => :body" in sql and "'a''b'" not in sql  # DAX travels as a parameter
    with pytest.raises(ValueError):
        UCConnectionTransport(spark, "x'; drop")


def test_uc_transport_reads_the_status_from_a_failed_request():
    msg = (
        "[REMOTE_FUNCTION_HTTP_FAILED_ERROR] The remote HTTP request failed with code 429,"
        ' and error message \'HTTP request failed with status: {"error":{"code":'
        '"TooManyRequests"}}\' SQLSTATE: 57012'
    )
    resp = UCConnectionTransport(RecordingSpark(msg), "recon_pbi").send("GET", "/groups", None)
    assert resp.status == 429 and json.loads(resp.text)["error"]["code"] == "TooManyRequests"
    with pytest.raises(PowerBIError, match="http_request failed"):
        UCConnectionTransport(RecordingSpark("USE CONNECTION denied"), "c").send("GET", "/", None)
