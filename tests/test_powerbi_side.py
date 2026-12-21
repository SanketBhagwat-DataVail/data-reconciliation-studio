"""Power BI model sides in the wizard (PB4): transport, pickers, metadata and checks."""

import json

import pytest

from backend import powerbi_side as pbs
from backend.sql_error import SqlError
from recon_engine.connectors.powerbi import PowerBIError
from recon_engine.models import ReconConfig

WS = "e7e5a1da-8c2a-4301-96f4-94342b269294"
DS = "a53b02cc-42f3-4259-bad0-af20b8bc30ea"


class FakeWh:
    def __init__(self, answer=None, error=None):
        self.calls = []
        self.answer = answer
        self.error = error

    def query(self, sql, params=None):
        self.calls.append((sql, params))
        if self.error:
            raise self.error
        return (
            self.answer if self.answer is not None else [{"r": {"status_code": 200, "text": "{}"}}]
        )


def test_transport_passes_path_query_and_body_as_parameters():
    wh = FakeWh([{"r": {"status_code": 200, "text": '{"value": []}'}}])
    r = pbs.WarehouseTransport(wh, "recon_pbi").send("POST", "/groups?$top=1", {"a": 1})
    assert (r.status, r.text) == (200, '{"value": []}')
    sql, params = wh.calls[0]
    assert "conn => 'recon_pbi'" in sql and ":path" in sql and ":params" in sql
    assert params["path"] == "/groups" and json.loads(params["params"]) == {"$top": "1"}
    assert json.loads(params["body"]) == {"a": 1}


def test_transport_reads_the_status_of_a_failed_call():
    err = SqlError(
        "[REMOTE_FUNCTION_HTTP_FAILED_ERROR] The remote HTTP request failed with code 404,"
        ' and error message \'{"error":{"code":"ItemNotFound"}}\''
    )
    r = pbs.WarehouseTransport(FakeWh(error=err), "recon_pbi").send("GET", "/groups/x", None)
    assert r.status == 404 and "ItemNotFound" in r.text


def test_transport_raises_other_errors_and_rejects_bad_names():
    with pytest.raises(SqlError):
        pbs.WarehouseTransport(FakeWh(error=SqlError("PERMISSION_DENIED")), "c").send(
            "GET", "/groups", None
        )
    with pytest.raises(ValueError):
        pbs.WarehouseTransport(FakeWh(), "x'); DROP")


def test_plain_errors():
    no_use = SqlError("PERMISSION_DENIED: User does not have USE CONNECTION on Connection 'c'")
    assert "can't use this connection" in pbs.plain_error(no_use)
    assert "limiting" in pbs.plain_error(PowerBIError("GET /groups failed with HTTP 429: x"))
    assert "Build permission" in pbs.plain_error(PowerBIError("failed with HTTP 403: x"))


def test_time_intelligence_from_expression_then_name():
    assert pbs.time_intelligence("Sales YTD", None) == "year to date"
    assert pbs.time_intelligence("Sales PY", None) == "prior period"
    assert pbs.time_intelligence("Sales MTD", None) == "month to date"
    assert pbs.time_intelligence("Sales", "TOTALYTD([Sales], 'Date'[Date])") == "year to date"
    assert pbs.time_intelligence("Sales", "CALCULATE([Sales], SAMEPERIODLASTYEAR(d))") == (
        "prior period"
    )
    assert pbs.time_intelligence("Sales Amount", "SUM(Orders[Amount])") is None
    assert pbs.time_intelligence("Typology", None) is None  # 'PY' only as a word


def test_powerbi_connections_are_managed_active_http_connections():
    infos = [
        {"name": "recon_pbi", "connection_type": "HTTP", "comment": "PBI"},
        {"name": "old_pbi", "connection_type": "HTTP"},
        {"name": "other_http", "connection_type": "HTTP"},
        {"name": "sqlsrv", "connection_type": "SQLSERVER"},
    ]
    meta = {
        "recon_pbi": {"type": "powerbi"},
        "old_pbi": {"type": "powerbi", "archived_at": "2026-12-01"},
        "sqlsrv": {"type": "sqlserver"},
    }
    assert pbs.powerbi_connections(infos, meta) == [{"connection": "recon_pbi", "comment": "PBI"}]


def answer(rows):
    return {"results": [{"tables": [{"rows": rows}]}]}


class FakeClient:
    """Answers the INFO views of the demo model, the preview and the row count."""

    def __init__(self, count=165, fail=None):
        self.count = count
        self.fail = fail
        self.queries = []

    def execute_query(self, ws, ds, dax):
        self.queries.append(dax)
        if self.fail and self.fail in dax:
            raise PowerBIError("executeQueries failed with HTTP 400: bad query")
        if "INFO.VIEW.TABLES" in dax:
            return answer(
                [
                    {"[Name]": "Orders", "[IsHidden]": False, "[IsPrivate]": False},
                    {"[Name]": "LocalDateTable_1", "[IsPrivate]": True},
                ]
            )
        if "INFO.VIEW.COLUMNS" in dax:
            return answer(
                [
                    {"[Table]": "Orders", "[Name]": "RowNumber-1", "[Type]": "RowNumber"},
                    {
                        "[Table]": "Orders",
                        "[Name]": "Month",
                        "[DataType]": "Date",
                        "[Type]": "Data",
                    },
                    {"[Table]": "Orders", "[Name]": "Region", "[DataType]": "Text"},
                ]
            )
        if "INFO.VIEW.MEASURES" in dax:
            return answer(
                [
                    {"[Name]": "Sales Amount", "[Table]": "Orders", "[Expression]": None},
                    {"[Name]": "Order Count", "[Table]": "Orders"},
                    {"[Name]": "Sales YTD", "[Table]": "Orders"},
                ]
            )
        if "__rows" in dax:
            return answer([{"[__rows]": self.count}])
        return answer([{"[month]": "2024-01-01", "[sales]": 1.0}])


def test_model_meta_leaves_out_row_numbers_and_private_tables():
    meta = pbs.model_meta(FakeClient(), WS, DS).as_dict()
    assert [t["name"] for t in meta["tables"]] == ["Orders"]
    assert [c["name"] for c in meta["tables"][0]["columns"]] == ["Month", "Region"]
    ytd = next(m for m in meta["measures"] if m["name"] == "Sales YTD")
    assert ytd["time_intelligence"] == "year to date"


def config(target_measure="Sales Amount", column="Month"):
    return ReconConfig.model_validate(
        {
            "name": "x",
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
                        "source": {"column": "trunc(order_date, 'MM')"},
                        "target": {"table": "Orders", "column": column},
                    }
                ],
                "measures": [{"alias": "sales", "source": "sum(amount)", "target": target_measure}],
            },
        }
    )


META = {"recon_pbi": {"type": "powerbi"}}


@pytest.fixture
def fake(monkeypatch):
    holder = {"client": FakeClient()}
    monkeypatch.setattr(pbs, "client", lambda wh, conn: holder["client"])
    return holder


def test_model_issues_pass_with_the_grid_size(fake):
    issues, meta = pbs.model_issues(FakeWh(), config(), "target", META)
    assert [(i.severity, i.message) for i in issues] == [
        ("info", "The model returns 165 rows at this grain.")
    ]
    assert any(q.startswith("EVALUATE\nTOPN(1, SUMMARIZECOLUMNS(") for q in fake["client"].queries)


def test_model_issues_name_what_the_model_lacks(fake):
    issues, _ = pbs.model_issues(FakeWh(), config("Revenue", "Monthh"), "target", META)
    assert {i.message for i in issues} == {
        "The model has no column Orders[Monthh].",
        "The model has no measure [Revenue].",
    }


def test_model_issues_size_limits(fake):
    fake["client"] = FakeClient(count=500_000)
    (issue,), _ = pbs.model_issues(FakeWh(), config(), "target", META)
    assert issue.severity == "warning" and "pages" in issue.message
    fake["client"] = FakeClient(count=3_000_000)
    (issue,), _ = pbs.model_issues(FakeWh(), config(), "target", META)
    assert issue.severity == "error" and "coarser" in issue.message


def test_model_issues_refuse_unknown_or_archived_connections(fake):
    (issue,), _ = pbs.model_issues(FakeWh(), config(), "target", {})
    assert "isn't a Power BI connection" in issue.message
    archived = {"recon_pbi": {"type": "powerbi", "archived_at": "2026-12-01"}}
    (issue,), _ = pbs.model_issues(FakeWh(), config(), "target", archived)
    assert "archived" in issue.message


def test_model_issues_report_a_failed_preview(fake):
    fake["client"] = FakeClient(fail="TOPN")
    (issue,), _ = pbs.model_issues(FakeWh(), config(), "target", META)
    assert issue.severity == "error" and "can't answer this grid" in issue.message


def test_table_issues_run_the_grid_query_as_the_user():
    wh = FakeWh([])
    assert pbs.table_issues(wh, config(), "source") == []
    sql = wh.calls[0][0]
    assert sql.startswith("SELECT trunc(order_date, 'MM') AS `month`")
    assert sql.endswith("GROUP BY ALL LIMIT 1")
    bad = FakeWh(error=SqlError("[UNRESOLVED_COLUMN] amount"))
    (issue,) = pbs.table_issues(bad, config(), "source")
    assert "UNRESOLVED_COLUMN" in issue.message


def test_time_issues_warn_on_ytd_against_a_plain_aggregate():
    meta = pbs.model_meta(FakeClient(), WS, DS)
    (issue,) = pbs.time_issues(config("Sales YTD"), {"target": meta})
    assert issue.severity == "warning" and "year to date" in issue.message
    assert pbs.time_issues(config("Sales Amount"), {"target": meta}) == []
