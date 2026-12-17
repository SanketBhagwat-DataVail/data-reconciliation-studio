"""Which compared tables can the signed-in user read?

A definition (and its runs) is shown only when the user can SELECT both of its tables,
and use the connection of each Power BI side.
We test the real privilege with a zero-row query as the user, because metadata APIs
also answer for BROWSE-only users, who must not see result values.

Fail closed: an unexpected error hides the definition but is not cached.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# Error classes that mean "this user cannot read this table".
NO_ACCESS = (
    "TABLE_OR_VIEW_NOT_FOUND",
    "SCHEMA_NOT_FOUND",
    "CATALOG_NOT_FOUND",
    "INSUFFICIENT_PERMISSIONS",
    "PERMISSION_DENIED",
    "UNAUTHORIZED_ACCESS",
)


def quote_table(full_name: str) -> str:
    parts = full_name.split(".")
    if len(parts) != 3 or not all(_IDENT.match(p) for p in parts):
        raise ValueError(f"not a three-part table name: {full_name!r}")
    return ".".join(f"`{p}`" for p in parts)


def probe_sql(full_name: str) -> str:
    return f"SELECT 1 FROM {quote_table(full_name)} WHERE 1 = 0"


CONNECTION_PREFIX = "connection:"


def connection_probe_sql(connection: str) -> str:
    """One cheap Power BI call through the connection: Unity Catalog refuses it unless
    the user holds USE CONNECTION, and it fails if the service principal lost access."""
    if not _IDENT.match(connection):
        raise ValueError(f"not a connection name: {connection!r}")
    return (
        f"SELECT http_request(conn => '{connection}', method => 'GET', path => '/groups',"
        " params => map('$top', '1')).status_code AS s"
    )


def probe_for(name: str) -> str:
    """The probe for an entry of `tables_to_check`: a table, or `connection:<name>`."""
    if name.startswith(CONNECTION_PREFIX):
        return connection_probe_sql(name.removeprefix(CONNECTION_PREFIX))
    return probe_sql(name)


def is_no_access(message: str) -> bool:
    return any(code in message for code in NO_ACCESS)


def is_results_denied(message: str, catalog: str, schema: str) -> bool:
    """The user lacks access to the results schema itself (not to a compared table)."""
    if not is_no_access(message):
        return False
    flat = re.sub(r"[`'\"]", "", message).lower()
    return f"{catalog}.{schema}".lower() in flat


class AccessCache:
    """Per-user, per-table readability with a TTL."""

    def __init__(self, ttl_s: int, clock: Callable[[], float] = time.monotonic):
        self.ttl_s = ttl_s
        self.clock = clock
        self._data: dict[tuple[str, str], tuple[bool, float]] = {}
        self._lock = threading.Lock()

    def get(self, user: str, table: str) -> bool | None:
        with self._lock:
            hit = self._data.get((user, table.lower()))
        if hit and hit[1] > self.clock():
            return hit[0]
        return None

    def put(self, user: str, table: str, readable: bool) -> None:
        with self._lock:
            self._data[(user, table.lower())] = (readable, self.clock() + self.ttl_s)


def readable_tables(
    user: str,
    tables: Iterable[str],
    probe: Callable[[str], None],
    cache: AccessCache,
    warnings: list[str],
) -> set[str]:
    """Return the subset of `tables` the user can read. `probe` raises on failure."""
    wanted = sorted({t.lower() for t in tables})
    result = {t for t in wanted if cache.get(user, t)}
    todo = [t for t in wanted if cache.get(user, t) is None]

    def check(table: str) -> tuple[str, bool | None, str | None]:
        try:
            probe(table)
            return table, True, None
        except Exception as e:  # noqa: BLE001 - classify any failure
            msg = getattr(e, "message", None) or str(e)
            return table, (False if is_no_access(msg) else None), msg

    if todo:
        with ThreadPoolExecutor(max_workers=min(8, len(todo))) as pool:
            for table, ok, msg in pool.map(check, todo):
                if ok is None:
                    warnings.append(f"could not check access to {table}: {msg[:200]}")
                    continue
                cache.put(user, table, ok)
                if ok:
                    result.add(table)
    return result
