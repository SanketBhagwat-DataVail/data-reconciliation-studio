"""Power BI / Fabric semantic-model connector (Phase 2a, PB2).

Reads a measure grid from a semantic model into memory through the Execute Queries
REST API. Nothing is written to a table.

Limits measured in PB0 (spike/FINDINGS.md, 2026-12-15): at most 100,000 rows and
1,000,000 values per query, and 15,728,640 bytes of data. Over a limit the service
answers HTTP 200 with the rows cut short and an error on the table, so every
response is checked for that error. 120 requests a minute per identity, then 429
with Retry-After 60. Service principals are not supported on models with RLS or SSO.

Requests go through a Transport: the Unity Catalog HTTP connection in production
(the access model decided in PB0), or direct OAuth for spikes and local tests.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

API = "https://api.powerbi.com/v1.0/myorg"
SCOPE = "https://analysis.windows.net/powerbi/api/.default"

MAX_ROWS_PER_QUERY = 100_000
MAX_VALUES_PER_QUERY = 1_000_000
MAX_RESPONSE_BYTES = 15 * 1024 * 1024
MAX_REQUESTS_PER_MINUTE = 120


class PowerBIError(RuntimeError):
    """A Power BI API or query error, with the service's message when there is one."""


class LimitExceeded(PowerBIError):
    """The service cut a response at one of its limits (rows, values or bytes)."""


LIMIT_CODES = ("DaxRowCountNotSupported", "DaxByteCountNotSupported")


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
    """Values of one dimension."""
    return f"EVALUATE\nVALUES({column_ref(dim.table, dim.column)})"


ROWS_ALIAS = "__rows"


def _grid_table(dimensions: Sequence[Dimension], measures: Sequence[Measure]) -> str:
    return build_grid_query(dimensions, measures).removeprefix("EVALUATE\n")


def build_count_query(dimensions: Sequence[Dimension], measures: Sequence[Measure]) -> str:
    """The number of rows the grid query returns."""
    return f'EVALUATE\nROW("{ROWS_ALIAS}", COUNTROWS({_grid_table(dimensions, measures)}))'


def build_slice_counts_query(dimensions: Sequence[Dimension], measures: Sequence[Measure]) -> str:
    """Grid rows per value of the first dimension, to plan the pages."""
    first = dimensions[0]
    return (
        f"EVALUATE\nGROUPBY({_grid_table(dimensions, measures)}, "
        f'{column_ref(first.table, first.column)}, "{ROWS_ALIAS}", COUNTX(CURRENTGROUP(), 1))'
    )


# --- Response parsing -------------------------------------------------------------------


def error_text(err: dict[str, Any]) -> str:
    """The service's own words from an error object: the details' messages (DAX errors
    carry them there), else its message. Highlight tags like <oii>…</oii> are dropped."""
    details = (err.get("pbi.error") or {}).get("details") or []
    msgs = [
        str((d.get("detail") or {}).get("value"))
        for d in details
        if isinstance(d, dict) and d.get("code") == "DetailsMessage"
    ]
    text = "; ".join(msgs) or err.get("message") or json.dumps(err)[:500]
    return re.sub(r"</?oii>", "", text)


def _raise_for_error(payload: dict[str, Any]) -> None:
    err = payload.get("error")
    if err:
        code = err.get("code", "")
        kind = LimitExceeded if code in LIMIT_CODES else PowerBIError
        raise kind(f"query failed: {code}: {error_text(err)}".strip())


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


def page_rows_limit(n_columns: int) -> int:
    """The most rows one query may return (PB0: the row cap is floor(1M / columns))."""
    return min(MAX_ROWS_PER_QUERY, MAX_VALUES_PER_QUERY // max(n_columns, 1))


def pack_slices(counts: Sequence[tuple[Any, int]], cap: int) -> list[list[Any]]:
    """Group the first dimension's values, in order, into pages of at most `cap` rows."""
    pages: list[list[Any]] = []
    current: list[Any] = []
    size = 0
    for value, n in counts:
        if n > cap:
            raise PowerBIError(
                f"one value of the first dimension ({value!r}) has {n:,} rows, more than"
                f" one query may return ({cap:,}); use a coarser grain"
            )
        if current and size + n > cap:
            pages.append(current)
            current, size = [], 0
        current.append(value)
        size += n
    if current:
        pages.append(current)
    return pages


_ISO_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?$")


def from_json_value(value: Any) -> Any:
    """A dimension value from a response, typed for DAX and Spark: dates and times
    arrive as ISO strings."""
    if isinstance(value, str) and _ISO_DATETIME.match(value):
        return dt.datetime.fromisoformat(value)
    return value


# --- Transport and client -----------------------------------------------------------


@dataclass(frozen=True)
class Response:
    status: int
    text: str
    retry_after: float | None = None


class Transport(Protocol):
    def send(self, method: str, path: str, body: dict[str, Any] | None) -> Response: ...


class UCConnectionTransport:
    """Calls the Power BI REST API through a Unity Catalog HTTP connection.

    The connection holds the service principal's credentials (OAuth M2M); whoever
    runs this needs USE CONNECTION on it. `http_request` returns no headers, so a
    429 waits the 60 seconds the service asks for (measured in PB0)."""

    def __init__(self, spark: Any, connection: str) -> None:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", connection):
            raise ValueError(f"invalid connection name: {connection!r}")
        self.spark = spark
        self.connection = connection

    def send(self, method: str, path: str, body: dict[str, Any] | None) -> Response:
        # http_request URL-encodes a "?" in the path, so the query string goes in `params`.
        path, _, query = path.partition("?")
        args: dict[str, Any] = {"method": method, "path": path}
        sql = f"SELECT http_request(conn => '{self.connection}', method => :method, path => :path"
        if query:
            sql += ", params => from_json(:params, 'map<string,string>')"
            args["params"] = json.dumps(dict(urllib.parse.parse_qsl(query)))
        if body is not None:
            sql += ", json => :body"
            args["body"] = json.dumps(body)
        try:
            row = self.spark.sql(sql + ") AS r", args=args).collect()[0]["r"]
        except Exception as e:  # noqa: BLE001
            # A non-2xx answer raises REMOTE_FUNCTION_HTTP_FAILED_ERROR instead of
            # returning the status (PB2); read the status and the service's body from it.
            return _failed_response(str(e))
        return response_from(int(row["status_code"]), row["text"] or "")


FAILED_PREFIX = "[REMOTE_FUNCTION_HTTP_FAILED_ERROR]"


def response_from(status: int, text: str) -> Response:
    """`http_request`'s answer as a Response. On a SQL warehouse a non-2xx answer comes
    back as a row whose text is the failure message (PB6), not as an exception (PB2,
    serverless jobs): read the status and the service's body from it either way."""
    if text.startswith(FAILED_PREFIX):
        return _failed_response(text)
    return Response(status, text)


def _failed_response(message: str) -> Response:
    m = re.search(r"failed with code (\d{3})", message)
    if not m:
        raise PowerBIError(f"http_request failed: {message[:800]}")
    start, end = message.find("{"), message.rfind("}")
    # The body sits inside a quoted SQL message, with its single quotes escaped (\').
    text = message[start : end + 1].replace("\\'", "'") if 0 <= start < end else message
    return Response(int(m.group(1)), text)


class OAuthTransport:
    """Direct client-credentials access (spikes and local tests)."""

    def __init__(
        self, tenant_id: str, client_id: str, client_secret: str, *, timeout: float = 120.0
    ) -> None:
        self._tenant_id = tenant_id
        self._client_id = client_id
        self._client_secret = client_secret
        self._timeout = timeout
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

    def send(self, method: str, path: str, body: dict[str, Any] | None) -> Response:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(API + path, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self._get_token()}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                return Response(resp.status, resp.read().decode())
        except urllib.error.HTTPError as e:
            retry = e.headers.get("Retry-After")
            return Response(
                e.code, e.read().decode(errors="replace"), float(retry) if retry else None
            )


@dataclass
class GridRead:
    """A grid read from a model, with what is needed to show how it was read."""

    rows: list[dict[str, Any]]
    queries: list[str] = field(default_factory=list)
    counted_rows: int | None = None
    pages: int = 0


class PowerBIClient:
    """The Power BI REST calls the connector needs, with retries and pacing.

    Pacing keeps one client under `per_minute` requests; the service's own limit is
    120 a minute per identity, shared by every run of the same service principal."""

    def __init__(
        self,
        transport: Transport,
        *,
        max_retries: int = 5,
        per_minute: int = 100,
        sleep: Any = time.sleep,
        clock: Any = time.monotonic,
    ) -> None:
        self.transport = transport
        self._max_retries = max_retries
        self._per_minute = per_minute
        self._sleep = sleep
        self._clock = clock
        self._sent: deque[float] = deque()
        self.requests = 0

    def _pace(self) -> None:
        now = self._clock()
        while self._sent and now - self._sent[0] >= 60:
            self._sent.popleft()
        if len(self._sent) >= self._per_minute:
            self._sleep(60 - (now - self._sent[0]))
            self._sent.popleft()
        self._sent.append(self._clock())

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        for attempt in range(self._max_retries + 1):
            self._pace()
            self.requests += 1
            resp = self.transport.send(method, path, body)
            if resp.status in (429, 503) and attempt < self._max_retries:
                default = 60.0 if resp.status == 429 else float(2**attempt)
                self._sleep(min(resp.retry_after or default, 60.0))
                continue
            if len(resp.text) > MAX_RESPONSE_BYTES + 1024 * 1024:
                # The service reports its 15 MB limit in the body; this stops runaway bodies.
                raise PowerBIError("response exceeded 15 MB; page the query")
            if resp.status >= 400:
                try:
                    _raise_for_error(json.loads(resp.text))
                except (ValueError, AttributeError):
                    pass
                raise PowerBIError(
                    f"{method} {path} failed with HTTP {resp.status}: {resp.text[:500]}"
                )
            return json.loads(resp.text) if resp.text else None
        raise PowerBIError(f"{method} {path}: retries exhausted (HTTP {resp.status})")

    # Discovery
    def list_workspaces(self) -> list[dict[str, Any]]:
        return self._request("GET", "/groups")["value"]

    def list_datasets(self, workspace_id: str) -> list[dict[str, Any]]:
        return self._request("GET", f"/groups/{workspace_id}/datasets")["value"]

    def refresh_history(self, workspace_id: str, dataset_id: str, top: int = 5) -> list[dict]:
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

    def _rows(self, ws: str, ds: str, dax: str, dims, measures, read: GridRead) -> list[dict]:
        read.queries.append(dax)
        return parse_grid_response(self.execute_query(ws, ds, dax), dims, measures)

    def read_grid(
        self,
        workspace_id: str,
        dataset_id: str,
        dimensions: Sequence[Dimension],
        measures: Sequence[Measure],
        *,
        page_rows: int | None = None,
    ) -> GridRead:
        """The whole grid, paged by the first dimension's values when it is larger than
        one query may return. The rows must add up to the grid's own row count, so a
        page that silently lost rows fails the read instead of the comparison."""
        cap = page_rows or page_rows_limit(len(dimensions) + len(measures))
        read = GridRead(rows=[])
        n = Measure(ROWS_ALIAS, ROWS_ALIAS)
        total_rows = self._rows(
            workspace_id, dataset_id, build_count_query(dimensions, measures), [], [n], read
        )
        read.counted_rows = int(total_rows[0][ROWS_ALIAS] or 0)

        pages: list[list[Any]] | None = None
        if dimensions and read.counted_rows > cap:
            counts = self._rows(
                workspace_id,
                dataset_id,
                build_slice_counts_query(dimensions, measures),
                dimensions[:1],
                [n],
                read,
            )
            first = dimensions[0].alias
            pages = pack_slices(
                [(from_json_value(r[first]), int(r[ROWS_ALIAS])) for r in counts], cap
            )

        if pages is None:
            dax = build_grid_query(dimensions, measures)
            read.rows = self._rows(workspace_id, dataset_id, dax, dimensions, measures, read)
            read.pages = 1
        else:
            queue = list(reversed(pages))
            while queue:
                values = queue.pop()
                dax = build_grid_query(dimensions, measures, dimensions[0], values)
                try:
                    rows = self._rows(workspace_id, dataset_id, dax, dimensions, measures, read)
                except LimitExceeded:
                    if len(values) == 1:  # wide text: over 15 MB in a single value
                        raise
                    half = len(values) // 2
                    queue += [values[half:], values[:half]]
                    continue
                read.rows += rows
                read.pages += 1

        if len(read.rows) != read.counted_rows:
            raise PowerBIError(
                f"read {len(read.rows):,} rows but the grid has {read.counted_rows:,};"
                " the model may have changed during the read"
            )
        return read


def last_refresh(history: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """The refresh the model's data comes from: the latest completed one. Also says
    whether a later refresh failed, so a stale model is visible in the evidence."""
    done = [h for h in history if h.get("status") == "Completed" and h.get("endTime")]
    if not done:
        return None
    latest = max(done, key=lambda h: h["endTime"])
    failed_after = any(
        h.get("status") == "Failed" and (h.get("startTime") or "") > latest["endTime"]
        for h in history
    )
    return {
        "end_time": latest["endTime"],
        "refresh_type": latest.get("refreshType"),
        "later_refresh_failed": failed_after,
    }


# --- Grid to DataFrame ----------------------------------------------------------------


def grid_columns(
    rows: Sequence[dict[str, Any]], dimensions: Sequence[Dimension], measures: Sequence[Measure]
) -> list[tuple[str, str]]:
    """(alias, Spark type) per column. Measures are doubles (the API sends JSON
    numbers); a dimension's type follows its values, text when they are mixed."""
    cols = []
    for d in dimensions:
        kinds = {_kind(from_json_value(r[d.alias])) for r in rows if r[d.alias] is not None}
        cols.append((d.alias, kinds.pop() if len(kinds) == 1 else "string"))
    cols += [(m.alias, "double") for m in measures]
    return cols


def _kind(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "bigint"
    if isinstance(value, float | Decimal):
        return "double"
    if isinstance(value, dt.datetime):
        return "timestamp_ntz"
    return "string"


def normalize_rows(
    rows: Sequence[dict[str, Any]], columns: Sequence[tuple[str, str]]
) -> list[tuple[Any, ...]]:
    def convert(value: Any, kind: str) -> Any:
        if value is None:
            return None
        if kind == "double":
            return float(value)
        if kind == "string":
            return value if isinstance(value, str) else json.dumps(value)
        return from_json_value(value)

    return [tuple(convert(r[alias], kind) for alias, kind in columns) for r in rows]


def to_dataframe(
    spark: Any,
    rows: Sequence[dict[str, Any]],
    dimensions: Sequence[Dimension],
    measures: Sequence[Measure],
) -> Any:
    """An in-memory DataFrame of the grid; nothing is written to a table."""
    columns = grid_columns(rows, dimensions, measures)
    schema = ", ".join(f"`{alias}` {kind}" for alias, kind in columns)
    return spark.createDataFrame(normalize_rows(rows, columns), schema)


# --- Connector ---------------------------------------------------------------------------


def _utc_now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


class PowerBIModelConnector:
    """Reads a measure grid from a Power BI model side (connectors/base.py contract)."""

    def __init__(self, client_factory: Any = None, page_rows: int | None = None) -> None:
        # client_factory(spark, connection) -> PowerBIClient; tests pass a fake.
        self._client_factory = client_factory or (
            lambda spark, conn: PowerBIClient(UCConnectionTransport(spark, conn))
        )
        self._page_rows = page_rows

    def read(self, spark: Any, side: Any, grain: Any) -> Any:
        from recon_engine.connectors.base import SideRead

        dims = [Dimension(c.table, c.column, c.alias) for c in grain.dimensions]
        measures = [Measure(m.expression, m.alias) for m in grain.measures]
        client = self._client_factory(spark, side.connection)
        ws, ds = side.workspace_id, side.dataset_id

        started = _utc_now()
        refresh = last_refresh(client.refresh_history(ws, ds))
        grid = client.read_grid(ws, ds, dims, measures, page_rows=self._page_rows)
        refresh_after = last_refresh(client.refresh_history(ws, ds))
        if (refresh or {}).get("end_time") != (refresh_after or {}).get("end_time"):
            raise PowerBIError("the model refreshed during the read; run the check again")

        evidence = {
            "connector": "powerbi",
            "connection": side.connection,
            "workspace_id": ws,
            "dataset_id": ds,
            "model_refresh": refresh,  # None: never refreshed, or DirectQuery
            "queries": grid.queries,
            "pages": grid.pages,
            "rows": len(grid.rows),
            "requests": client.requests,
            "started_at": started,
            "finished_at": _utc_now(),
        }
        return SideRead(to_dataframe(spark, grid.rows, dims, measures), evidence)
