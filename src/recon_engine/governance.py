"""Access rules for the results and Lakebridge schemas (M7). Pure SQL generation.

Model:
- `users_group` (an account group) may read the results schema: run summaries, check
  results and stored differences. The app reads as the signed-in user, so this grant is
  what lets a user see runs at all.
- `recon_mismatch.source_value` / `target_value` are behind a column mask: members of
  `investigators_group` see the stored values; everyone else sees HIDDEN (NULL stays
  NULL, so "missing on this side" still shows). Keys, columns and counts stay visible.
  Values of a config's masked columns are already SHA-256 hashed at write.
- The Lakebridge metadata schema holds raw, unmasked values: nobody but its owner (the
  runner identity) may have a grant on it or on its tables.

`jobs/recon_setup.py` applies this as the runner identity, which owns both schemas.
Grants on the catalog are not ours to change: `catalog_exposure` reports any catalog-wide
grant that would let others read the Lakebridge schema anyway.
"""

from __future__ import annotations

import re

HIDDEN = "[hidden]"
MASK_FUNCTION = "mismatch_value_mask"
MASKED_COLUMNS = ("source_value", "target_value")
# Catalog privileges that reach every schema's data.
READS_ALL = {"ALL PRIVILEGES", "ALL_PRIVILEGES", "SELECT", "MANAGE", "MODIFY"}

_GROUP = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._@+-]{0,254}$")


def q(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def check_group(name: str) -> str:
    if not _GROUP.match(name):
        raise ValueError(f"not a valid group name: {name!r}")
    return name


def sql_string(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def results_statements(
    catalog: str, schema: str, users_group: str, investigators_group: str
) -> list[str]:
    """Idempotent statements: grants for users, and the value mask on recon_mismatch."""
    users = q(check_group(users_group))
    inv = check_group(investigators_group)
    ns = f"{q(catalog)}.{q(schema)}"
    fn = f"{ns}.{q(MASK_FUNCTION)}"
    out = [
        f"GRANT USE CATALOG ON CATALOG {q(catalog)} TO {users}",
        f"GRANT USE SCHEMA, SELECT, EXECUTE ON SCHEMA {ns} TO {users}",
        f"CREATE OR REPLACE FUNCTION {fn}(v STRING) RETURNS STRING"
        f" COMMENT {sql_string(f'Stored mismatch values: visible to {inv} only (recon-studio M7)')}"
        f" RETURN CASE WHEN v IS NULL THEN NULL"
        f" WHEN is_account_group_member({sql_string(inv)}) THEN v"
        f" ELSE {sql_string(HIDDEN)} END",
    ]
    out += [
        f"ALTER TABLE {ns}.`recon_mismatch` ALTER COLUMN {c} SET MASK {fn}" for c in MASKED_COLUMNS
    ]
    return out


def revokes(securable: str, name: str, grants: list[dict], owner: str) -> list[str]:
    """REVOKE every direct grant on a securable except to its owner.

    `grants`: rows of SHOW GRANTS ON <securable> (principal, action_type, object_type),
    keeping only rows for this object (SHOW GRANTS also lists inherited ones).
    """
    out = []
    for g in grants:
        principal = g["principal"]
        if principal == owner:
            continue
        if g.get("object_type") and g["object_type"].upper() != securable.upper():
            continue  # inherited from the catalog: reported by catalog_exposure
        action = g["action_type"].replace("_", " ")
        if action == "OWN":
            continue
        out.append(f"REVOKE {action} ON {securable} {name} FROM {q(principal)}")
    return sorted(set(out))


def catalog_exposure(grants: list[dict], allowed: set[str]) -> list[str]:
    """Catalog-wide grants that give read access to every schema (Lakebridge included)."""
    found = {
        f"{g['principal']}: {g['action_type']}"
        for g in grants
        if g["action_type"].replace("_", " ").upper() in {r.replace("_", " ") for r in READS_ALL}
        and g["principal"] not in allowed
    }
    return sorted(found)
