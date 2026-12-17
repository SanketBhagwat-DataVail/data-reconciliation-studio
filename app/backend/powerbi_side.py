"""Power BI model sides in the wizard (PB4): pickers, model metadata, checks.

Every call goes out through the signed-in user's own warehouse session
(`http_request` on the Unity Catalog HTTP connection), so Unity Catalog checks the
user's USE CONNECTION before Power BI is reached. The connection holds the service
principal's credentials; they never pass through the app.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from recon_engine.connectors.base import grain_for
from recon_engine.connectors.powerbi import (
    Dimension,
    Measure,
    PowerBIClient,
    PowerBIError,
    Response,
    _failed_response,
    build_count_query,
    build_grid_query,
    page_rows_limit,
    response_from,
)
from recon_engine.measure_compare import MAX_GRID_ROWS, grid_sql
from recon_engine.models import PowerBIModelSide, ReconConfig

from .sql_error import SqlError
from .wizard import Issue

POWERBI_TYPE = "powerbi"  # connection_types key
_CONN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class WarehouseTransport:
    """The Power BI REST API through `http_request`, as the warehouse's caller."""

    def __init__(self, wh: Any, connection: str) -> None:
        if not _CONN.match(connection):
            raise ValueError(f"invalid connection name: {connection!r}")
        self.wh = wh
        self.connection = connection

    def send(self, method: str, path: str, body: dict[str, Any] | None) -> Response:
        import urllib.parse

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
            row = self.wh.query(sql + ") AS r", args)[0]["r"]
        except SqlError as e:
            if "REMOTE_FUNCTION_HTTP_FAILED_ERROR" in e.message:
                return _failed_response(e.message)
            raise
        return response_from(int(row["status_code"]), row.get("text") or "")


def client(wh: Any, connection: str) -> PowerBIClient:
    # No waiting on throttling inside a web request: say so and let the user retry.
    return PowerBIClient(WarehouseTransport(wh, connection), max_retries=0)


def plain_error(e: Exception) -> str:
    """A sentence for the wizard from a failed Power BI call."""
    msg = getattr(e, "message", None) or str(e)
    if "USE CONNECTION" in msg.upper() or "PERMISSION_DENIED" in msg:
        return "You can't use this connection. Ask a connection admin for access."
    if "HTTP 429" in msg or "code 429" in msg:
        return "Power BI is limiting requests right now. Try again in a minute."
    if "HTTP 401" in msg or "HTTP 403" in msg or "code 401" in msg or "code 403" in msg:
        return (
            "The connection's service principal can't open this in Power BI. Check that"
            " it is a member of the workspace and has Build permission on the model."
        )
    if "HTTP 404" in msg or "code 404" in msg:
        return "Power BI can't find this workspace or model, or the service principal can't see it."
    return f"Power BI call failed: {msg[:300]}"


# --- Pickers -------------------------------------------------------------------------------


def powerbi_connections(infos: list[dict], meta: dict[str, dict]) -> list[dict]:
    """Power BI connections the user can see in Unity Catalog, managed by the app (the
    app's record says Power BI) and not archived. USE CONNECTION is checked on use."""
    out = []
    for info in infos:
        name = info.get("name")
        m = meta.get(name) or {}
        if m.get("type") != POWERBI_TYPE or m.get("archived_at"):
            continue
        if (info.get("connection_type") or "").upper() != "HTTP":
            continue
        out.append({"connection": name, "comment": info.get("comment") or ""})
    return sorted(out, key=lambda c: c["connection"])


def workspaces(c: PowerBIClient) -> list[dict]:
    return sorted(
        ({"id": w["id"], "name": w.get("name") or w["id"]} for w in c.list_workspaces()),
        key=lambda w: w["name"].lower(),
    )


def models(c: PowerBIClient, workspace_id: str) -> list[dict]:
    return sorted(
        ({"id": d["id"], "name": d.get("name") or d["id"]} for d in c.list_datasets(workspace_id)),
        key=lambda d: d["name"].lower(),
    )


# --- Model metadata ------------------------------------------------------------------------

_TI_NAME = [
    (re.compile(r"\b(YTD|PYTD|year[ -]to[ -]date)\b", re.I), "year to date"),
    (re.compile(r"\b(QTD|quarter[ -]to[ -]date)\b", re.I), "quarter to date"),
    (re.compile(r"\b(MTD|month[ -]to[ -]date)\b", re.I), "month to date"),
    (re.compile(r"\b(PY|LY|prior year|previous year|last year|YoY)\b", re.I), "prior period"),
]
_TI_EXPR = [
    (re.compile(r"\b(TOTALYTD|DATESYTD)\s*\(", re.I), "year to date"),
    (re.compile(r"\b(TOTALQTD|DATESQTD)\s*\(", re.I), "quarter to date"),
    (re.compile(r"\b(TOTALMTD|DATESMTD)\s*\(", re.I), "month to date"),
    (
        re.compile(
            r"\b(SAMEPERIODLASTYEAR|PARALLELPERIOD|DATEADD|PREVIOUSYEAR|PREVIOUSQUARTER"
            r"|PREVIOUSMONTH|DATESINPERIOD)\s*\(",
            re.I,
        ),
        "prior period",
    ),
]


def time_intelligence(name: str, expression: str | None) -> str | None:
    """What kind of time calculation a measure looks like, from its DAX when the model
    shows it (it often doesn't to a service principal) or else from its name."""
    for pattern, kind in _TI_EXPR:
        if expression and pattern.search(expression):
            return kind
    for pattern, kind in _TI_NAME:
        if pattern.search(name):
            return kind
    return None


def _info(c: PowerBIClient, ws: str, ds: str, view: str) -> list[dict]:
    payload = c.execute_query(ws, ds, f"EVALUATE INFO.VIEW.{view}()")
    rows = payload["results"][0]["tables"][0].get("rows") or []
    return [{k.strip("[]"): v for k, v in r.items()} for r in rows]


@dataclass
class ModelMeta:
    tables: list[dict] = field(default_factory=list)
    measures: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"tables": self.tables, "measures": self.measures}

    def column(self, table: str, column: str) -> dict | None:
        for t in self.tables:
            if t["name"].lower() == table.lower():
                for col in t["columns"]:
                    if col["name"].lower() == column.lower():
                        return col
        return None

    def measure(self, name: str) -> dict | None:
        return next((m for m in self.measures if m["name"].lower() == name.lower()), None)


def model_meta(c: PowerBIClient, ws: str, ds: str) -> ModelMeta:
    """Tables with their columns, and measures, as a picker needs them. Row-number
    columns and private tables (automatic date tables) are left out."""
    tables = [
        t
        for t in _info(c, ws, ds, "TABLES")
        if not t.get("IsPrivate") and not t.get("ShowAsVariationOnly")
    ]
    columns = [col for col in _info(c, ws, ds, "COLUMNS") if col.get("Type") != "RowNumber"]
    meta = ModelMeta()
    for t in sorted(tables, key=lambda t: t["Name"].lower()):
        cols = [
            {"name": col["Name"], "type": col.get("DataType"), "hidden": bool(col.get("IsHidden"))}
            for col in columns
            if col.get("Table") == t["Name"]
        ]
        meta.tables.append(
            {
                "name": t["Name"],
                "hidden": bool(t.get("IsHidden")),
                "columns": sorted(cols, key=lambda x: x["name"].lower()),
            }
        )
    for m in _info(c, ws, ds, "MEASURES"):
        meta.measures.append(
            {
                "name": m["Name"],
                "table": m.get("Table"),
                "type": m.get("DataType"),
                "hidden": bool(m.get("IsHidden")),
                "format": m.get("FormatString"),
                "time_intelligence": time_intelligence(m["Name"], m.get("Expression")),
            }
        )
    meta.measures.sort(key=lambda m: m["name"].lower())
    return meta


# --- Checks (wizard validation) ------------------------------------------------------------


def _model_grid(config: ReconConfig, name: str) -> tuple[list[Dimension], list[Measure]]:
    grain = grain_for(config, name)
    return (
        [Dimension(d.table or "", d.column, d.alias) for d in grain.dimensions],
        [Measure(m.expression, m.alias) for m in grain.measures],
    )


def model_issues(
    wh: Any, config: ReconConfig, name: str, meta_cache: dict[str, dict]
) -> tuple[list[Issue], ModelMeta | None]:
    """A model side: the connection works for this user, the names exist in the model,
    one row comes back, and the grid fits the reading limits."""
    side: PowerBIModelSide = getattr(config, name)
    conn = meta_cache.get(side.connection) or {}
    if conn.get("type") != POWERBI_TYPE:
        return [Issue("error", f"{side.connection} isn't a Power BI connection.", name)], None
    if conn.get("archived_at"):
        return [Issue("error", f"The connection {side.connection} is archived.", name)], None
    c = client(wh, side.connection)
    try:
        meta = model_meta(c, side.workspace_id, side.dataset_id)
    except (PowerBIError, SqlError, KeyError, IndexError) as e:
        return [Issue("error", plain_error(e), name)], None

    issues: list[Issue] = []
    dims, measures = _model_grid(config, name)
    for d in dims:
        if meta.column(d.table, d.column) is None:
            issues.append(
                Issue("error", f"The model has no column {d.table}[{d.column}].", d.alias)
            )
    for m in measures:
        if meta.measure(m.name) is None:
            issues.append(Issue("error", f"The model has no measure [{m.name}].", m.alias))
    if issues:
        return issues, meta

    try:
        grid = build_grid_query(dims, measures).removeprefix("EVALUATE\n")
        c.execute_query(side.workspace_id, side.dataset_id, f"EVALUATE\nTOPN(1, {grid})")
        payload = c.execute_query(
            side.workspace_id, side.dataset_id, build_count_query(dims, measures)
        )
        rows = payload["results"][0]["tables"][0].get("rows") or [{}]
        n = int(next(iter(rows[0].values()), 0) or 0)
    except (PowerBIError, SqlError, KeyError, IndexError, ValueError) as e:
        return [Issue("error", f"The model can't answer this grid: {plain_error(e)}", name)], meta

    limit = page_rows_limit(len(dims) + len(measures))
    if n > MAX_GRID_ROWS:
        issues.append(
            Issue(
                "error",
                f"The model returns {n:,} rows at this grain, more than {MAX_GRID_ROWS:,}."
                " Choose fewer or coarser dimensions.",
                name,
            )
        )
    elif n > limit:
        pages = -(-n // limit)
        issues.append(
            Issue(
                "warning",
                f"The model returns {n:,} rows at this grain, over the {limit:,} one Power BI"
                f" query can return; the run reads it in about {pages} pages.",
                name,
            )
        )
    else:
        issues.append(Issue("info", f"The model returns {n:,} rows at this grain.", name))
    return issues, meta


def table_issues(wh: Any, config: ReconConfig, name: str) -> list[Issue]:
    """A table side: its grid query runs (one row), as the user."""
    side = getattr(config, name)
    grain = grain_for(config, name)
    sql = grid_sql(
        side.full_name,
        [(d.alias, d.column) for d in grain.dimensions],
        [(m.alias, m.expression) for m in grain.measures],
        None,
        getattr(config, f"{name}_filter"),
    )
    try:
        wh.query(sql + " LIMIT 1")
    except SqlError as e:
        why = f"{side.full_name} can't compute this grid: {e.message[:300]}"
        return [Issue("error", why, name)]
    return []


def time_issues(config: ReconConfig, metas: dict[str, ModelMeta | None]) -> list[Issue]:
    """Warn when one side's measure is a time calculation (YTD, prior year...) and the
    other's isn't the same kind: such pairs differ on every row."""
    mc = config.measure_check
    issues = []
    for m in mc.measures:
        kinds = {}
        for name in ("source", "target"):
            # A table side's measure is a plain aggregate (sum, count...): no time logic.
            meta = metas.get(name)
            found = meta.measure(getattr(m, name)) if meta is not None else None
            kinds[name] = found["time_intelligence"] if found else None
        if kinds["source"] != kinds["target"]:
            kind = kinds["source"] or kinds["target"]
            issues.append(
                Issue(
                    "warning",
                    f"One side of {m.alias} looks like a {kind} calculation and the other"
                    " doesn't. They will differ on most rows; compare it with a measure that"
                    " has the same time logic, or compare the base measure instead.",
                    m.alias,
                )
            )
    return issues


ROUTING = {
    "engine": "measure_grid",
    "reasons": [
        "measure checks read both grids in place (the model through its connection) and"
        " compare them in the runner"
    ],
}
