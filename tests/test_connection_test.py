"""C3: the connection test's probes and plain-words results, without a workspace."""

import json

import pytest

from backend import connection_test as t

JDBC_FAIL = (
    "[FAILED_JDBC.CONNECTION] Failed JDBC jdbc:sqlserver:*********(redacted) on the"
    " operation: Failed to connect to the database. SQLSTATE: HV000"
)


def fake(answers):
    """A query function: the first answer whose key appears in the SQL; exceptions raise."""
    seen = []

    def query(sql):
        seen.append(sql)
        for key, ans in answers.items():
            if key in sql:
                if isinstance(ans, Exception):
                    raise ans
                return ans
        raise AssertionError(f"unexpected SQL: {sql}")

    query.seen = seen
    return query


def ok_probe(*_):
    return None


SCHEMAS = [{"databaseName": s} for s in ["db_owner", "dbo", "guest", "sales", "sys"]]


def test_sqlserver_reads_one_row_from_dbo_first():
    q = fake(
        {
            "SHOW SCHEMAS": SCHEMAS,
            "SHOW TABLES IN `c`.`dbo`": [{"tableName": "orders"}],
            "LIMIT 1": [{"id": 1}],
        }
    )
    r = t.test_sqlserver("c", "h", 1433, q)
    assert r.ok and r.message == "Connected. Read dbo.orders."
    assert r.steps[0] == "Connected: 2 schema(s) besides the system ones"
    assert not any("count(" in s.lower() for s in q.seen)  # never scans a table


def test_sqlserver_skips_empty_schemas_and_says_when_nothing_is_visible():
    q = fake({"SHOW SCHEMAS": SCHEMAS, "SHOW TABLES": []})
    r = t.test_sqlserver("c", "h", 1433, q)
    assert r.ok and "sees no tables" in r.message


def test_sqlserver_read_denied_names_the_table():
    q = fake(
        {
            "SHOW SCHEMAS": SCHEMAS,
            "SHOW TABLES": [{"tableName": "orders"}],
            "LIMIT 1": Exception("The SELECT permission was denied on the object 'orders'"),
        }
    )
    r = t.test_sqlserver("c", "h", 1433, q)
    assert not r.ok and "can't read dbo.orders" in r.message


@pytest.mark.parametrize(
    "dns,tcp,expect",
    [
        ("Name or service not known", None, "can't be found"),
        (None, "timed out", "didn't answer on port 1433"),
        (None, None, "refused the connection to the database"),
    ],
)
def test_sqlserver_hidden_failure_is_split_by_layer(dns, tcp, expect):
    q = fake({"SHOW SCHEMAS": Exception(JDBC_FAIL)})
    r = t.test_sqlserver("c", "srv.example", 1433, q, dns=lambda h: dns, tcp=lambda h, p: tcp)
    assert not r.ok and expect in r.message
    assert "redacted" not in r.message


def test_sqlserver_dns_not_checked_for_other_errors():
    def boom(*_):
        raise AssertionError("no network checks for a permission error")

    q = fake({"SHOW SCHEMAS": Exception("User does not have USE CATALOG on Catalog 'c'")})
    r = t.test_sqlserver("c", "h", 1433, q, dns=boom, tcp=boom)
    assert not r.ok and "USE CATALOG" in r.message


def test_powerbi_lists_workspaces():
    body = {"@odata.count": 2, "value": [{"name": "Sales"}, {"name": "Finance"}]}
    q = fake(
        {"http_request": [{"r": json.dumps({"status_code": "200", "text": json.dumps(body)})}]}
    )
    r = t.test_powerbi("recon_pbi", q)
    assert r.ok and r.message == "Connected. Workspaces: Sales, Finance."


def test_powerbi_no_workspaces_says_what_to_do():
    q = fake({"http_request": [{"r": {"status_code": "200", "text": '{"value": []}'}}]})
    r = t.test_powerbi("recon_pbi", q)
    assert r.ok and "in no workspace" in r.message


def test_powerbi_refused_points_at_tenant_setting():
    err = Exception(
        "[REMOTE_FUNCTION_HTTP_FAILED_ERROR] The remote HTTP request failed with code 401,"
        " and error message 'PowerBINotAuthorizedException'"
    )
    r = t.test_powerbi("recon_pbi", fake({"http_request": err}))
    assert not r.ok and "tenant" in r.message


def test_powerbi_wrong_secret_in_plain_words():
    err = Exception("OAuth token exchange failed: AADSTS7000215: Invalid client secret provided")
    r = t.test_powerbi("recon_pbi", fake({"http_request": err}))
    assert not r.ok and "AADSTS" not in r.message


def test_powerbi_refuses_odd_names_without_querying():
    r = t.test_powerbi("x'); DROP", fake({}))
    assert not r.ok


def test_run_times_and_dispatches():
    r = t.run("nope", "c", {}, fake({}))
    assert not r.ok and r.to_dict()["seconds"] >= 0
