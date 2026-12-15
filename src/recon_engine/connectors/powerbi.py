"""Power BI / Fabric semantic-model connector (PB0 spike version).

Pure parts (DAX generation, response parsing, paging) are unit-tested offline.
The HTTP client uses only the standard library so it runs unchanged on serverless.

Documented limits of the Execute Queries REST API (Microsoft Learn, read 2026-12-14):
100,000 rows or 1,000,000 values per query, 15 MB per response, 120 requests per
minute per user, one query per call, DAX only (no INFO functions, no DMVs), and
service principals are NOT supported on models with RLS or SSO enabled.
"""

from __future__ import annotations

import datetime as dt
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

API = "https://api.powerbi.com/v1.0/myorg"
SCOPE = "https://analysis.windows.net/powerbi/api/.default"

MAX_ROWS_PER_QUERY = 100_000
MAX_VALUES_PER_QUERY = 1_000_000
MAX_RESPONSE_BYTES = 15 * 1024 * 1024
MAX_REQUESTS_PER_MINUTE = 120


class PowerBIError(RuntimeError):
    """A Power BI API or query error, with the service's message when there is one."""


@dataclass(frozen=True)
class Dimension:
    table: str
    column: str
    alias: str


@dataclass(frozen=True)
class Measure:
    name: str  # measure name in the model, without brackets
    alias: str


# --- DAX generation -------------------------------------------------------------------


def _check_name(value: str, what: str) -> str:
    if not value or not value.strip():
        raise ValueError(f"{what} is empty")
    if any(ch in value for ch in "\r\n\t\x00"):
        raise ValueError(f"{what} contains control characters: {value!r}")
    return value


def table_ref(table: str) -> str:
    """'Table Name' with embedded quotes doubled."""
    return "'" + _check_name(table, "table name").replace("'", "''") + "'"


def bracket(name: str, what: str = "name") -> str:
    """[Name] with embedded closing brackets doubled."""
    return "[" + _check_name(name, what).replace("]", "]]") + "]"


def column_ref(table: str, column: str) -> str:
    return table_ref(table) + bracket(column, "column name")


def string_literal(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def dax_literal(value: Any) -> str:
    """A DAX literal for a paging-slice value. Raises for types we don't page on."""
    if value is None:
        return "BLANK()"
    if isinstance(value, bool):
        return "TRUE()" if value else "FALSE()"
    if isinstance(value, int | Decimal):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, dt.datetime):
        return (
            f"DATE({value.year},{value.month},{value.day})"
            f"+TIME({value.hour},{value.minute},{value.second})"
        )
    if isinstance(value, dt.date):
        return f"DATE({value.year},{value.month},{value.day})"
    if isinstance(value, str):
        return string_literal(value)
    raise TypeError(f"cannot page on a value of type {type(value).__name__}")


def build_grid_query(
    dimensions: Sequence[Dimension],
    measures: Sequence[Measure],
    slice_on: Dimension | None = None,
    slice_values: Iterable[Any] | None = None,
) -> str:
    """EVALUATE SUMMARIZECOLUMNS over the grain, with no business filters.

    `slice_on`/`slice_values` restrict the query to a subset of one dimension's
    values. That is paging only, so large grids stay under the API limits.
    """
    if not measures:
        raise ValueError("at least one measure is required")
    aliases = [d.alias for d in dimensions] + [m.alias for m in measures]
    if len(set(aliases)) != len(aliases):
        raise ValueError(f"aliases must be unique: {aliases}")

    args = [column_ref(d.table, d.column) for d in dimensions]
    if slice_on is not None:
        values = list(slice_values or [])
        if not values:
            raise ValueError("slice_values is empty")
        literals = ", ".join(dax_literal(v) for v in values)
        args.append(f"TREATAS({{{literals}}}, {column_ref(slice_on.table, slice_on.column)})")
    for m in measures:
        args.append(f"{string_literal(m.alias)}, {bracket(m.name, 'measure name')}")
    body = ",\n    ".join(args)
    return f"EVALUATE\nSUMMARIZECOLUMNS(\n    {body}\n)"


def build_distinct_values_query(dim: Dimension) -> str:
    """Values of one dimension, used to plan paging slices."""
    return f"EVALUATE\nVALUES({column_ref(dim.table, dim.column)})"


# --- Response parsing -------------------------------------------------------------------


def _raise_for_error(payload: dict[str, Any]) -> None:
    err = payload.get("error")
    if err:
        detail = err.get("pbi.error", {}).get("details") or err.get("message") or err
        raise PowerBIError(f"query failed: {err.get('code', '')} {detail}".strip())


def parse_grid_response(
    payload: dict[str, Any],
    dimensions: Sequence[Dimension],
    measures: Sequence[Measure],
) -> list[dict[str, Any]]:
    """Rows from an executeQueries response, keyed by alias.

    Dimension columns come back as `Table[Column]`, measures as `[alias]`.
    A value missing from a row is BLANK and is returned as None.
    """
    _raise_for_error(payload)
    results = payload.get("results") or []
    if len(results) != 1:
        raise PowerBIError(f"expected one result, got {len(results)}")
    _raise_for_error(results[0])
    tables = results[0].get("tables") or []
    if len(tables) != 1:
        raise PowerBIError(f"expected one table, got {len(tables)}")
    _raise_for_error(tables[0])

    keymap: dict[str, str] = {}
    for d in dimensions:
        keymap[f"{d.table}[{d.column}]"] = d.alias
    for m in measures:
        keymap[f"[{m.alias}]"] = m.alias

    out = []
    for raw in tables[0].get("rows") or []:
        unknown = set(raw) - set(keymap)
        if unknown:
            raise PowerBIError(f"unexpected columns in response: {sorted(unknown)}")
        row = {alias: None for alias in keymap.values()}
        for key, value in raw.items():
            row[keymap[key]] = value
        out.append(row)
    return out


def check_grid_limits(n_rows: int, n_columns: int) -> None:
    """Fail when a response hit a documented cap, so a truncated grid is never compared."""
    if n_rows >= MAX_ROWS_PER_QUERY or n_rows * n_columns >= MAX_VALUES_PER_QUERY:
        raise PowerBIError(
            f"result reached the Execute Queries limit ({n_rows} rows x {n_columns} columns); "
            "page the query or use a coarser grain"
        )


def plan_slices(values: Sequence[Any], est_rows_per_value: int, n_columns: int) -> list[list[Any]]:
    """Group one dimension's values into slices that each stay under the API limits.

    Uses half the documented limits as headroom, because the estimate is rough.
    """
    if est_rows_per_value <= 0:
        raise ValueError("est_rows_per_value must be positive")
    row_budget = min(MAX_ROWS_PER_QUERY, MAX_VALUES_PER_QUERY // max(n_columns, 1)) // 2
    per_slice = row_budget // est_rows_per_value
    if per_slice < 1:
        raise PowerBIError(
            "a single slice value is estimated to exceed the query limit; use a coarser grain"
        )
    return [list(values[i : i + per_slice]) for i in range(0, len(values), per_slice)]


# --- HTTP client --------------------------------------------------------------------------


class PowerBIClient:
    """Client-credentials (service principal) access to the Power BI REST API."""

    def __init__(
        self,
        tenant_id: str,
        client_id: str,
        client_secret: str,
        *,
        timeout: float = 120.0,
        max_retries: int = 5,
    ) -> None:
        self._tenant_id = tenant_id
        self._client_id = client_id
        self._client_secret = client_secret
        self._timeout = timeout
        self._max_retries = max_retries
        self._token: str | None = None
        self._token_expiry = 0.0

    def _get_token(self) -> str:
        if self._token and time.time() < self._token_expiry - 60:
            return self._token
        url = f"https://login.microsoftonline.com/{self._tenant_id}/oauth2/v2.0/token"
        form = urllib.parse.urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "scope": SCOPE,
            }
        ).encode()
        req = urllib.request.Request(url, data=form, method="POST")
        with urllib.request.urlopen(req, timeout=self._timeout) as resp:
            body = json.load(resp)
        self._token = body["access_token"]
        self._token_expiry = time.time() + int(body.get("expires_in", 3600))
        return self._token

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        for attempt in range(self._max_retries + 1):
            req = urllib.request.Request(API + path, data=data, method=method)
            req.add_header("Authorization", f"Bearer {self._get_token()}")
            if data is not None:
                req.add_header("Content-Type", "application/json")
            try:
                with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                    raw = resp.read()
                    # The service enforces 15 MB on the data and reports it in the body
                    # (DaxByteCountNotSupported, PB0); this guard only stops runaway bodies.
                    if len(raw) > MAX_RESPONSE_BYTES + 1024 * 1024:
                        raise PowerBIError("response exceeded 15 MB; page the query")
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                if e.code in (429, 503) and attempt < self._max_retries:
                    wait = float(e.headers.get("Retry-After") or 2**attempt)
                    time.sleep(min(wait, 60))
                    continue
                text = e.read().decode(errors="replace")
                try:
                    _raise_for_error(json.loads(text))
                except (ValueError, AttributeError):
                    pass
                raise PowerBIError(
                    f"{method} {path} failed with HTTP {e.code}: {text[:500]}"
                ) from e
        raise PowerBIError(f"{method} {path}: retries exhausted")

    # Discovery
    def list_workspaces(self) -> list[dict[str, Any]]:
        return self._request("GET", "/groups")["value"]

    def list_datasets(self, workspace_id: str) -> list[dict[str, Any]]:
        return self._request("GET", f"/groups/{workspace_id}/datasets")["value"]

    def refresh_history(self, workspace_id: str, dataset_id: str, top: int = 1) -> list[dict]:
        path = f"/groups/{workspace_id}/datasets/{dataset_id}/refreshes?$top={top}"
        return self._request("GET", path)["value"]

    # Queries
    def execute_query(self, workspace_id: str, dataset_id: str, dax: str) -> dict[str, Any]:
        body = {
            "queries": [{"query": dax}],
            "serializerSettings": {"includeNulls": True},
        }
        return self._request(
            "POST", f"/groups/{workspace_id}/datasets/{dataset_id}/executeQueries", body
        )

    def fetch_grid(
        self,
        workspace_id: str,
        dataset_id: str,
        dimensions: Sequence[Dimension],
        measures: Sequence[Measure],
    ) -> tuple[list[dict[str, Any]], str]:
        """One unpaged grid query. Returns rows and the DAX that produced them."""
        dax = build_grid_query(dimensions, measures)
        rows = parse_grid_response(
            self.execute_query(workspace_id, dataset_id, dax), dimensions, measures
        )
        check_grid_limits(len(rows), len(dimensions) + len(measures))
        return rows, dax
