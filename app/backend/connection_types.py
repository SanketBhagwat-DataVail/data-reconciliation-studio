"""Connection types (Phase 1b, C1): one declaration per kind of system.

A declaration says which form fields the Connections screen shows, how they map to
the Unity Catalog connection's options, how the connection is tested (C3), and how
it appears in the wizard (C4). Adding an instance of a declared type needs no code.

Secrets live in the connection itself (C0 decision): the form's secret fields go to
the UC REST API as the signed-in admin, never into SQL text, and never come back out.
Everything the app shows about a connection is built from an allow-list of the
declared non-secret fields, so a secret can't reach an API response even if Unity
Catalog returned one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

FieldKind = Literal["text", "number", "guid", "secret", "choice", "boolean"]

_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_GUID = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
_HOST = re.compile(
    r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,62}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,62}[A-Za-z0-9])?)*$"
)
_DATABASE = re.compile(r"^[^\x00-\x1f'\"\\;]{1,128}$")
_LOGIN = re.compile(r"^[^\x00-\x1f]{1,128}$")


@dataclass(frozen=True)
class FormField:
    key: str
    label: str
    kind: FieldKind
    required: bool = True
    default: str | None = None
    help: str = ""
    pattern: re.Pattern[str] | None = None
    choices: tuple[tuple[str, str], ...] = ()  # (value, label)
    show_if: tuple[str, str] | None = None  # shown (and required) only when field == value
    min_value: int | None = None
    max_value: int | None = None

    @property
    def secret(self) -> bool:
        return self.kind == "secret"

    def schema(self) -> dict[str, Any]:
        """The field as the frontend sees it. Never carries a value for a secret."""
        out: dict[str, Any] = {
            "key": self.key,
            "label": self.label,
            "kind": self.kind,
            "required": self.required,
            "help": self.help,
        }
        if self.default is not None and not self.secret:
            out["default"] = self.default
        if self.choices:
            out["choices"] = [{"value": v, "label": label} for v, label in self.choices]
        if self.show_if:
            out["show_if"] = {"field": self.show_if[0], "equals": self.show_if[1]}
        return out


@dataclass(frozen=True)
class Probe:
    """How C3 tests a connection: `database` lists schemas through the foreign catalog
    and counts one table; `http` calls `path` through `http_request`."""

    kind: Literal["database", "http"]
    path: str | None = None
    description: str = ""


@dataclass(frozen=True)
class ConnectionType:
    key: str
    label: str
    description: str
    uc_type: str  # Unity Catalog connection_type
    fields: tuple[FormField, ...]
    probe: Probe
    wizard: Literal["tables", "powerbi_model"]  # tables: browse the foreign catalog
    foreign_catalog: bool = False
    fixed_options: dict[str, str] = field(default_factory=dict)

    def visible_fields(self, values: dict[str, Any]) -> list[FormField]:
        return [
            f
            for f in self.fields
            if f.show_if is None or str(values.get(f.show_if[0], "")) == f.show_if[1]
        ]

    def schema(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "description": self.description,
            "fields": [f.schema() for f in self.fields],
            "foreign_catalog": self.foreign_catalog,
            "test": self.probe.description,
            "wizard": self.wizard,
        }


# --- Validation ---------------------------------------------------------------------------


class FormErrors(ValueError):
    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


def _check(f: FormField, raw: Any) -> tuple[str | None, str | None]:
    """(clean value, error). Values are kept as strings: UC options are strings."""
    if f.kind == "boolean":
        if isinstance(raw, bool):
            return ("true" if raw else "false"), None
        if str(raw).lower() in ("true", "false"):
            return str(raw).lower(), None
        return None, "must be true or false"
    value = str(raw).strip() if not f.secret else str(raw)
    if f.kind == "number":
        if not value.isdigit():
            return None, "must be a whole number"
        n = int(value)
        if (f.min_value is not None and n < f.min_value) or (
            f.max_value is not None and n > f.max_value
        ):
            return None, f"must be between {f.min_value} and {f.max_value}"
        return str(n), None
    if f.kind == "guid" and not _GUID.match(value):
        return None, "must be an ID like 00000000-0000-0000-0000-000000000000"
    if f.kind == "choice" and value not in {v for v, _ in f.choices}:
        return None, "pick one of the options"
    if f.kind == "secret" and (not value or any(c in value for c in "\r\n\x00")):
        return None, "is empty or contains line breaks"
    if f.pattern is not None and not f.pattern.match(value):
        return None, "is not valid"
    return value, None


def validate(
    ctype: ConnectionType, values: dict[str, Any], *, keep_secrets: bool = False
) -> dict[str, str]:
    """Clean form values, or FormErrors keyed by field. With `keep_secrets` (an edit),
    a missing secret means "keep the stored one" and is left out of the result."""
    errors: dict[str, str] = {}
    clean: dict[str, str] = {}
    known = {f.key for f in ctype.fields}
    for key in values:
        if key not in known:
            errors[key] = "is not a field of this connection type"
    # Which fields apply depends on choices, and an omitted choice takes its default.
    with_defaults = {
        f.key: f.default for f in ctype.fields if f.default is not None and not f.secret
    } | {k: v for k, v in values.items() if v not in (None, "")}
    for f in ctype.visible_fields(with_defaults):
        raw = values.get(f.key)
        if raw is None or (isinstance(raw, str) and raw == ""):
            if f.secret and keep_secrets:
                continue
            if f.default is not None:
                raw = f.default
            elif f.required:
                errors[f.key] = "is required"
                continue
            else:
                continue
        value, err = _check(f, raw)
        if err:
            errors[f.key] = f"{f.label} {err}"
        else:
            clean[f.key] = value  # type: ignore[assignment]
    if errors:
        raise FormErrors(errors)
    return clean


def check_name(name: str) -> str:
    if not _NAME.match(name or ""):
        raise FormErrors(
            {"name": "Name must start with a letter and use lowercase letters, digits and _"}
        )
    return name


# --- The declared types --------------------------------------------------------------------

_AUTH_SP = "service_principal"
_AUTH_LOGIN = "sql_login"

_TENANT = FormField(
    "tenant_id", "Directory (tenant) ID", "guid", help="The Microsoft Entra tenant of the app"
)
_CLIENT = FormField("client_id", "Application (client) ID", "guid")
_CLIENT_SECRET = FormField(
    "client_secret", "Client secret", "secret", help="Stored in the connection; never shown again"
)

SQLSERVER = ConnectionType(
    key="sqlserver",
    label="SQL Server",
    description="SQL Server, Azure SQL Database, Azure SQL Managed Instance or a Fabric SQL"
    " database, through Lakehouse Federation.",
    uc_type="SQLSERVER",
    foreign_catalog=True,
    wizard="tables",
    probe=Probe("database", description="Lists the schemas and counts the rows of one table"),
    fields=(
        FormField("host", "Server host name", "text", pattern=_HOST, help="Without tcp: or port"),
        FormField("port", "Port", "number", default="1433", min_value=1, max_value=65535),
        FormField(
            "database",
            "Database",
            "text",
            pattern=_DATABASE,
            help="The database the foreign catalog shows",
        ),
        FormField(
            "auth",
            "Sign-in method",
            "choice",
            default=_AUTH_SP,
            choices=(
                (_AUTH_SP, "Service principal (Microsoft Entra ID), recommended"),
                (_AUTH_LOGIN, "SQL login (user name and password)"),
            ),
        ),
        FormField(**{**_TENANT.__dict__, "show_if": ("auth", _AUTH_SP)}),
        FormField(**{**_CLIENT.__dict__, "show_if": ("auth", _AUTH_SP)}),
        FormField(**{**_CLIENT_SECRET.__dict__, "show_if": ("auth", _AUTH_SP)}),
        FormField("user", "User name", "text", pattern=_LOGIN, show_if=("auth", _AUTH_LOGIN)),
        FormField(
            "password",
            "Password",
            "secret",
            show_if=("auth", _AUTH_LOGIN),
            help="Stored in the connection; never shown again",
        ),
        FormField(
            "trust_server_certificate",
            "Trust the server certificate",
            "boolean",
            required=False,
            default="false",
            help="Only for servers with a self-signed certificate",
        ),
    ),
)

POWERBI = ConnectionType(
    key="powerbi",
    label="Power BI / Fabric",
    description="Power BI and Fabric semantic models, through the Power BI REST API with a"
    " service principal.",
    uc_type="HTTP",
    wizard="powerbi_model",
    probe=Probe("http", path="/groups", description="Signs in and lists the workspaces"),
    fixed_options={
        "host": "https://api.powerbi.com",
        "port": "443",
        "base_path": "/v1.0/myorg",
        "oauth_scope": "https://analysis.windows.net/powerbi/api/.default",
    },
    fields=(_TENANT, _CLIENT, _CLIENT_SECRET),
)

TYPES: dict[str, ConnectionType] = {t.key: t for t in (SQLSERVER, POWERBI)}


def get_type(key: str) -> ConnectionType:
    try:
        return TYPES[key]
    except KeyError:
        raise FormErrors({"type": f"Unknown connection type {key!r}"}) from None


# --- To Unity Catalog ----------------------------------------------------------------------


def _token_endpoint(tenant_id: str) -> str:
    return f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"


def uc_options(ctype: ConnectionType, clean: dict[str, str]) -> dict[str, str]:
    """The connection's UC options. Option names for SQL Server sign-in come from S2:
    `token_endpoint` selects OAuth M2M; without it UC expects `user` and `password`."""
    if ctype is SQLSERVER:
        opts = {
            "host": clean["host"],
            "port": clean["port"],
            "trustServerCertificate": clean.get("trust_server_certificate", "false"),
        }
        if clean["auth"] == _AUTH_SP:
            opts |= {
                "client_id": clean["client_id"],
                "token_endpoint": _token_endpoint(clean["tenant_id"]),
                "oauth_scope": "https://database.windows.net/.default",
            }
            if "client_secret" in clean:
                opts["client_secret"] = clean["client_secret"]
        else:
            opts["user"] = clean["user"]
            if "password" in clean:
                opts["password"] = clean["password"]
        return opts
    if ctype is POWERBI:
        opts = dict(ctype.fixed_options) | {
            "client_id": clean["client_id"],
            "token_endpoint": _token_endpoint(clean["tenant_id"]),
        }
        if "client_secret" in clean:
            opts["client_secret"] = clean["client_secret"]
        return opts
    raise FormErrors({"type": f"no option mapping for {ctype.key}"})


def create_request(ctype: ConnectionType, name: str, clean: dict[str, str]) -> dict[str, Any]:
    """Body for POST /api/2.1/unity-catalog/connections (sent as the signed-in admin)."""
    return {
        "name": check_name(name),
        "connection_type": ctype.uc_type,
        "options": uc_options(ctype, clean),
        "comment": f"recon-studio:{ctype.key}",
    }


def catalog_request(ctype: ConnectionType, name: str, clean: dict[str, str]) -> dict[str, Any]:
    """Body for POST /api/2.1/unity-catalog/catalogs: the foreign catalog that makes a
    database connection's tables browsable like any UC table."""
    if not ctype.foreign_catalog:
        raise FormErrors({"type": f"{ctype.label} connections have no foreign catalog"})
    return {
        "name": check_name(name),
        "connection_name": name,
        "options": {"database": clean["database"]},
        "comment": f"recon-studio:{ctype.key}",
    }


# --- From Unity Catalog --------------------------------------------------------------------

# Non-secret UC options the app may show, per type, mapped back to form fields.
_SHOWN_OPTIONS: dict[str, dict[str, str]] = {
    "sqlserver": {"host": "host", "port": "port", "user": "user", "client_id": "client_id"},
    "powerbi": {"client_id": "client_id"},
}
_TENANT_IN_ENDPOINT = re.compile(r"login\.microsoftonline\.com/([0-9a-fA-F-]{36})/")


def type_of(info: dict[str, Any]) -> ConnectionType | None:
    """The declared type of a UC connection, or None for connections the app doesn't manage."""
    ctype = str(info.get("connection_type", "")).upper()
    opts = info.get("options") or {}
    if ctype == "SQLSERVER":
        return SQLSERVER
    if ctype == "HTTP" and str(opts.get("host", "")).rstrip("/") == "https://api.powerbi.com":
        return POWERBI
    return None


def public_view(info: dict[str, Any]) -> dict[str, Any]:
    """What the app shows about a connection. Built only from allow-listed fields."""
    ctype = type_of(info)
    opts = info.get("options") or {}
    values: dict[str, str] = {}
    if ctype is not None:
        for opt, form_key in _SHOWN_OPTIONS[ctype.key].items():
            if opt in opts and opts[opt] not in (None, "", "*********(redacted)"):
                values[form_key] = str(opts[opt])
        if m := _TENANT_IN_ENDPOINT.search(str(opts.get("token_endpoint", ""))):
            values["tenant_id"] = m.group(1)
        if ctype is SQLSERVER:
            values["auth"] = _AUTH_SP if "client_id" in values else _AUTH_LOGIN
    return {
        "name": info.get("name"),
        "type": ctype.key if ctype else None,
        "type_label": ctype.label if ctype else str(info.get("connection_type", "")).title(),
        "managed": ctype is not None,
        "owner": info.get("owner"),
        "comment": info.get("comment"),
        "created_at": info.get("created_at"),
        "updated_at": info.get("updated_at"),
        "values": values,
    }
