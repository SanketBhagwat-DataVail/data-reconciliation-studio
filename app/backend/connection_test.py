"""Test connection (Phase 1b, C3): a small probe per type, answered in plain words.

SQL Server through the foreign catalog: list schemas, then read one row of one table
(one row, not count(*): a test must not scan a client's large table). Power BI: sign
in through the UC HTTP connection and list the workspaces.

Databricks hides why a SQL Server connection failed: a wrong host, a blocked port and
a wrong database all read "Failed to connect to the database" (C3, 2026-12-15). So on
that error the app checks, from its own network, whether the host resolves and the
port answers, and says which layer failed. Sign-in to Microsoft Entra is checked by
Unity Catalog when the connection is saved, so a reachable server that still refuses
means the database name or the database user.
"""

from __future__ import annotations

import json
import re
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from backend.connections import _AADSTS

# Schemas every SQL Server database has; a test reads from the first other one.
SYSTEM_SCHEMAS = {
    "information_schema",
    "sys",
    "guest",
    "db_accessadmin",
    "db_backupoperator",
    "db_datareader",
    "db_datawriter",
    "db_ddladmin",
    "db_denydatareader",
    "db_denydatawriter",
    "db_owner",
    "db_securityadmin",
}


@dataclass
class TestResult:
    ok: bool
    message: str
    steps: list[str] = field(default_factory=list)
    seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "message": self.message,
            "steps": self.steps,
            "seconds": round(self.seconds, 1),
        }


Query = Callable[[str], list[dict]]


def _q(ident: str) -> str:
    return "`" + ident.replace("`", "``") + "`"


def dns_check(host: str) -> str | None:
    """None if the host resolves, else the reason."""
    try:
        socket.getaddrinfo(host, None)
        return None
    except OSError as e:
        return str(e) or "does not resolve"


def tcp_check(host: str, port: int, timeout: float = 5.0) -> str | None:
    """None if the port accepts a connection, else the reason."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return None
    except OSError as e:
        return str(e) or "no answer"


def common_error(raw: str) -> str | None:
    """Errors that read the same for every type, in plain words."""
    low = raw.lower()
    for code, msg in _AADSTS.items():
        if code.lower() in low:
            return msg
    if "use connection" in low and ("permission" in low or "does not have" in low):
        return "You need USE CONNECTION on this connection to test it."
    if "use catalog" in low and ("permission" in low or "does not have" in low):
        return "You need USE CATALOG on this connection's catalog to test it."
    if "feature_not_enabled" in low or "is not enabled" in low:
        return "A Databricks feature this connection needs is not enabled in the workspace: " + (
            _first(raw)
        )
    if "catalog" in low and ("not found" in low or "does not exist" in low):
        return "The connection has no catalog. Save it again to create one."
    return None


def _first(text: str) -> str:
    line = text.strip().splitlines()[0] if text.strip() else ""
    return line[:300]


# --- SQL Server -----------------------------------------------------------------------------


def test_sqlserver(
    catalog: str,
    host: str,
    port: int,
    query: Query,
    dns: Callable[[str], str | None] = dns_check,
    tcp: Callable[[str, int], str | None] = tcp_check,
) -> TestResult:
    steps: list[str] = []
    try:
        schemas = [r["databaseName"] for r in query(f"SHOW SCHEMAS IN {_q(catalog)}")]
    except Exception as e:  # noqa: BLE001
        return _sqlserver_failure(str(e), host, port, dns, tcp, steps)
    user = [s for s in schemas if s.lower() not in SYSTEM_SCHEMAS]
    steps.append(f"Connected: {len(user)} schema(s) besides the system ones")
    ordered = sorted(user, key=lambda s: (s.lower() != "dbo", s.lower()))
    for schema in ordered[:5]:
        try:
            tables = query(f"SHOW TABLES IN {_q(catalog)}.{_q(schema)}")
        except Exception as e:  # noqa: BLE001
            msg = common_error(str(e)) or _first(str(e))
            return TestResult(False, f"Connected, but listing {schema} failed: {msg}", steps)
        if not tables:
            continue
        table = tables[0]["tableName"]
        full = f"{_q(catalog)}.{_q(schema)}.{_q(table)}"
        try:
            query(f"SELECT * FROM {full} LIMIT 1")
        except Exception as e:  # noqa: BLE001
            low = str(e).lower()
            if "permission" in low or "denied" in low:
                return TestResult(
                    False,
                    f"Connected, but the sign-in can't read {schema}.{table}. Give its database"
                    " user read access (for example the db_datareader role).",
                    steps,
                )
            return TestResult(
                False,
                f"Connected, but reading {schema}.{table} failed: "
                + (common_error(str(e)) or _first(str(e))),
                steps,
            )
        steps.append(f"Read a row from {schema}.{table}")
        return TestResult(True, f"Connected. Read {schema}.{table}.", steps)
    return TestResult(
        True,
        "Connected, but the sign-in sees no tables. Check that its database user can read"
        " the tables you want to compare.",
        steps,
    )


def _sqlserver_failure(
    raw: str,
    host: str,
    port: int,
    dns: Callable[[str], str | None],
    tcp: Callable[[str, int], str | None],
    steps: list[str],
) -> TestResult:
    if msg := common_error(raw):
        return TestResult(False, msg, steps)
    if "failed to connect" not in raw.lower() and "failed_jdbc" not in raw.lower():
        return TestResult(False, "The test failed: " + _first(raw), steps)
    # Databricks hides the cause; check the layers from the app's own network.
    if why := dns(host):
        steps.append(f"Host name lookup failed: {why}")
        return TestResult(
            False, f"The server name {host} can't be found. Check the host name.", steps
        )
    steps.append("Host name found")
    if why := tcp(host, port):
        steps.append(f"Port {port} didn't answer: {why}")
        return TestResult(
            False,
            f"{host} didn't answer on port {port}. Check the port, and that the server's"
            " firewall allows connections from Databricks. Ask IT if it needs an IP"
            " allow-list or a private link.",
            steps,
        )
    steps.append(f"Port {port} answered")
    return TestResult(
        False,
        "The server answered, but refused the connection to the database. Check the database"
        " name, and that the sign-in has a user in that database (for a service principal:"
        " CREATE USER … FROM EXTERNAL PROVIDER) with read access. For a SQL login, check the"
        " user name and password.",
        steps,
    )


# --- Power BI ------------------------------------------------------------------------------

_HTTP_CODE = re.compile(r"failed with code (\d{3})")


def test_powerbi(connection: str, query: Query) -> TestResult:
    steps: list[str] = []
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", connection):
        return TestResult(False, "This connection's name can't be used in a test.", steps)
    try:
        row = query(
            f"SELECT http_request(conn => '{connection}', method => 'GET', path => '/groups') AS r"
        )[0]["r"]
    except Exception as e:  # noqa: BLE001
        raw = str(e)
        if msg := common_error(raw):
            return TestResult(False, msg, steps)
        m = _HTTP_CODE.search(raw)
        if m and m.group(1) in ("401", "403"):
            return TestResult(
                False,
                "Signed in to Microsoft Entra, but Power BI refused the service principal."
                " A Fabric admin must allow service principals to use Power BI APIs (tenant"
                " setting) for a group that contains it.",
                ["Signed in to Microsoft Entra"],
            )
        return TestResult(False, "Power BI didn't answer as expected: " + _first(raw), steps)
    if isinstance(row, str):
        row = json.loads(row)
    status = int(row.get("status_code") or 0)
    if status != 200:
        return TestResult(False, f"Power BI answered HTTP {status}.", steps)
    body = json.loads(row.get("text") or "{}")
    names = [g.get("name") for g in body.get("value") or []]
    steps += ["Signed in to Microsoft Entra", f"Power BI lists {len(names)} workspace(s)"]
    if not names:
        return TestResult(
            True,
            "Connected, but the service principal is in no workspace. Add it to the"
            " workspaces to compare, as Contributor or higher.",
            steps,
        )
    shown = ", ".join(n for n in names[:5] if n)
    more = f" and {len(names) - 5} more" if len(names) > 5 else ""
    return TestResult(True, f"Connected. Workspaces: {shown}{more}.", steps)


def run(ctype_key: str, name: str, values: dict[str, str], query: Query, **probes) -> TestResult:
    start = time.monotonic()
    if ctype_key == "sqlserver":
        result = test_sqlserver(
            name, values.get("host", ""), int(values.get("port") or 1433), query, **probes
        )
    elif ctype_key == "powerbi":
        result = test_powerbi(name, query)
    else:
        result = TestResult(False, "This connection type can't be tested from the app.")
    result.seconds = time.monotonic() - start
    return result
