"""C2: Connections screen rules (admin check, plain errors, secrets kept out)."""

import json

from backend.connection_types import POWERBI, SQLSERVER, create_request, validate
from backend.connections import (
    audit_values,
    is_connection_admin,
    merge,
    plain_error,
    scrub,
    secrets_of,
)

TENANT = "c259298b-8226-47e0-8fb8-28b8d0fee073"
CLIENT = "6b6cfe72-0234-4437-9ebb-9add4d034683"
SECRET = "Xy7~verySecretValue.123"


def test_admins_are_workspace_admins_or_the_configured_group():
    assert is_connection_admin(["users", "admins"], "data-platform")
    assert is_connection_admin(["data-platform"], "data-platform")
    assert not is_connection_admin(["users", "recon-studio-users"], "data-platform")


def test_scrub_removes_every_secret_value():
    text = f"failed for {SECRET} and {SECRET[:6]}"
    assert scrub(text, [SECRET, SECRET[:6]]) == "failed for *** and ***"
    assert scrub("nothing", ["", SECRET]) == "nothing"


def _err(msg):
    return RuntimeError(msg)


def test_unity_catalog_errors_in_plain_words():
    cases = [
        (
            "[RequestId=1 ErrorClass=BAD_REQUEST.UC_CONNECTION_OAUTH_EXCHANGE_FAILED] ...,"
            " error_description -> AADSTS7000215: Invalid client secret provided.",
            400,
            "rejected the client secret",
        ),
        ("AADSTS700016: Application with identifier 'x' was not found", 400, "client ID"),
        (
            "PERMISSION_DENIED: Principal 'x' does not have CREATE CONNECTION on Metastore 'm'.",
            403,
            "CREATE CONNECTION privilege",
        ),
        ("User does not have CREATE CATALOG on Metastore 'm'.", 403, "CREATE CATALOG privilege"),
        ("Connection 'sales' already exists", 409, "already exists"),
        ("Connection 'sales' does not exist.", 404, "no longer exists"),
        (
            "CONNECTION/CONNECTION_HTTP_OAUTH_M2M must include the following option(s):"
            " client_secret.",
            400,
            "Enter the secret again",
        ),
        ("Something odd happened. Config: host=https://x, token=***", 502, "Something odd"),
    ]
    for msg, status, words in cases:
        p = plain_error(_err(msg), "add", [])
        assert p.status == status, msg
        assert words in p.message, (msg, p.message)
    p = plain_error(_err("Something odd happened. Config: host=https://x"), "add", [])
    assert "Config:" not in p.message


def test_owner_named_when_someone_else_owns_the_connection():
    p = plain_error(_err("User does not have MANAGE on Connection 'x'"), "change", [], "a@x.com")
    assert p.status == 403 and "owner (a@x.com)" in p.message


def test_plain_errors_never_carry_the_secret():
    p = plain_error(_err(f"bad option client_secret={SECRET}"), "add", [SECRET])
    assert SECRET not in p.message


def test_audit_values_drop_secrets():
    clean = validate(
        SQLSERVER,
        {
            "host": "h.example",
            "database": "d",
            "tenant_id": TENANT,
            "client_id": CLIENT,
            "client_secret": SECRET,
        },
    )
    assert secrets_of(SQLSERVER, clean) == [SECRET]
    kept = audit_values(SQLSERVER, clean)
    assert "client_secret" not in kept and kept["client_id"] == CLIENT
    assert SECRET not in json.dumps(kept)


def test_merge_lists_managed_first_hides_archived_and_never_secrets():
    pbi = create_request(
        POWERBI,
        "recon_pbi",
        validate(POWERBI, {"tenant_id": TENANT, "client_id": CLIENT, "client_secret": SECRET}),
    )
    infos = [
        {"name": "system_mcp", "connection_type": "HTTP", "options": {"host": "https://x"}},
        {"name": "old_sql", "connection_type": "SQLSERVER", "options": {"host": "h"}},
        {
            "name": "recon_pbi",
            "connection_type": "HTTP",
            "owner": "a@x.com",
            "options": pbi["options"],
        },
    ]
    meta = {
        "old_sql": {"archived_at": "2026-12-15T10:00:00Z"},
        "recon_pbi": {
            "last_test_at": "2026-12-15T11:00:00Z",
            "last_test_ok": True,
            "last_test_message": "Connected: 2 workspaces",
        },
    }
    items = merge(infos, meta, show_archived=False)
    assert [i["name"] for i in items] == ["recon_pbi", "system_mcp"]
    assert items[0]["last_test"]["ok"] and items[0]["type"] == "powerbi"
    assert not items[1]["managed"]
    assert SECRET not in json.dumps(items, default=str)
    assert [i["name"] for i in merge(infos, meta, show_archived=True)][:2] == [
        "old_sql",
        "recon_pbi",
    ]
