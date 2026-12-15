"""C1: connection type registry. Form schemas, validation, UC requests, and that
secrets never reach anything the app shows."""

import json

import pytest

from backend.connection_types import (
    POWERBI,
    SQLSERVER,
    TYPES,
    FormErrors,
    catalog_request,
    check_name,
    create_request,
    get_type,
    public_view,
    type_of,
    validate,
)

TENANT = "c259298b-8226-47e0-8fb8-28b8d0fee073"
CLIENT = "6b6cfe72-0234-4437-9ebb-9add4d034683"
SECRET = "s3cr3t-Value~with.chars"
HOST = "rmuv.database.fabric.microsoft.com"


def sp_form(**over):
    return {
        "host": HOST,
        "database": "recon_test-e9558ec4",
        "tenant_id": TENANT,
        "client_id": CLIENT,
        "client_secret": SECRET,
        **over,
    }


def test_registry_has_the_two_first_types():
    assert set(TYPES) == {"sqlserver", "powerbi"}
    assert get_type("sqlserver") is SQLSERVER
    with pytest.raises(FormErrors, match="Unknown connection type"):
        get_type("tableau")


def test_form_schema_per_type():
    sql = SQLSERVER.schema()
    keys = [f["key"] for f in sql["fields"]]
    assert keys == [
        "host",
        "port",
        "database",
        "auth",
        "tenant_id",
        "client_id",
        "client_secret",
        "user",
        "password",
        "trust_server_certificate",
    ]
    by_key = {f["key"]: f for f in sql["fields"]}
    assert by_key["client_secret"]["kind"] == "secret"
    assert by_key["password"]["show_if"] == {"field": "auth", "equals": "sql_login"}
    assert by_key["port"]["default"] == "1433"
    assert sql["foreign_catalog"] and sql["wizard"] == "tables"

    pbi = POWERBI.schema()
    assert [f["key"] for f in pbi["fields"]] == ["tenant_id", "client_id", "client_secret"]
    assert pbi["wizard"] == "powerbi_model" and not pbi["foreign_catalog"]
    # Every schema is plain JSON, and no secret field carries a default value.
    for t in TYPES.values():
        s = t.schema()
        json.dumps(s)
        assert all("default" not in f for f in s["fields"] if f["kind"] == "secret")


def test_sqlserver_service_principal_maps_to_uc_m2m_options():
    clean = validate(SQLSERVER, sp_form())
    assert clean["auth"] == "service_principal" and clean["port"] == "1433"
    body = create_request(SQLSERVER, "fabric_sales", clean)
    assert body["connection_type"] == "SQLSERVER"
    assert body["options"] == {
        "host": HOST,
        "port": "1433",
        "trustServerCertificate": "false",
        "client_id": CLIENT,
        "client_secret": SECRET,
        "token_endpoint": f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token",
        "oauth_scope": "https://database.windows.net/.default",
    }
    assert catalog_request(SQLSERVER, "fabric_sales", clean) == {
        "name": "fabric_sales",
        "connection_name": "fabric_sales",
        "options": {"database": "recon_test-e9558ec4"},
        "comment": "recon-studio:sqlserver",
    }


def test_sqlserver_login_maps_to_user_and_password():
    form = {
        "host": "sql01.corp.example",
        "port": "14330",
        "database": "Sales",
        "auth": "sql_login",
        "user": "recon_reader",
        "password": SECRET,
        "trust_server_certificate": True,
    }
    opts = create_request(SQLSERVER, "sales", validate(SQLSERVER, form))["options"]
    assert opts == {
        "host": "sql01.corp.example",
        "port": "14330",
        "trustServerCertificate": "true",
        "user": "recon_reader",
        "password": SECRET,
    }


def test_hidden_fields_are_not_required_and_not_sent():
    clean = validate(SQLSERVER, sp_form())
    assert "user" not in clean and "password" not in clean


def test_powerbi_maps_to_http_connection():
    clean = validate(POWERBI, {"tenant_id": TENANT, "client_id": CLIENT, "client_secret": SECRET})
    body = create_request(POWERBI, "recon_pbi", clean)
    assert body["connection_type"] == "HTTP"
    assert body["options"] == {
        "host": "https://api.powerbi.com",
        "port": "443",
        "base_path": "/v1.0/myorg",
        "oauth_scope": "https://analysis.windows.net/powerbi/api/.default",
        "client_id": CLIENT,
        "client_secret": SECRET,
        "token_endpoint": f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token",
    }
    with pytest.raises(FormErrors, match="no foreign catalog"):
        catalog_request(POWERBI, "recon_pbi", clean)


@pytest.mark.parametrize(
    "form, field",
    [
        (sp_form(host="https://x.example"), "host"),
        (sp_form(host="a b"), "host"),
        (sp_form(port="70000"), "port"),
        (sp_form(port="14x"), "port"),
        (sp_form(tenant_id="contoso"), "tenant_id"),
        (sp_form(client_secret=""), "client_secret"),
        (sp_form(client_secret="a\nb"), "client_secret"),
        (sp_form(database="x'; drop"), "database"),
        (sp_form(auth="kerberos"), "auth"),
        (sp_form(extra="1"), "extra"),
        ({k: v for k, v in sp_form().items() if k != "host"}, "host"),
        (sp_form(auth="sql_login"), "user"),
    ],
)
def test_invalid_forms_name_the_field(form, field):
    with pytest.raises(FormErrors) as e:
        validate(SQLSERVER, form)
    assert field in e.value.errors


def test_error_messages_never_echo_a_secret():
    with pytest.raises(FormErrors) as e:
        validate(SQLSERVER, sp_form(client_secret="bad\nsecret-value", tenant_id="x"))
    assert "secret-value" not in str(e.value) and "secret-value" not in str(e.value.errors)


def test_edit_without_secret_keeps_the_stored_one():
    form = {k: v for k, v in sp_form().items() if k != "client_secret"}
    with pytest.raises(FormErrors, match="client_secret"):
        validate(SQLSERVER, form)
    clean = validate(SQLSERVER, form, keep_secrets=True)
    assert "client_secret" not in create_request(SQLSERVER, "s", clean)["options"]


@pytest.mark.parametrize("name", ["Sales", "1abc", "a-b", "", "a" * 64, "a;b"])
def test_bad_connection_names(name):
    with pytest.raises(FormErrors, match="lowercase"):
        check_name(name)


def uc_info(ctype, options, name="c"):
    return {
        "name": name,
        "connection_type": ctype,
        "owner": "admin@example.com",
        "comment": "recon-studio",
        "options": options,
    }


def test_public_view_never_contains_secrets_even_if_uc_returns_them():
    for ctype in (SQLSERVER, POWERBI):
        form = (
            sp_form()
            if ctype is SQLSERVER
            else {
                "tenant_id": TENANT,
                "client_id": CLIENT,
                "client_secret": SECRET,
            }
        )
        opts = create_request(ctype, "c", validate(ctype, form))["options"]
        opts["password"] = SECRET  # even an option the type doesn't use
        view = public_view(uc_info(ctype.uc_type, opts))
        assert SECRET not in json.dumps(view)
        assert view["type"] == ctype.key and view["managed"]
        assert view["values"]["tenant_id"] == TENANT
        assert view["values"]["client_id"] == CLIENT


def test_public_view_round_trips_to_the_edit_form():
    opts = create_request(SQLSERVER, "c", validate(SQLSERVER, sp_form()))["options"]
    values = public_view(uc_info("SQLSERVER", opts))["values"]
    assert values == {
        "host": HOST,
        "port": "1433",
        "client_id": CLIENT,
        "tenant_id": TENANT,
        "auth": "service_principal",
    }
    # Editing with the shown values (plus the database) and no secret is valid.
    assert validate(SQLSERVER, {**values, "database": "d"}, keep_secrets=True)


def test_unmanaged_connections_are_listed_but_not_editable():
    view = public_view(uc_info("HTTP", {"host": "https://example.com", "bearer_token": SECRET}))
    assert view["type"] is None and not view["managed"] and view["values"] == {}
    assert SECRET not in json.dumps(view)
    assert type_of(uc_info("SNOWFLAKE", {})) is None
