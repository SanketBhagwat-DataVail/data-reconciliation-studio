"""Connections screen (Phase 1b, C2): rules that don't need Databricks to test.

Every change runs as the signed-in admin through the Unity Catalog REST API (C0).
Unity Catalog refuses an update that leaves out a secret, so an edit always carries
the secrets again; "rotate" is an edit (checked in C2, 2026-12-15).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from backend.connection_types import ConnectionType, public_view

ADMINS_GROUP_DEFAULT = "admins"  # the workspace admins group


@dataclass(frozen=True)
class Plain(Exception):
    """An error for the admin, in plain words, with the HTTP status to answer with."""

    status: int
    message: str

    def __str__(self) -> str:
        return self.message


def is_connection_admin(groups: list[str], admins_group: str) -> bool:
    return admins_group in groups or ADMINS_GROUP_DEFAULT in groups


def scrub(text: str, secrets: list[str]) -> str:
    """Remove secret values from text that may be shown or stored (errors, audit)."""
    for s in sorted((s for s in secrets if s), key=len, reverse=True):
        text = text.replace(s, "***")
    return text


_AADSTS = {
    "AADSTS7000215": "Microsoft Entra rejected the client secret. Check that it is the"
    " secret's value (not its ID) and that it hasn't expired.",
    "AADSTS700016": "Microsoft Entra doesn't know this application (client) ID in this"
    " tenant. Check the client ID and the tenant ID.",
    "AADSTS90002": "Microsoft Entra doesn't know this tenant ID.",
    "AADSTS7000222": "The client secret has expired. Create a new one and enter it here.",
}


def plain_error(exc: Exception, action: str, secrets: list[str], owner: str | None = None) -> Plain:
    """A Unity Catalog error as a message an admin can act on."""
    raw = scrub(str(exc), secrets)
    low = raw.lower()
    for code, msg in _AADSTS.items():
        if code.lower() in low:
            return Plain(400, msg)
    if "oauth_exchange_failed" in low or "oauth token exchange failed" in low:
        return Plain(400, "Signing in with these details failed: " + _first_line(raw))
    if "required scopes" in low:
        return Plain(
            403,
            "The app isn't allowed to do this for you: it lacks an API scope. Ask whoever"
            " deploys the app to add it (resources/app.yml): " + _first_line(raw),
        )
    if "create connection" in low and ("does not have" in low or "permission" in low):
        return Plain(
            403,
            "You need the CREATE CONNECTION privilege on the metastore to add connections."
            " Ask a Unity Catalog admin to grant it.",
        )
    if "create catalog" in low and ("does not have" in low or "permission" in low):
        return Plain(
            403,
            "You need the CREATE CATALOG privilege on the metastore to make the connection's"
            " tables browsable. Ask a Unity Catalog admin to grant it.",
        )
    if "already exists" in low:
        return Plain(409, "A connection or catalog with this name already exists.")
    if "does not exist" in low or "not found" in low:
        return Plain(404, "This connection no longer exists in Unity Catalog.")
    if "permission" in low or "does not have" in low or "not authorized" in low:
        who = f" ({owner})" if owner else ""
        return Plain(
            403,
            f"Only the connection's owner{who} or a metastore admin can {action} it.",
        )
    if "must include the following option" in low:
        return Plain(400, "Enter the secret again: Unity Catalog needs it with every change.")
    return Plain(502, f"Unity Catalog refused to {action} the connection: {_first_line(raw)}")


def _first_line(text: str) -> str:
    line = text.strip().splitlines()[0] if text.strip() else ""
    line = re.sub(r"\s*Config:.*$", "", line)  # SDK appends its client config
    return line[:400]


def secrets_of(ctype: ConnectionType, values: dict[str, Any]) -> list[str]:
    return [str(values[f.key]) for f in ctype.fields if f.secret and values.get(f.key)]


def audit_values(ctype: ConnectionType, clean: dict[str, str]) -> dict[str, str]:
    """The form values safe to keep in the audit log: no secret fields."""
    secret_keys = {f.key for f in ctype.fields if f.secret}
    return {k: v for k, v in clean.items() if k not in secret_keys}


def merge(infos: list[dict[str, Any]], meta: dict[str, dict], show_archived: bool) -> list[dict]:
    """Connections as the screen lists them: the UC view plus the app's own record."""
    out = []
    for info in infos:
        view = public_view(info)
        m = meta.get(view["name"]) or {}
        view["archived_at"] = m.get("archived_at")
        view["last_test"] = (
            {"at": m["last_test_at"], "ok": m["last_test_ok"], "message": m["last_test_message"]}
            if m.get("last_test_at")
            else None
        )
        if view["archived_at"] and not show_archived:
            continue
        out.append(view)
    return sorted(out, key=lambda v: (not v["managed"], v["name"] or ""))
