"""C4: who can compare with a connection, and what the wizard offers."""

import pytest

from backend import connection_access as a

SQL_CAT = {
    "name": "sales_sql",
    "catalog_type": "FOREIGN_CATALOG",
    "securable_kind": "CATALOG_FOREIGN_SQLSERVER",
    "connection_name": "sales_sql",
}
OTHER_FOREIGN = {
    "name": "snow",
    "catalog_type": "FOREIGN_CATALOG",
    "securable_kind": "CATALOG_FOREIGN_SNOWFLAKE",
    "connection_name": "snow",
}
MAIN = {"name": "main", "catalog_type": "MANAGED_CATALOG", "securable_kind": "CATALOG_STANDARD"}


def test_access_rows_complete_partial_and_unrelated():
    conn = [
        {"principal": "analysts", "privileges": ["USE_CONNECTION"]},
        {"principal": "half", "privileges": ["USE_CONNECTION"]},
        {"principal": "auditors", "privileges": ["CREATE_FOREIGN_CATALOG"]},
    ]
    cat = [
        {"principal": "analysts", "privileges": ["USE_CATALOG", "USE_SCHEMA", "SELECT"]},
        {"principal": "half", "privileges": ["USE_CATALOG"]},
        {"principal": "admins", "privileges": ["ALL_PRIVILEGES"]},
    ]
    rows = {r["principal"]: r for r in a.access_rows(conn, cat)}
    assert set(rows) == {"analysts", "half", "admins"}  # auditors hold nothing relevant
    assert rows["analysts"]["complete"]
    assert rows["half"]["missing"] == ["USE SCHEMA", "SELECT"]
    assert rows["admins"]["missing"] == ["USE CONNECTION"]  # ALL_PRIVILEGES on catalog only


def test_access_rows_without_catalog_only_need_use_connection():
    rows = a.access_rows([{"principal": "g", "privileges": ["USE_CONNECTION"]}], None)
    assert rows[0]["complete"] and "catalog" not in rows[0]["privileges"]


def test_change_statements_grant_and_revoke_the_same_set():
    assert a.change_statements("sales_sql", "data team", True, True) == [
        "GRANT USE CONNECTION ON CONNECTION `sales_sql` TO `data team`",
        "GRANT USE CATALOG, USE SCHEMA, SELECT ON CATALOG `sales_sql` TO `data team`",
    ]
    assert a.change_statements("pbi", "g", False, False) == [
        "REVOKE USE CONNECTION ON CONNECTION `pbi` FROM `g`"
    ]


def test_change_statements_quote_backticks():
    sql = a.change_statements("c", "a`; DROP", True, False)[0]
    assert sql.endswith("TO `a``; DROP`")


def test_grants_from_show_keeps_the_object_itself():
    rows = [
        {"principal": "g", "action_type": "USE CATALOG", "object_type": "CATALOG"},
        {"principal": "g", "action_type": "SELECT", "object_type": "CATALOG"},
        {"principal": "g", "action_type": "SELECT", "object_type": "SCHEMA"},
        {"Principal": "o", "ActionType": "ALL PRIVILEGES", "ObjectType": "CATALOG"},
    ]
    assert a.grants_from_show(rows, "CATALOG") == [
        {"principal": "g", "privileges": ["USE_CATALOG", "SELECT"]},
        {"principal": "o", "privileges": ["ALL_PRIVILEGES"]},
    ]


@pytest.mark.parametrize("bad", ["", "   ", "a\nb", "x" * 256])
def test_check_principal_refuses(bad):
    with pytest.raises(ValueError):
        a.check_principal(bad)


def test_check_principal_trims():
    assert a.check_principal("  analysts ") == "analysts"


def test_wizard_sources_only_usable_sqlserver_catalogs():
    meta = {"old_sql": {"archived_at": "2026-12-01"}}
    archived = {**SQL_CAT, "name": "old_sql", "connection_name": "old_sql"}
    out = a.wizard_sources([MAIN, SQL_CAT, OTHER_FOREIGN, archived], meta)
    assert out == [
        {
            "connection": "sales_sql",
            "catalog": "sales_sql",
            "type": "sqlserver",
            "label": "SQL Server",
        }
    ]


def test_databricks_catalogs_leave_out_foreign_ones():
    assert a.databricks_catalogs([MAIN, SQL_CAT, OTHER_FOREIGN, {"name": "bad-name"}]) == ["main"]


def test_source_catalog_rules():
    cats = {"main": MAIN, "sales_sql": SQL_CAT}
    assert a.source_catalog_issue("databricks", "main", None, cats) is None
    assert a.source_catalog_issue("databricks", "unknown", None, cats) is None  # describe says
    assert "through that connection" in a.source_catalog_issue(
        "databricks", "sales_sql", None, cats
    )
    assert a.source_catalog_issue("sqlserver", "SALES_SQL", "sales_sql", cats) is None
    assert "isn't the catalog" in a.source_catalog_issue("sqlserver", "sales_sql", "other", cats)
    assert "can't use" in a.source_catalog_issue("sqlserver", "nope", "nope", cats)
    assert "isn't a sqlserver" in a.source_catalog_issue("sqlserver", "main", None, cats)
