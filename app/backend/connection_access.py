"""Who can use a connection, and what the wizard offers (Phase 1b, C4).

"Can compare" is one access level, granted and revoked as a whole by the signed-in
admin in SQL (`GRANT` / `REVOKE`, `sql` scope; the permissions REST API needs a
`unity-catalog` scope that apps can't request, checked 2026-12-15):
- USE CONNECTION on the connection;
- for a database connection, USE CATALOG, USE SCHEMA and SELECT on its foreign catalog.

USE CATALOG alone lists the catalog but reads nothing, so the tables of the foreign
catalog only browse like any UC table with USE SCHEMA and SELECT too. The connection's
sign-in is a read-only service principal for one system (PLAN §5), so read on the
whole catalog is read on what that sign-in can see.
"""

from __future__ import annotations

import re
from typing import Any

from backend.connection_types import TYPES, ConnectionType

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
CONNECTION_PRIVS = ("USE_CONNECTION",)
CATALOG_PRIVS = ("USE_CATALOG", "USE_SCHEMA", "SELECT")


def check_principal(principal: str) -> str:
    """A user (e-mail), group name or service principal application ID, as typed."""
    p = (principal or "").strip()
    if not p:
        raise ValueError("Enter a user's e-mail, a group name or a service principal ID.")
    if len(p) > 255 or any(ord(ch) < 32 for ch in p):
        raise ValueError("That isn't a valid user, group or service principal name.")
    return p


def _q(ident: str) -> str:
    return "`" + ident.replace("`", "``") + "`"


def grants_from_show(rows: list[dict[str, Any]], object_type: str) -> list[dict[str, Any]]:
    """SHOW GRANTS rows (principal, action_type, object_type) on the object itself, as
    privilege assignments: {"principal", "privileges": ["USE_CONNECTION", ...]}."""
    out: dict[str, list[str]] = {}
    for raw in rows:
        # The warehouse names the columns Principal, ActionType, ObjectType (checked C4).
        r = {k.lower().replace("_", ""): v for k, v in raw.items()}
        if (r.get("objecttype") or "").upper() != object_type.upper():
            continue  # e.g. grants on the catalog's schemas
        priv = (r.get("actiontype") or "").upper().replace(" ", "_")
        out.setdefault(r["principal"], []).append(priv)
    return [{"principal": p, "privileges": v} for p, v in out.items()]


def show_statements(name: str, has_catalog: bool) -> tuple[str, str | None]:
    return (
        f"SHOW GRANTS ON CONNECTION {_q(name)}",
        f"SHOW GRANTS ON CATALOG {_q(name)}" if has_catalog else None,
    )


def change_statements(name: str, principal: str, grant: bool, has_catalog: bool) -> list[str]:
    """GRANT or REVOKE "can compare": the connection first, then its catalog."""
    verb, prep = ("GRANT", "TO") if grant else ("REVOKE", "FROM")
    privs = lambda ps: ", ".join(p.replace("_", " ") for p in ps)  # noqa: E731
    out = [f"{verb} {privs(CONNECTION_PRIVS)} ON CONNECTION {_q(name)} {prep} {_q(principal)}"]
    if has_catalog:
        out.append(f"{verb} {privs(CATALOG_PRIVS)} ON CATALOG {_q(name)} {prep} {_q(principal)}")
    return out


def _privs(assignments: list[dict[str, Any]]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for a in assignments or []:
        out.setdefault(a["principal"], set()).update(a.get("privileges") or [])
    return out


def access_rows(
    connection_grants: list[dict[str, Any]],
    catalog_grants: list[dict[str, Any]] | None,
    owner: str | None = None,
) -> list[dict[str, Any]]:
    """One row per principal with any of the "can compare" privileges.

    `*_grants`: `privilege_assignments` from the permissions API (direct grants only).
    `catalog_grants` is None for a connection without a foreign catalog. ALL_PRIVILEGES
    counts as holding every privilege."""
    conn = _privs(connection_grants)
    cat = _privs(catalog_grants or []) if catalog_grants is not None else {}
    rows = []
    for p in sorted(set(conn) | set(cat), key=str.lower):
        held_conn = conn.get(p, set())
        held_cat = cat.get(p, set())
        relevant = (held_conn & {*CONNECTION_PRIVS, "ALL_PRIVILEGES"}) | (
            held_cat & {*CATALOG_PRIVS, "ALL_PRIVILEGES"}
        )
        if not relevant:
            continue
        missing = [x for x in CONNECTION_PRIVS if not _has(held_conn, x)]
        if catalog_grants is not None:
            missing += [x for x in CATALOG_PRIVS if not _has(held_cat, x)]
        rows.append(
            {
                "principal": p,
                "privileges": {
                    "connection": sorted(held_conn),
                    **({"catalog": sorted(held_cat)} if catalog_grants is not None else {}),
                },
                "complete": not missing,
                "missing": [m.replace("_", " ") for m in missing],
                "owner": p == owner,
            }
        )
    return rows


def _has(held: set[str], priv: str) -> bool:
    return priv in held or "ALL_PRIVILEGES" in held


# --- The wizard -----------------------------------------------------------------------------


def _type_of_catalog(info: dict[str, Any]) -> ConnectionType | None:
    kind = info.get("securable_kind") or ""
    for t in TYPES.values():
        if t.foreign_catalog and t.wizard == "tables" and kind == f"CATALOG_FOREIGN_{t.uc_type}":
            return t
    return None


def wizard_sources(catalogs: list[dict[str, Any]], meta: dict[str, dict]) -> list[dict[str, Any]]:
    """Connections the user can pick tables from: foreign catalogs they can see (Unity
    Catalog lists only those they hold a privilege on), of a type the wizard browses,
    whose connection isn't archived."""
    out = []
    for c in catalogs:
        conn = c.get("connection_name")
        if c.get("catalog_type") != "FOREIGN_CATALOG" or not conn:
            continue
        t = _type_of_catalog(c)
        if t is None or (meta.get(conn) or {}).get("archived_at"):
            continue
        out.append({"connection": conn, "catalog": c["name"], "type": t.key, "label": t.label})
    return sorted(out, key=lambda s: s["connection"])


def databricks_catalogs(catalogs: list[dict[str, Any]]) -> list[str]:
    """Catalogs offered for Databricks tables: not foreign ones, which are picked through
    their connection, so the config says which system the table lives in."""
    return sorted(
        c["name"]
        for c in catalogs
        if c.get("catalog_type") != "FOREIGN_CATALOG" and _IDENT.match(c["name"])
    )


def source_catalog_issue(
    system: str, catalog: str, connection: str | None, catalogs: dict[str, dict]
) -> str | None:
    """A config's side must name its catalog consistently with its system: a Databricks
    table isn't in a foreign catalog, and a connection's table is in that connection's
    foreign catalog. `catalogs`: catalog name (lowercase) → catalog info, as the user sees."""
    info = catalogs.get(catalog.lower())
    if system == "databricks":
        if info and info.get("catalog_type") == "FOREIGN_CATALOG":
            return (
                f"{catalog} belongs to the connection {info.get('connection_name')}; pick the"
                " table through that connection."
            )
        return None
    if info is None:
        return f"You can't use the catalog {catalog}, or it doesn't exist."
    if (info.get("connection_name") or "").lower() != (connection or "").lower():
        return f"{catalog} isn't the catalog of the connection {connection}."
    if _type_of_catalog(info) is None or _type_of_catalog(info).key != system:
        return f"{catalog} isn't a {system} catalog."
    return None
