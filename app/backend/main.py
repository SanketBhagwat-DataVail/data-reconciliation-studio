"""Data Reconciliation Studio API (FastAPI) and static frontend.

Identity: on Databricks Apps every data read uses the signed-in user's forwarded token,
so Unity Catalog decides what they see. The app's own identity is used for Lakebase
(app state) and for the Jobs API (starting, watching and scheduling runner runs, after
the user's own access is checked; see runner_jobs). A request without a user token is
refused when deployed.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import DatabricksError
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from recon_engine import verdicts as vd
from recon_engine.governance import HIDDEN

from . import checks_sql as sqlc
from . import investigate as inv
from . import migrations as mg
from . import runner_jobs as rj
from .access import AccessCache, is_results_denied, probe_for, quote_table, readable_tables
from .runs import VersionIndex, attach, connections_of, runs_query, side_label, tables_to_check
from .settings import APP_ROOT, Settings, load
from .store import Store, TokenSource, make_pool
from .warehouse import SqlError, Warehouse
from .wizard import (
    Issue,
    blocks_data_checks,
    free_name,
    has_errors,
    key_candidates,
    match_columns,
    parse_config,
    plan_issues,
    routing_issues,
    unmatched_source,
)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("recon_app")

DEPLOYED = bool(os.environ.get("DATABRICKS_APP_NAME"))

CHECK_ORDER = [
    "row_count",
    "schema",
    "duplicate_keys",
    "aggregate",
    "missing_in",
    "rows_mismatched",
    "column",
]


def normalize_config(text: str) -> tuple[str, str]:
    """Validate a config; return its canonical JSON and the hash runs record."""
    from recon_engine.models import ReconConfig

    config = ReconConfig.from_json(text)
    return config.to_json(), config.content_hash()


class JobRuns:
    """Recent and active runner job runs (as the app), shared by all users for a few seconds."""

    def __init__(self, client: WorkspaceClient, job_id: int | None, ttl_s: float = 5.0):
        self.client = client
        self.job_id = job_id
        self.ttl_s = ttl_s
        self._at = -1e9
        self._runs: list[dict] = []
        self._lock = threading.Lock()

    def _list(self, **query) -> list[dict]:
        resp = self.client.api_client.do(
            "GET", "/api/2.2/jobs/runs/list", query={"job_id": self.job_id, "limit": 25, **query}
        )
        return [rj.job_run_out(r) for r in resp.get("runs", [])]

    def all(self) -> list[dict]:
        if self.job_id is None:
            return []
        with self._lock:
            if time.monotonic() - self._at > self.ttl_s:
                runs = {r["run_id"]: r for r in self._list()}
                runs.update({r["run_id"]: r for r in self._list(active_only="true")})
                self._runs = list(runs.values())
                self._at = time.monotonic()
            return self._runs

    def invalidate(self) -> None:
        with self._lock:
            self._at = -1e9

    def of(self, definition_id: str) -> list[dict]:
        return [r for r in self.all() if r["definition_id"] == definition_id]


@dataclass
class State:
    settings: Settings
    store: Store
    access: AccessCache
    app_client: WorkspaceClient
    job_runs: JobRuns


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = load()
    app_client = WorkspaceClient()
    token = TokenSource(
        lambda: (
            app_client.postgres.generate_database_credential(
                endpoint=settings.lakebase_endpoint
            ).token
        )
    )
    pool = make_pool(
        {
            "host": os.environ["PGHOST"],
            "port": int(os.environ.get("PGPORT", "5432")),
            "dbname": os.environ["PGDATABASE"],
            "user": os.environ["PGUSER"],
        },
        token,
    )
    pool.open(wait=True, timeout=60)
    store = Store(pool)
    store.migrate()
    store.seed(settings.seed_dir, normalize_config)
    app.state.s = State(
        settings,
        store,
        AccessCache(settings.access_ttl_s),
        app_client,
        JobRuns(app_client, settings.runner_job_id),
    )
    try:
        yield
    finally:
        pool.close()


app = FastAPI(title="Data Reconciliation Studio", lifespan=lifespan)


@app.exception_handler(SqlError)
async def sql_error(request: Request, e: SqlError) -> JSONResponse:
    log.warning("warehouse error: %s", e.message)
    st: Settings = request.app.state.s.settings
    if is_results_denied(e.message, st.results_catalog, st.results_schema):
        return JSONResponse(
            {
                "detail": "You don't have access to reconciliation results"
                f" ({st.results_catalog}.{st.results_schema}). Ask an administrator to add"
                f" you to the {st.users_group} group."
            },
            status_code=403,
        )
    return JSONResponse({"detail": f"SQL warehouse error: {e.message[:500]}"}, status_code=502)


@app.exception_handler(DatabricksError)
async def jobs_error(_: Request, e: DatabricksError) -> JSONResponse:
    log.warning("Databricks API error: %s", e)
    return JSONResponse({"detail": f"Jobs API error: {str(e)[:500]}"}, status_code=502)


@dataclass
class UserCtx:
    user: str
    wh: Warehouse
    s: State


def user_ctx(request: Request) -> UserCtx:
    s: State = request.app.state.s
    token = request.headers.get("x-forwarded-access-token")
    if token:
        client = WorkspaceClient(host=s.app_client.config.host, token=token, auth_type="pat")
        user = request.headers.get("x-forwarded-email") or request.headers.get(
            "x-forwarded-preferred-username"
        )
        if not user:
            user = client.current_user.me().user_name
    elif not DEPLOYED:
        # Local development: your CLI profile stands in for the signed-in user.
        client = WorkspaceClient()
        user = client.current_user.me().user_name
    else:
        raise HTTPException(401, "user authorization token missing")
    return UserCtx(user, Warehouse(client, s.settings.warehouse_id), s)


User = Annotated[UserCtx, Depends(user_ctx)]


def visible(ctx: UserCtx, warnings: list[str], archived: bool = False) -> list[dict]:
    """Definitions whose tables the user can read."""
    defs = ctx.s.store.list_definitions(archived)
    tables = {t for d in defs for t in tables_to_check(d["config"])}
    ok = readable_tables(
        ctx.user, tables, lambda t: ctx.wh.query(probe_for(t)), ctx.s.access, warnings
    )
    return [d for d in defs if set(tables_to_check(d["config"])) <= ok]


def load_runs(ctx: UserCtx, defs: list[dict]) -> tuple[VersionIndex, list[dict]]:
    index = VersionIndex(ctx.s.store.versions())
    ids = {d["definition_id"] for d in defs}
    if not ids:
        return index, []
    sql, params = runs_query(ctx.s.settings.results_table, index, ids)
    runs = attach(ctx.wh.query(sql, params), index)
    return index, [r for r in runs if r["definition_id"] in ids]


def _system(ref: dict) -> str:
    return "powerbi" if ref.get("kind") == "powerbi_model" else ref.get("system", "databricks")


def placement(ctx: UserCtx) -> dict[str, dict]:
    """The migration item of each reconciliation that belongs to a migration."""
    return {i["definition_id"]: i for i in ctx.s.store.migration_items() if i["definition_id"]}


def definition_out(d: dict, places: dict[str, dict]) -> dict:
    c = d["config"]
    place = places.get(d["definition_id"]) or {}
    return {
        "definition_id": d["definition_id"],
        "name": d["name"],
        "title": place.get("title") or mg.title_of(d["name"]),
        "migration_id": place.get("migration_id"),
        "migration_name": place.get("migration_name"),
        "description": d["description"],
        "created_by": d["created_by"],
        "created_at": d["created_at"].isoformat(),
        "version": d["version"],
        "version_created_at": d["version_created_at"].isoformat(),
        "config_version_id": d["config_version_id"],
        "source_table": side_label(c["source"]),
        "source_system": _system(c["source"]),
        "target_table": side_label(c["target"]),
        "target_system": _system(c["target"]),
        "kind": "measure" if c.get("measure_check") else "rows",
        "engine": "measure_grid" if c.get("measure_check") else c.get("engine", "auto"),
        "join_keys": c.get("join_keys", []),
    }


@app.get("/api/me")
def me(ctx: User) -> dict:
    return {"user": ctx.user}


# ---------- connections (Phase 1b, C2) ----------
# Every change runs as the signed-in admin; Unity Catalog checks their privileges.


def _connection_admin(ctx: UserCtx) -> None:
    from .connections import is_connection_admin

    me = ctx.wh.client.current_user.me()
    groups = [g.display for g in (me.groups or []) if g.display]
    if not is_connection_admin(groups, ctx.s.settings.connection_admins_group):
        raise HTTPException(
            403,
            "The Connections screen is for workspace admins and members of"
            f" {ctx.s.settings.connection_admins_group}.",
        )


class ConnectionIn(BaseModel):
    type: str | None = None  # on create
    name: str | None = None  # on create
    values: dict


def _plain(e: Exception, action: str, secrets: list[str], owner: str | None = None):
    from .connections import plain_error

    p = plain_error(e, action, secrets, owner)
    return HTTPException(p.status, p.message)


@app.get("/api/connections/access")
def connections_access(ctx: User) -> dict:
    try:
        _connection_admin(ctx)
        return {"admin": True}
    except HTTPException:
        return {"admin": False}


@app.get("/api/connections")
def list_connections(ctx: User, archived: bool = False) -> dict:
    from .connections import merge

    _connection_admin(ctx)
    infos = [c.as_dict() for c in ctx.wh.client.connections.list()]
    return {"items": merge(infos, ctx.s.store.connection_meta(), archived)}


def _connection_info(ctx: UserCtx, name: str) -> dict:
    from databricks.sdk.errors import NotFound

    try:
        return ctx.wh.client.connections.get(name).as_dict()
    except NotFound as e:
        raise HTTPException(404, f"No connection named {name}") from e


@app.get("/api/connections/{name}")
def get_connection(name: str, ctx: User) -> dict:
    from databricks.sdk.errors import NotFound

    from .connections import merge

    _connection_admin(ctx)
    view = merge([_connection_info(ctx, name)], ctx.s.store.connection_meta(), True)[0]
    if view["type"] == "sqlserver":
        try:
            cat = ctx.wh.client.catalogs.get(name)
            view["values"]["database"] = (cat.options or {}).get("database", "")
            view["catalog"] = cat.name
        except NotFound:
            view["catalog"] = None
    return view


@app.post("/api/connections")
def create_connection(body: ConnectionIn, ctx: User) -> dict:
    from databricks.sdk.service.catalog import ConnectionType as UcType

    from . import connection_types as ct
    from .connections import audit_values, secrets_of

    _connection_admin(ctx)
    try:
        ctype = ct.get_type(body.type or "")
        name = ct.check_name(body.name or "")
        clean = ct.validate(ctype, body.values)
    except ct.FormErrors as e:
        raise HTTPException(400, {"message": "Check the form.", "errors": e.errors}) from e
    secrets = secrets_of(ctype, clean)
    req = ct.create_request(ctype, name, clean)
    details = {"type": ctype.key, "values": audit_values(ctype, clean)}
    ws = ctx.wh.client
    try:
        ws.connections.create(
            name=name,
            connection_type=UcType(req["connection_type"]),
            options=req["options"],
            comment=req["comment"],
        )
    except DatabricksError as e:
        err = _plain(e, "add", secrets)
        ctx.s.store.record(
            ctx.user, "connection.refused", "connection", name, {**details, "reason": err.detail}
        )
        raise err from e
    if ctype.foreign_catalog:
        cat = ct.catalog_request(ctype, name, clean)
        try:
            ws.catalogs.create(
                name=cat["name"],
                connection_name=cat["connection_name"],
                options=cat["options"],
                comment=cat["comment"],
            )
        except DatabricksError as e:
            # No half-made objects: remove the connection again.
            try:
                ws.connections.delete(name)
            except DatabricksError:
                log.warning("could not remove connection %s after a catalog failure", name)
            err = _plain(e, "add", secrets)
            ctx.s.store.record(
                ctx.user,
                "connection.refused",
                "connection",
                name,
                {**details, "reason": err.detail},
            )
            raise err from e
    ctx.s.store.connection_changed(name, ctype.key, ctx.user, "connection.create", details)
    return get_connection(name, ctx)


@app.put("/api/connections/{name}")
def update_connection(name: str, body: ConnectionIn, ctx: User) -> dict:
    """Edit, including rotating a secret: Unity Catalog needs the secrets with every
    change, so the form always carries them."""
    from . import connection_types as ct
    from .connections import audit_values, secrets_of

    _connection_admin(ctx)
    info = _connection_info(ctx, name)
    ctype = ct.type_of(info)
    if ctype is None:
        raise HTTPException(
            400, "This connection isn't managed by the app; change it in Catalog Explorer."
        )
    try:
        clean = ct.validate(ctype, body.values)
    except ct.FormErrors as e:
        raise HTTPException(400, {"message": "Check the form.", "errors": e.errors}) from e
    secrets = secrets_of(ctype, clean)
    details = {"type": ctype.key, "values": audit_values(ctype, clean)}
    ws = ctx.wh.client
    try:
        ws.connections.update(name, options=ct.uc_options(ctype, clean))
        if ctype.foreign_catalog:
            cat = ws.catalogs.get(name)
            if (cat.options or {}).get("database") != clean["database"]:
                ws.catalogs.update(name, options={"database": clean["database"]})
    except DatabricksError as e:
        err = _plain(e, "change", secrets, info.get("owner"))
        ctx.s.store.record(
            ctx.user, "connection.refused", "connection", name, {**details, "reason": err.detail}
        )
        raise err from e
    ctx.s.store.connection_changed(name, ctype.key, ctx.user, "connection.update", details)
    return get_connection(name, ctx)


@app.post("/api/connections/{name}/archive")
def archive_connection(name: str, ctx: User, restore: bool = False) -> dict:
    """Archived connections leave the wizard's list (C4); the UC connection and its
    grants stay, so existing checks keep running until they are changed."""
    _connection_admin(ctx)
    _connection_info(ctx, name)
    action = "connection.restore" if restore else "connection.archive"
    ctx.s.store.connection_changed(name, None, ctx.user, action, {}, archived=not restore)
    return get_connection(name, ctx)


@app.post("/api/connections/{name}/test")
def test_connection(name: str, ctx: User) -> dict:
    """Run the type's probe as the signed-in admin (C3), keep the result, audit it."""
    from . import connection_test
    from . import connection_types as ct

    _connection_admin(ctx)
    view = get_connection(name, ctx)
    ctype = ct.type_of(_connection_info(ctx, name))
    if ctype is None:
        raise HTTPException(
            400, "This connection isn't managed by the app, so the app can't test it."
        )
    if ctype.foreign_catalog and not view.get("catalog"):
        result = connection_test.TestResult(
            False, "The connection has no catalog. Save it again to create one."
        )
    else:
        result = connection_test.run(ctype.key, name, view["values"], ctx.wh.query)
    ctx.s.store.connection_tested(
        name, ctype.key, ctx.user, result.ok, result.message, result.to_dict()
    )
    return result.to_dict()


# ---------- who can use a connection (C4) ----------


def _connection_access(ctx: UserCtx, name: str) -> tuple[dict, object, bool]:
    from . import connection_types as ct

    _connection_admin(ctx)
    info = _connection_info(ctx, name)
    ctype = ct.type_of(info)
    if ctype is None:
        raise HTTPException(
            400, "This connection isn't managed by the app; manage its access in Catalog Explorer."
        )
    has_catalog = False
    if ctype.foreign_catalog:
        from databricks.sdk.errors import NotFound

        try:
            ctx.wh.client.catalogs.get(name)
            has_catalog = True
        except NotFound:
            pass
    return info, ctype, has_catalog


@app.get("/api/connections/{name}/access")
def get_connection_access(name: str, ctx: User) -> dict:
    from .connection_access import access_rows, grants_from_show, show_statements

    info, ctype, has_catalog = _connection_access(ctx, name)
    show_conn, show_cat = show_statements(name, has_catalog)
    try:
        conn = grants_from_show(ctx.wh.query(show_conn), "CONNECTION")
        cat = grants_from_show(ctx.wh.query(show_cat), "CATALOG") if show_cat else None
    except SqlError as e:
        raise _plain(e, "read the access of", [], info.get("owner")) from e
    return {
        "owner": info.get("owner"),
        "catalog": name if has_catalog else None,
        "items": access_rows(conn, cat, info.get("owner")),
    }


class AccessIn(BaseModel):
    principal: str
    grant: bool = True  # false: revoke


@app.post("/api/connections/{name}/access")
def change_connection_access(name: str, body: AccessIn, ctx: User) -> dict:
    """Grant or revoke "can compare" (connection_access) as the signed-in admin."""
    from .connection_access import change_statements, check_principal

    info, ctype, has_catalog = _connection_access(ctx, name)
    try:
        principal = check_principal(body.principal)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    statements = change_statements(name, principal, body.grant, has_catalog)
    action = "connection.grant" if body.grant else "connection.revoke"
    details = {"principal": principal, "catalog": name if has_catalog else None}
    done = 0
    try:
        for sql in statements:
            ctx.wh.query(sql)
            done += 1
    except SqlError as e:
        if done and body.grant:
            # All or nothing: take the connection grant back.
            try:
                ctx.wh.query(change_statements(name, principal, False, False)[0])
            except SqlError:
                log.warning("could not undo USE CONNECTION for %s on %s", principal, name)
        err = _plain(e, "change the access of", [], info.get("owner"))
        low = str(e).lower()
        if "principal" in low and ("not" in low or "exist" in low):
            err = HTTPException(
                400, f"There's no user, group or service principal named {principal}."
            )
        ctx.s.store.record(
            ctx.user, f"{action}.refused", "connection", name, {**details, "reason": err.detail}
        )
        raise err from e
    ctx.s.store.record(ctx.user, action, "connection", name, details)
    return get_connection_access(name, ctx)


@app.get("/api/connection-types")
def connection_types(ctx: User) -> list[dict]:
    """The connection types the Connections screen can create (C1 registry): form fields,
    the test each runs, and how each appears in the wizard. No values, no secrets."""
    from backend.connection_types import TYPES

    return [t.schema() for t in TYPES.values()]


@app.get("/api/definitions")
def list_definitions(ctx: User, archived: bool = False) -> dict:
    warnings: list[str] = []
    defs = visible(ctx, warnings, archived)
    places = placement(ctx)
    index, runs = load_runs(ctx, defs)
    job_runs = job_runs_or_warn(ctx, warnings)
    schedules = ctx.s.store.schedules()
    out = []
    for d in defs:
        mine = history(
            [r for r in runs if r["definition_id"] == d["definition_id"]],
            [j for j in job_runs if j["definition_id"] == d["definition_id"]],
            index,
        )
        out.append(
            {
                **definition_out(d, places),
                "run_count": len(mine),
                "latest_run": mine[0] if mine else None,
                "active_runs": sum(r["active"] for r in mine),
                "schedule": schedules.get(d["definition_id"]),
            }
        )
    return {"definitions": out, "warnings": warnings}


def job_runs_or_warn(ctx: UserCtx, warnings: list[str]) -> list[dict]:
    """Runner job runs; the page still loads (without live status) if the Jobs API fails."""
    try:
        return ctx.s.job_runs.all()
    except DatabricksError as e:
        log.warning("listing runner runs failed: %s", e)
        warnings.append("Live run status is unavailable right now; finished runs are shown.")
        return []


def history(summaries: list[dict], job_runs: list[dict], index: VersionIndex) -> list[dict]:
    version_of = {k: v.version for k, v in index.by_id.items()}
    return rj.merge_runs(summaries, job_runs, version_of)


@app.get("/api/definitions/{definition_id}")
def get_definition(definition_id: str, ctx: User) -> dict:
    warnings: list[str] = []
    defs = [d for d in visible(ctx, warnings) if d["definition_id"] == definition_id]
    if not defs:
        raise HTTPException(404, "definition not found")
    index, runs = load_runs(ctx, defs)
    job_runs = [j for j in job_runs_or_warn(ctx, warnings) if j["definition_id"] == definition_id]
    return {
        "definition": {**definition_out(defs[0], placement(ctx)), "config": defs[0]["config"]},
        "versions": ctx.s.store.versions_of(definition_id),
        "runs": history(runs, job_runs, index),
        "schedule": ctx.s.store.schedule_of(definition_id),
        "can_run": ctx.s.settings.runner_job_id is not None,
        "warnings": warnings,
    }


def check_sort_key(name: str) -> tuple[int, str]:
    for i, prefix in enumerate(CHECK_ORDER):
        if name.startswith(prefix):
            return i, name
    return len(CHECK_ORDER), name


def parse_json(text: str | None):
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


def visible_run(ctx: UserCtx, run_id: str, warnings: list[str]):
    """(run summary, version ref, definition), or 404 if missing or not readable."""
    table = ctx.s.settings.results_table
    rows = ctx.wh.query(
        f"SELECT * FROM {table('recon_run_summary')} WHERE run_id = :run_id",
        {"run_id": run_id},
    )
    if not rows:
        raise HTTPException(404, "run not found")
    run = rows[0]
    ref = VersionIndex(ctx.s.store.versions()).resolve(run)
    defs = [d for d in visible(ctx, warnings) if ref and d["definition_id"] == ref.definition_id]
    if not defs:
        # Same answer as a missing run: do not reveal runs on tables the user can't read.
        raise HTTPException(404, "run not found")
    return run, ref, defs[0]


@app.post("/api/definitions/{definition_id}/archive")
def archive_definition(definition_id: str, ctx: User, restore: bool = False) -> dict:
    """Hide a reconciliation from every list, or show it again. Its runs are kept."""
    if not any(d["definition_id"] == definition_id for d in visible(ctx, [], archived=restore)):
        raise HTTPException(404, "definition not found")
    schedule = ctx.s.store.schedule_of(definition_id)
    if not restore and schedule and not schedule["paused"]:
        raise HTTPException(409, "It still runs on a schedule. Pause or remove the schedule first.")
    ctx.s.store.archive_definition(definition_id, not restore, ctx.user)
    return {"definition_id": definition_id, "archived": not restore}


@app.get("/api/runs")
def list_runs(ctx: User, limit: int = 200) -> dict:
    """Recent runs of every reconciliation the user can see, newest first."""
    warnings: list[str] = []
    defs = {d["definition_id"]: d for d in visible(ctx, warnings)}
    index, runs = load_runs(ctx, list(defs.values()))
    job_runs = job_runs_or_warn(ctx, warnings)
    places = placement(ctx)
    out = []
    for def_id, d in defs.items():
        info = definition_out(d, places)
        shown = {k: info[k] for k in ("title", "name", "kind", "migration_id", "migration_name")}
        mine = _history_of(def_id, runs, job_runs, index)
        out += [{**r, **shown, "definition_id": def_id} for r in mine]
    # A run without a start time is still waiting, so it is the newest.
    out.sort(key=lambda r: r.get("started_at") or "9", reverse=True)
    out = out[: max(1, min(limit, 500))]
    by = ctx.s.store.submitters([str(r["run_id"]) for r in out if not r["requested_by"]])
    for r in out:
        r["requested_by"] = r["requested_by"] or by.get(str(r["run_id"]))
    return {"runs": out, "warnings": warnings}


def _history_of(
    definition_id: str, runs: list[dict], job_runs: list[dict], index: VersionIndex
) -> list[dict]:
    return history(
        [r for r in runs if r["definition_id"] == definition_id],
        [j for j in job_runs if j["definition_id"] == definition_id],
        index,
    )


# ---------- migrations ----------


def _latest_checks(ctx: UserCtx, runs: list[dict]) -> dict[str, list[dict]]:
    """Check results of these runs, by run id, each with its verdict."""
    ids = {str(r["run_id"]): r for r in runs if r.get("has_results")}
    if not ids:
        return {}
    params = {f"r{i}": run_id for i, run_id in enumerate(ids)}
    rows = ctx.wh.query(
        f"SELECT * FROM {ctx.s.settings.results_table('recon_check_result')}"
        f" WHERE run_id IN ({', '.join(':' + p for p in params)})",
        params,
    )
    by_run: dict[str, list[dict]] = {}
    for c in rows:
        c["details"] = parse_json(c["details"])
        by_run.setdefault(str(c.pop("run_id")), []).append(c)
    return {
        run_id: sorted(
            vd.apply(checks, ids[run_id].get("engine"), ids[run_id].get("detail_complete")),
            key=lambda c: check_sort_key(c["check_name"]),
        )
        for run_id, checks in by_run.items()
    }


def load_migrations(ctx: UserCtx, warnings: list[str], only: str | None = None) -> list[dict]:
    """Migrations with their items and progress, as this user may see them.

    An item shows only if the user can read its tables; the rest are counted in
    `hidden_items`. A migration where the user sees nothing is left out, unless it is
    theirs or still empty.
    """
    metas = [m for m in ctx.s.store.migrations() if only in (None, m["migration_id"])]
    if not metas:
        return []
    wanted = {m["migration_id"] for m in metas}
    items = [i for i in ctx.s.store.migration_items() if i["migration_id"] in wanted]
    places = {i["definition_id"]: i for i in items if i["definition_id"]}
    defs = {d["definition_id"]: d for d in visible(ctx, warnings) if d["definition_id"] in places}
    index, runs = load_runs(ctx, list(defs.values()))
    job_runs = job_runs_or_warn(ctx, warnings) if defs else []
    schedules = ctx.s.store.schedules()

    unlinked = {t for i in items if not i["definition_id"] for t in _item_tables(i)}
    # A pair whose hidden reconciliation reads a Power BI model isn't a table to probe.
    unlinked = {t for t in unlinked if _is_table(t)}
    readable = readable_tables(
        ctx.user, unlinked, lambda t: ctx.wh.query(probe_for(t)), ctx.s.access, warnings
    )
    histories = {k: _history_of(k, runs, job_runs, index) for k in defs}
    states = {k: mg.item_state(h, defs[k]["version"]) for k, h in histories.items()}
    checks = _latest_checks(ctx, [s["last"] for s in states.values() if s["last"]])

    out = []
    for m in metas:
        mine = [i for i in items if i["migration_id"] == m["migration_id"]]
        shown = []
        for i in mine:
            def_id = i["definition_id"]
            if def_id in defs:
                state = states[def_id]
                last = checks.get(str((state["last"] or {}).get("run_id")), [])
                info = definition_out(defs[def_id], places)
                shown.append(_item_out(i, info, state, last, schedules.get(def_id)))
            elif not def_id and {t.lower() for t in _item_tables(i)} <= readable:
                shown.append(_item_out(i, None, mg.item_state([], None), [], None))
        if mine and not shown and m["created_by"] != ctx.user:
            continue
        out.append(
            {
                **m,
                "items": shown,
                "hidden_items": len(mine) - len(shown),
                "summary": mg.summary(shown),
                "trend": mg.trend(
                    [histories.get(i["definition_id"], []) for i in shown], datetime.now(UTC)
                ),
            }
        )
    return out


def _item_tables(i: dict) -> tuple[str, str]:
    return i["source_table"], i["target_table"]


def _is_table(name: str) -> bool:
    try:
        quote_table(name)
    except ValueError:
        return False
    return True


_RUN_KEYS = (
    "run_id",
    "status",
    "started_at",
    "ended_at",
    "source_rows",
    "target_rows",
    "source_version",
    "target_version",
    "version",
    "has_results",
    "error_message",
)
_CHECK_KEYS = (
    "check_name",
    "passed",
    "observed",
    "limit_value",
    "unit",
    "details",
    "verdict",
    "verdict_note",
)


def _item_out(
    i: dict, d: dict | None, state: dict, checks: list[dict], schedule: dict | None
) -> dict:
    last = state["last"]
    return {
        "item_id": i["item_id"],
        "title": i["title"],
        "area": i["area"],
        "source_table": d["source_table"] if d else i["source_table"],
        "target_table": d["target_table"] if d else i["target_table"],
        "source_system": d["source_system"] if d else None,
        "target_system": d["target_system"] if d else None,
        "definition_id": d["definition_id"] if d else None,
        "name": d["name"] if d else None,
        "kind": d["kind"] if d else "rows",
        "join_keys": d["join_keys"] if d else [],
        "bucket": state["bucket"],
        "outdated": state["outdated"],
        "running": state["running"],
        "scheduled": bool(schedule and not schedule["paused"]),
        "last_run": {k: last.get(k) for k in _RUN_KEYS} if last else None,
        "rows": mg.row_stats(checks),
        "checks_total": len(checks),
        "issues": [
            {k: c.get(k) for k in _CHECK_KEYS}
            for c in checks
            if c["verdict"] in (vd.FAILED, vd.NOT_COMPARED)
        ],
        "limits": mg.limits_of(checks),
    }


class _Trimmed(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)


class MigrationIn(_Trimmed):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    source_label: str = Field(min_length=1, max_length=120)
    target_label: str = Field(min_length=1, max_length=120)


class ItemEdit(_Trimmed):
    title: str = Field(min_length=1, max_length=120)
    area: str = Field(default="", max_length=80)
    definition_id: str | None = None


class ItemIn(ItemEdit):
    source_table: str = ""
    target_table: str = ""


class ItemsIn(BaseModel):
    items: list[ItemIn] = Field(min_length=1, max_length=500)


def one_migration(ctx: UserCtx, migration_id: str, warnings: list[str]) -> dict:
    found = load_migrations(ctx, warnings, migration_id)
    if not found:
        raise HTTPException(404, "migration not found")
    return found[0]


def _check_migration_name(ctx: UserCtx, name: str, migration_id: str | None) -> None:
    for m in ctx.s.store.migrations():
        if m["name"].lower() == name.lower() and m["migration_id"] != migration_id:
            raise HTTPException(409, f"A migration named {m['name']} already exists.")


def _linkable(ctx: UserCtx, ids: list[str], items: list[dict]) -> dict[str, dict]:
    """The visible definitions behind these ids, none of them already in a migration."""
    defs = {d["definition_id"]: d for d in visible(ctx, [])}
    taken = {i["definition_id"]: i for i in items if i["definition_id"]}
    if len(set(ids)) != len(ids):
        raise HTTPException(400, "The same reconciliation is listed twice.")
    for i in ids:
        if i not in defs:
            raise HTTPException(404, "definition not found")
        if i in taken:
            raise HTTPException(409, f"{defs[i]['name']} already belongs to a migration.")
    return defs


@app.get("/api/migrations")
def list_migrations(ctx: User) -> dict:
    warnings: list[str] = []
    return {"migrations": load_migrations(ctx, warnings), "warnings": warnings}


@app.post("/api/migrations", status_code=201)
def create_migration(body: MigrationIn, ctx: User) -> dict:
    _check_migration_name(ctx, body.name, None)
    return {"migration_id": ctx.s.store.save_migration(None, body.model_dump(), ctx.user)}


@app.get("/api/migrations/{migration_id}")
def get_migration(migration_id: str, ctx: User) -> dict:
    warnings: list[str] = []
    return {"migration": one_migration(ctx, migration_id, warnings), "warnings": warnings}


@app.put("/api/migrations/{migration_id}")
def update_migration(migration_id: str, body: MigrationIn, ctx: User) -> dict:
    one_migration(ctx, migration_id, [])
    _check_migration_name(ctx, body.name, migration_id)
    ctx.s.store.save_migration(migration_id, body.model_dump(), ctx.user)
    return {"migration_id": migration_id}


@app.post("/api/migrations/{migration_id}/archive")
def archive_migration(migration_id: str, ctx: User) -> dict:
    """Hide a migration. Its reconciliations and their runs are kept."""
    if one_migration(ctx, migration_id, [])["hidden_items"]:
        raise HTTPException(403, "It has tables you can't read, so you can't remove it.")
    ctx.s.store.archive_migration(migration_id, ctx.user)
    return {"migration_id": migration_id, "archived": True}


@app.post("/api/migrations/{migration_id}/items", status_code=201)
def add_migration_items(migration_id: str, body: ItemsIn, ctx: User) -> dict:
    """Put tables in scope: existing reconciliations, or table pairs without one yet."""
    one_migration(ctx, migration_id, [])
    existing = ctx.s.store.migration_items()
    ids = [i.definition_id for i in body.items if i.definition_id]
    defs = _linkable(ctx, ids, existing) if ids else {}
    pairs = {
        tuple(t.lower() for t in _item_tables(i))
        for i in existing
        if i["migration_id"] == migration_id and not i["definition_id"]
    }
    rows = []
    for i in body.items:
        row = i.model_dump()
        if i.definition_id:
            c = defs[i.definition_id]["config"]
            row["source_table"] = side_label(c["source"])
            row["target_table"] = side_label(c["target"])
        else:
            for t in _item_tables(row):
                _bad_ident(lambda t=t: quote_table(t))
            pair = tuple(t.lower() for t in _item_tables(row))
            if pair in pairs:
                raise HTTPException(409, f"{row['target_table']} is already in this migration.")
            pairs.add(pair)
        rows.append(row)
    ctx.s.store.add_items(migration_id, rows, ctx.user)
    return {"added": len(rows)}


def _item(ctx: UserCtx, migration_id: str, item_id: str) -> dict:
    m = one_migration(ctx, migration_id, [])
    if not any(i["item_id"] == item_id for i in m["items"]):
        raise HTTPException(404, "table not found in this migration")
    return next(i for i in ctx.s.store.migration_items() if i["item_id"] == item_id)


@app.put("/api/migrations/{migration_id}/items/{item_id}")
def update_migration_item(migration_id: str, item_id: str, body: ItemEdit, ctx: User) -> dict:
    """Rename or regroup a table, or link the reconciliation that was set up for it."""
    item = _item(ctx, migration_id, item_id)
    def_id = item["definition_id"]
    if body.definition_id and body.definition_id != def_id:
        d = _linkable(ctx, [body.definition_id], ctx.s.store.migration_items())[body.definition_id]
        sides = tuple(side_label(d["config"][s]).lower() for s in ("source", "target"))
        if sides != tuple(t.lower() for t in _item_tables(item)):
            raise HTTPException(409, f"{d['name']} compares other tables.")
        def_id = body.definition_id
    changed = {"title": body.title, "area": body.area, "definition_id": def_id}
    ctx.s.store.update_item({**item, **changed}, ctx.user)
    return {"item_id": item_id}


@app.delete("/api/migrations/{migration_id}/items/{item_id}")
def remove_migration_item(migration_id: str, item_id: str, ctx: User) -> dict:
    """Take a table out of scope. Its reconciliation and runs are kept."""
    ctx.s.store.remove_item(_item(ctx, migration_id, item_id), ctx.user)
    return {"item_id": item_id, "removed": True}


@app.get("/api/runs/{run_id}")
def get_run(run_id: str, ctx: User) -> dict:
    table = ctx.s.settings.results_table
    warnings: list[str] = []
    run, ref, definition = visible_run(ctx, run_id, warnings)

    checks = ctx.wh.query(
        # SELECT *: the verdict columns only exist once the runner or recon-setup added them.
        f"SELECT * FROM {table('recon_check_result')} WHERE run_id = :run_id",
        {"run_id": run_id},
    )
    for c in checks:
        c.pop("run_id", None)
        c.pop("written_at", None)
        c["details"] = parse_json(c["details"])
    # Runs from before verdicts existed get theirs derived the same way the runner does.
    checks = vd.apply(checks, run.get("engine"), run.get("detail_complete"))
    checks.sort(key=lambda c: check_sort_key(c["check_name"]))
    if run.get("status") in (vd.PASSED, vd.FAILED) and checks:
        run["status"] = vd.run_verdict([c["verdict"] for c in checks])

    mismatches = ctx.wh.query(
        f"SELECT mismatch_type, column_name, count(*) AS rows,"
        f" bool_or(is_sampled) AS sampled"
        f" FROM {table('recon_mismatch')} WHERE run_id = :run_id"
        f" GROUP BY mismatch_type, column_name ORDER BY rows DESC",
        {"run_id": run_id},
    )
    run["config"] = parse_json(run.pop("config_json", None))
    run["evidence"] = parse_json(run.get("evidence"))
    config = run["config"] if isinstance(run["config"], dict) else {}
    groups = inv.groups(mismatches, checks)
    complete = inv.overall_complete(run.get("detail_complete"), groups)
    job = next(
        (j for j in job_runs_or_warn(ctx, warnings) if j["run_id"] == str(run["run_id"])), None
    )
    status, message = rj.display_status(run["status"], job)
    run.update(
        compared=vd.compared_line(run, run["config"]),
        status=status,
        error_message=run.get("error_message") or message,
        active=bool(job and job["active"]),
        requested_by=job["requested_by"] if job else None,
        trigger=job["trigger"] if job else None,
    )
    if not run["requested_by"]:
        # The Jobs API only lists recent runs; the app's own record covers runs started from it.
        rid = str(run["run_id"])
        run["requested_by"] = ctx.s.store.submitters([rid]).get(rid)
    return {
        "run": {**run, "definition_id": ref.definition_id, "version": ref.version},
        "definition": definition_out(definition, placement(ctx)),
        "measure": _measure_out(config, run),
        "checks": checks,
        "differences": {
            "groups": groups,
            "note": inv.detail_note(
                run.get("engine"),
                complete,
                None if config.get("full_detail") else config.get("mismatch_sample_cap", 10_000),
            ),
            "complete": complete,
            "masked_columns": config.get("masked_columns", []),
            "hidden_value": HIDDEN,
            "investigators_group": ctx.s.settings.investigators_group,
        },
        "warnings": warnings,
    }


def _measure_out(config: dict, run: dict) -> dict | None:
    """A measure check's grain and measures, with each side named, for the run page."""
    mc = config.get("measure_check")
    if not mc:
        return None
    return {
        "layer": "consumption",
        "source": vd.side_name(config.get("source"), run.get("source_table")),
        "target": vd.side_name(config.get("target"), run.get("target_table")),
        "dimensions": [d["alias"] for d in mc.get("dimensions") or []],
        "measures": [
            {
                "alias": m["alias"],
                "source": m["source"],
                "target": m["target"],
                "abs_tol": m.get("abs_tol", 0),
                "rel_tol": m.get("rel_tol", 0),
            }
            for m in mc.get("measures") or []
        ],
        "blank_equals_zero": mc.get("blank_equals_zero", True),
    }


def _is_measure_run(run: dict) -> bool:
    return run.get("engine") == inv.MEASURE_ENGINE


def _filters(mismatch_type: str | None, column: str | None, key: str | None):
    try:
        return inv.where_clause(mismatch_type or None, column or None, key)
    except inv.FilterError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/runs/{run_id}/differences")
def run_differences(
    run_id: str,
    ctx: User,
    type: str | None = None,
    column: str | None = None,
    key: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> dict:
    """Stored differences of a run, filtered and paged."""
    if not (1 <= limit <= inv.PAGE_MAX) or offset < 0:
        raise HTTPException(400, f"limit must be 1-{inv.PAGE_MAX}, offset at least 0")
    visible_run(ctx, run_id, [])
    where, params = _filters(type, column, key)
    rows = ctx.wh.query(
        inv.page_sql(ctx.s.settings.results_table("recon_mismatch"), where, limit, offset),
        {"run_id": run_id, **params},
    )
    # Stored differences hold data values (masked or hidden as the user's grants say):
    # who looked at which, with what filter, is recorded (PB6).
    ctx.s.store.record(
        ctx.user,
        "run.differences",
        "run",
        str(run_id),
        {"type": type, "column": column, "key": key, "offset": offset, "rows": len(rows)},
    )
    total = rows[0]["total"] if rows else None
    if total is None and offset == 0:
        total = 0
    return {
        "rows": inv.with_difference([{k: v for k, v in r.items() if k != "total"} for r in rows]),
        "total": total,
        "offset": offset,
        "limit": limit,
    }


@app.get("/api/runs/{run_id}/differences.csv")
def export_differences(
    run_id: str,
    ctx: User,
    type: str | None = None,
    column: str | None = None,
    key: str | None = None,
):
    """The filtered stored differences as CSV (values as stored: masked columns hashed)."""
    run, _, _ = visible_run(ctx, run_id, [])
    where, params = _filters(type, column, key)
    table = ctx.s.settings.results_table("recon_mismatch")
    args = {"run_id": run_id, **params}

    def page(offset: int) -> list[dict]:
        return ctx.wh.query(inv.page_sql(table, where, inv.EXPORT_PAGE, offset), args)

    first = page(0)  # before the response starts, so errors still return a status
    total = first[0]["total"] if first else 0
    exported = min(total, inv.EXPORT_MAX)

    def pages():
        yield first
        for offset in range(inv.EXPORT_PAGE, exported, inv.EXPORT_PAGE):
            yield page(offset)[: exported - offset]

    ctx.s.store.record(
        ctx.user,
        "run.export",
        "run",
        str(run_id),
        {"type": type, "column": column, "key": key, "rows": exported, "total": total},
    )
    name = f"recon-run-{run_id}-differences.csv"
    return StreamingResponse(
        inv.csv_chunks(str(run_id), pages(), measure=_is_measure_run(run)),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "X-Rows-Total": str(total),
            "X-Rows-Exported": str(exported),
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/runs/{run_id}/hotspots")
def run_hotspots(
    run_id: str,
    ctx: User,
    type: str | None = None,
    column: str | None = None,
    key: str | None = None,
) -> dict:
    """Measure checks: per dimension, the values with the most differing cells."""
    run, _, _ = visible_run(ctx, run_id, [])
    if not _is_measure_run(run):
        raise HTTPException(400, "hotspots by dimension are for measure checks")
    where, params = _filters(type, column, key)
    rows = ctx.wh.query(
        inv.hotspots_sql(ctx.s.settings.results_table("recon_mismatch"), where),
        {"run_id": run_id, **params},
    )
    ctx.s.store.record(
        ctx.user,
        "run.differences",
        "run",
        str(run_id),
        {"view": "hotspots", "type": type, "column": column, "rows": len(rows)},
    )
    return {"dimensions": inv.hotspot_groups(rows)}


@app.get("/api/runs/{run_id}/evidence.csv")
def export_evidence(run_id: str, ctx: User):
    """How each side was read (queries, identities, refresh, versions, times), as CSV."""
    run, _, _ = visible_run(ctx, run_id, [])
    evidence = parse_json(run.get("evidence"))
    if not isinstance(evidence, dict):
        raise HTTPException(404, "this run has no evidence recorded")
    ctx.s.store.record(ctx.user, "run.export", "run", str(run_id), {"what": "evidence"})
    return StreamingResponse(
        iter([inv.evidence_csv(str(run_id), evidence)]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="recon-run-{run_id}-evidence.csv"',
            "Cache-Control": "no-store",
        },
    )


# ---------- configuration wizard (M4) ----------


def _user_catalogs(ctx: UserCtx) -> list[dict]:
    """Catalogs the user holds a privilege on, with their kind (foreign or not), read
    from the REST answer as is: the SDK drops `securable_kind`."""
    out: list[dict] = []
    query: dict = {"include_browse": "false"}
    while True:
        resp = ctx.wh.client.api_client.do("GET", "/api/2.1/unity-catalog/catalogs", query=query)
        out += resp.get("catalogs") or []
        if not resp.get("next_page_token"):
            return out
        query["page_token"] = resp["next_page_token"]


@app.get("/api/uc/catalogs")
def uc_catalogs(ctx: User) -> dict:
    """Catalogs of Databricks tables. Foreign catalogs are picked through their
    connection (`/api/wizard/sources`), so a config says where a table lives."""
    from .connection_access import databricks_catalogs

    return {"items": databricks_catalogs(_user_catalogs(ctx))}


@app.get("/api/wizard/sources")
def wizard_sources(ctx: User) -> dict:
    """Connections the user can pick source tables from (C4)."""
    from .connection_access import wizard_sources as sources

    return {"items": sources(_user_catalogs(ctx), ctx.s.store.connection_meta())}


@app.get("/api/uc/schemas")
def uc_schemas(catalog: str, ctx: User) -> dict:
    from .connection_test import SYSTEM_SCHEMAS

    items = _bad_ident(lambda: sqlc.list_schemas(ctx.wh, catalog))
    foreign = {c["name"] for c in _user_catalogs(ctx) if c.get("catalog_type") == "FOREIGN_CATALOG"}
    if catalog in foreign:  # SQL Server's own schemas (sys, db_owner, ...) hold no data
        items = [s for s in items if s.lower() not in SYSTEM_SCHEMAS]
    return {"items": items}


@app.get("/api/uc/tables")
def uc_tables(catalog: str, schema: str, ctx: User) -> dict:
    return {"items": _bad_ident(lambda: sqlc.list_tables(ctx.wh, catalog, schema))}


# ---------- Power BI model sides (PB4) ----------

_GUID = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")


def _pbi(ctx: UserCtx, connection: str, *ids: str):
    """A Power BI client on a managed, active Power BI connection, as the user."""
    from . import powerbi_side as pbs

    if any(not _GUID.match(i) for i in ids):
        raise HTTPException(400, "not a Power BI id")
    m = ctx.s.store.connection_meta().get(connection) or {}
    if m.get("type") != pbs.POWERBI_TYPE or m.get("archived_at"):
        raise HTTPException(404, f"No active Power BI connection named {connection}")
    try:
        return pbs.client(ctx.wh, connection)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


def _audit_use(ctx: UserCtx, connection: str, what: str, **ids: str) -> None:
    """Power BI reached through a connection by the app, as this user (PB6)."""
    ctx.s.store.record(ctx.user, "connection.use", "connection", connection, {"what": what, **ids})


def _pbi_call(fn):
    from recon_engine.connectors.powerbi import PowerBIError

    from . import powerbi_side as pbs

    try:
        return fn()
    except (PowerBIError, SqlError, KeyError, IndexError) as e:
        msg = pbs.plain_error(e)
        raise HTTPException(403 if "can't use this connection" in msg else 502, msg) from e


@app.get("/api/powerbi/connections")
def powerbi_connections(ctx: User) -> dict:
    """Power BI connections for the wizard. Using one still needs USE CONNECTION."""
    from . import powerbi_side as pbs

    infos = [c.as_dict() for c in ctx.wh.client.connections.list()]
    return {"items": pbs.powerbi_connections(infos, ctx.s.store.connection_meta())}


@app.get("/api/powerbi/{connection}/workspaces")
def powerbi_workspaces(connection: str, ctx: User) -> dict:
    from . import powerbi_side as pbs

    c = _pbi(ctx, connection)
    _audit_use(ctx, connection, "list workspaces")
    return {"items": _pbi_call(lambda: pbs.workspaces(c))}


@app.get("/api/powerbi/{connection}/workspaces/{workspace_id}/models")
def powerbi_models(connection: str, workspace_id: str, ctx: User) -> dict:
    from . import powerbi_side as pbs

    c = _pbi(ctx, connection, workspace_id)
    _audit_use(ctx, connection, "list models", workspace_id=workspace_id)
    return {"items": _pbi_call(lambda: pbs.models(c, workspace_id))}


@app.get("/api/powerbi/{connection}/workspaces/{workspace_id}/models/{dataset_id}/meta")
def powerbi_model_meta(connection: str, workspace_id: str, dataset_id: str, ctx: User) -> dict:
    """Tables, columns and measures of a model, read through INFO.VIEW functions."""
    from . import powerbi_side as pbs

    c = _pbi(ctx, connection, workspace_id, dataset_id)
    _audit_use(
        ctx, connection, "read model metadata", workspace_id=workspace_id, dataset_id=dataset_id
    )
    return _pbi_call(lambda: pbs.model_meta(c, workspace_id, dataset_id).as_dict())


def _bad_ident(fn):
    try:
        return fn()
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


def _describe(ctx: UserCtx, full_name: str) -> dict[str, str]:
    try:
        return sqlc.describe(ctx.wh, full_name)
    except sqlc.TableUnreadable as e:
        raise HTTPException(404, f"{full_name} doesn't exist or you can't read it") from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/uc/columns")
def uc_columns(table: str, ctx: User) -> dict:
    """Columns and types of one table, as the user (the measure wizard's table side)."""
    return {"items": [{"name": k, "type": v} for k, v in _describe(ctx, table).items()]}


class SuggestIn(BaseModel):
    source_table: str
    target_table: str
    target_filter: str | None = None
    profile: bool = True
    pairs: bool = False  # look for a two-column key when no single column is unique
    name_base: str | None = None  # the name wanted; default: the target table's name


@app.post("/api/wizard/suggest")
def wizard_suggest(body: SuggestIn, ctx: User) -> dict:
    """Columns of both tables, matched by name, with key candidates and their uniqueness."""
    source = _describe(ctx, body.source_table)
    target = _describe(ctx, body.target_table)
    rows = match_columns(source, target)
    candidates = key_candidates(rows)
    profile = None
    if body.profile and candidates:
        from recon_engine.models import check_expression

        where = check_expression(body.target_filter) if body.target_filter else None
        profile = sqlc.profile_keys(ctx.wh, body.target_table, candidates, where)
    pair = None
    if body.pairs and profile and not any(c["unique"] for c in profile["columns"]):
        pair = sqlc.unique_pair(ctx.wh, body.target_table, candidates)
    # The name wanted, or the next free one: hidden reconciliations keep theirs.
    base = body.name_base or body.target_table.split(".")[-1].strip("`")
    name = free_name(base, ctx.s.store.names_starting(base))
    return {
        "source_columns": [{"name": k, "type": v} for k, v in source.items()],
        "target_columns": [{"name": k, "type": v} for k, v in target.items()],
        "mapping": rows,
        "unmatched_source": unmatched_source(source, rows),
        "key_candidates": candidates,
        "key_profile": profile,
        "key_pair": pair,
        "name": name,
    }


class ConfigIn(BaseModel):
    config: dict
    deep: bool = False  # also scan the data (key uniqueness)


def validate_config(
    ctx: UserCtx, data: dict, deep: bool, definition_id: str | None
) -> tuple[dict, object | None]:
    """All checks for one config, as the user. Returns (report, ReconConfig or None)."""
    config, issues = parse_config(data)
    routing = None
    if config is not None:
        existing = ctx.s.store.definition_id_by_name(config.name)
        if definition_id is None and existing:
            issues.append(
                Issue("error", f"A reconciliation named {config.name} already exists.", "name")
            )
        if definition_id is not None and existing != definition_id:
            issues.append(
                Issue("error", "The name of an existing reconciliation can't change.", "name")
            )

    if config is not None and config.measure_check is not None:
        routing = _measure_issues(ctx, config, issues)
    elif config is not None:
        from .connection_access import source_catalog_issue

        types: dict[str, dict[str, str]] = {}
        catalogs = {c["name"].lower(): c for c in _user_catalogs(ctx)}
        for side, ref in (("source", config.source), ("target", config.target)):
            if ref.system.value not in ("databricks", "sqlserver"):
                issues.append(
                    Issue("error", f"{ref.system.value} sources can't be set up in the app.", side)
                )
                continue
            # The connection is part of the grant check: its table must be read through
            # the connection's own foreign catalog, which the user must be able to use.
            if why := source_catalog_issue(ref.system.value, ref.catalog, ref.connection, catalogs):
                issues.append(Issue("error", why, side))
                continue
            try:
                types[side] = sqlc.describe(ctx.wh, ref.full_name)
            except sqlc.TableUnreadable:
                issues.append(
                    Issue("error", f"{ref.full_name} doesn't exist or you can't read it.", side)
                )
        if len(types) == 2:
            plan, more = plan_issues(config, types["source"], types["target"])
            issues += more
            if plan is not None and not blocks_data_checks(issues):
                issues += sqlc.expression_issues(ctx.wh, config)
            if deep and plan is not None and not blocks_data_checks(issues):
                issues += sqlc.key_issues(ctx.wh, config, plan.source_names)
        routing, more = routing_issues(config)
        issues += more

    report = {
        "valid": not has_errors(issues),
        "issues": [i.to_dict() for i in issues],
        "routing": routing,
        "config": json.loads(config.to_json()) if config is not None else None,
    }
    return report, config


def _measure_issues(ctx: UserCtx, config, issues: list) -> dict | None:
    """A measure check (PB4): each Databricks table is readable and computes its grid;
    each Power BI model is reachable through its connection as this user, has the named
    columns and measures, answers a one-row preview, and its grid fits the limits."""
    from recon_engine.models import PowerBIModelSide

    from . import powerbi_side as pbs
    from .connection_access import source_catalog_issue

    catalogs = {c["name"].lower(): c for c in _user_catalogs(ctx)}
    meta = ctx.s.store.connection_meta()
    metas: dict = {}
    ok = True
    for side in ("source", "target"):
        ref = getattr(config, side)
        if isinstance(ref, PowerBIModelSide):
            more, metas[side] = pbs.model_issues(ctx.wh, config, side, meta)
            issues += more
            ok = ok and not has_errors(more)
            continue
        if why := source_catalog_issue("databricks", ref.catalog, None, catalogs):
            issues.append(Issue("error", why, side))
            ok = False
            continue
        try:
            sqlc.describe(ctx.wh, ref.full_name)
        except sqlc.TableUnreadable:
            why = f"{ref.full_name} doesn't exist or you can't read it."
            issues.append(Issue("error", why, side))
            ok = False
            continue
        more = pbs.table_issues(ctx.wh, config, side)
        issues += more
        ok = ok and not has_errors(more)
    if ok:
        issues += pbs.time_issues(config, metas)
    return pbs.ROUTING


@app.post("/api/wizard/validate")
def wizard_validate(body: ConfigIn, ctx: User, definition_id: str | None = None) -> dict:
    report, _ = validate_config(ctx, body.config, body.deep, definition_id)
    return report


def _save(ctx: UserCtx, body: ConfigIn, definition_id: str | None) -> dict:
    report, config = validate_config(ctx, body.config, body.deep, definition_id)
    if not report["valid"]:
        return JSONResponse({"detail": "The configuration has errors.", **report}, status_code=422)
    def_id, version, created = ctx.s.store.save_config(
        config.to_json(), config.content_hash(), ctx.user
    )
    out = {"definition_id": def_id, "version": version, "created": created, **report}
    if created and version > 1:
        out["schedule_warning"] = follow_latest(ctx, def_id)
    return out


@app.post("/api/definitions", status_code=201)
def create_definition(body: ConfigIn, ctx: User):
    return _save(ctx, body, None)


@app.post("/api/definitions/{definition_id}/versions")
def create_version(definition_id: str, body: ConfigIn, ctx: User):
    # Editing needs the same visibility as reading: both tables of the current version.
    if not any(d["definition_id"] == definition_id for d in visible(ctx, [])):
        raise HTTPException(404, "definition not found")
    return _save(ctx, body, definition_id)


# ---------- run now, cancel, schedules (M5) ----------


def visible_definition(ctx: UserCtx, definition_id: str) -> dict:
    d = next((d for d in visible(ctx, []) if d["definition_id"] == definition_id), None)
    if d is None:
        raise HTTPException(404, "definition not found")
    return d


def runner_job_id(ctx: UserCtx) -> int:
    if ctx.s.settings.runner_job_id is None:
        raise HTTPException(503, "Running from the app is not configured (RECON_RUNNER_JOB_ID).")
    return ctx.s.settings.runner_job_id


def checked_version(
    ctx: UserCtx, definition_id: str, version: int | None, purpose: str = "run"
) -> dict:
    """The config version to run, after checking it again as the user.

    This is the grant check: the runner reads the tables with its own identity, so the
    requesting user must be able to read both tables (and the config must still be valid
    against them) now, not just when it was saved.
    """
    cv = ctx.s.store.config_of(definition_id, version)
    if cv is None:
        raise HTTPException(404, f"version {version} not found")
    report, _ = validate_config(ctx, json.loads(cv["config_text"]), False, definition_id)
    if not report["valid"]:
        # Recorded: a refused run can mean someone tried to use the runner's access.
        ctx.s.store.record(
            ctx.user,
            f"{purpose}.refused",
            "definition",
            definition_id,
            {
                "version": cv["version"],
                "issues": [i["message"] for i in report["issues"] if i["severity"] == "error"][:20],
            },
        )
        raise HTTPException(
            422,
            {
                "message": f"Version {cv['version']} can't run: it has errors.",
                "issues": report["issues"],
            },
        )
    return cv


class RunIn(BaseModel):
    version: int | None = None  # default: the latest version
    request_key: str | None = None  # same key, same run (double clicks, retried requests)


@app.post("/api/definitions/{definition_id}/runs", status_code=202)
def run_now(definition_id: str, body: RunIn, ctx: User) -> dict:
    job_id = runner_job_id(ctx)
    d = visible_definition(ctx, definition_id)
    cv = checked_version(ctx, definition_id, body.version)
    try:
        params = rj.run_parameters(
            config_text=cv["config_text"],
            config_version_id=cv["config_version_id"],
            definition_id=definition_id,
            requested_by=ctx.user,
            fail_on_breach=False,
        )
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    started = ctx.s.app_client.jobs.run_now(
        job_id,
        job_parameters=params,
        idempotency_token=(body.request_key or None) and body.request_key[:64],
    )
    run_id = str(started.response.run_id)
    ctx.s.job_runs.invalidate()
    ctx.s.store.record(
        ctx.user,
        "run.submit",
        "run",
        run_id,
        {
            "definition_id": definition_id,
            "name": d["name"],
            "version": cv["version"],
            "config_version_id": cv["config_version_id"],
            "connections": connections_of(json.loads(cv["config_text"])),
        },
    )
    return {"run_id": run_id, "version": cv["version"]}


@app.post("/api/runs/{run_id}/cancel")
def cancel_run(run_id: str, ctx: User) -> dict:
    runner_job_id(ctx)
    job = next((j for j in ctx.s.job_runs.all() if j["run_id"] == run_id), None)
    if job is None or not job["definition_id"]:
        raise HTTPException(404, "run not found")
    visible_definition(ctx, job["definition_id"])
    if not job["active"]:
        raise HTTPException(409, "The run has already finished.")
    ctx.s.app_client.jobs.cancel_run(int(run_id))
    ctx.s.job_runs.invalidate()
    ctx.s.store.record(
        ctx.user, "run.cancel", "run", run_id, {"definition_id": job["definition_id"]}
    )
    return {"run_id": run_id, "cancelled": True}


class ScheduleIn(BaseModel):
    cron: str
    timezone: str = "UTC"
    paused: bool = False
    notify: list[str]


def _jobs(ctx: UserCtx, method: str, path: str, body: dict) -> dict:
    return ctx.s.app_client.api_client.do(method, path, body=body)


def _apply_schedule(
    ctx: UserCtx,
    d: dict,
    cv: dict,
    current: dict | None,
    cron: str,
    tz: str,
    paused: bool,
    notify: list[str],
) -> int:
    """Create or update the definition's schedule job; returns its job id."""
    settings = rj.schedule_job_settings(
        definition_name=d["name"],
        definition_id=d["definition_id"],
        runner_job_id=runner_job_id(ctx),
        params=rj.run_parameters(
            config_text=cv["config_text"],
            config_version_id=cv["config_version_id"],
            definition_id=d["definition_id"],
            requested_by=f"schedule (set by {(current or {}).get('created_by') or ctx.user})",
            fail_on_breach=True,
        ),
        cron=cron,
        timezone=tz,
        paused=paused,
        notify=notify,
    )
    if current:
        _jobs(
            ctx,
            "POST",
            "/api/2.2/jobs/reset",
            {"job_id": current["job_id"], "new_settings": settings},
        )
        return current["job_id"]
    job_id = int(_jobs(ctx, "POST", "/api/2.2/jobs/create", settings)["job_id"])
    try:  # let the person who scheduled it see the schedule job's runs in Jobs
        ctx.s.app_client.api_client.do(
            "PATCH",
            f"/api/2.0/permissions/jobs/{job_id}",
            body={"access_control_list": [{"user_name": ctx.user, "permission_level": "CAN_VIEW"}]},
        )
    except DatabricksError as e:
        log.warning("could not share schedule job %s with %s: %s", job_id, ctx.user, e)
    return job_id


@app.put("/api/definitions/{definition_id}/schedule")
def put_schedule(definition_id: str, body: ScheduleIn, ctx: User) -> dict:
    runner_job_id(ctx)
    d = visible_definition(ctx, definition_id)
    try:
        cron, tz, notify = rj.check_schedule(body.cron, body.timezone, body.notify)
    except rj.ScheduleError as e:
        raise HTTPException(422, str(e)) from e
    cv = checked_version(ctx, definition_id, None, "schedule")

    def change(conn, current):
        try:
            job_id = _apply_schedule(ctx, d, cv, current, cron, tz, body.paused, notify)
        except DatabricksError as e:
            if getattr(e, "error_code", "") in ("INVALID_PARAMETER_VALUE", "MALFORMED_REQUEST"):
                raise HTTPException(422, f"The schedule was rejected: {e}") from e
            raise
        s = {
            "definition_id": definition_id,
            "job_id": job_id,
            "cron": cron,
            "timezone": tz,
            "paused": body.paused,
            "notify": notify,
            "version": cv["version"],
        }
        ctx.s.store.put_schedule(conn, s, ctx.user)
        ctx.s.store.audit(
            conn,
            ctx.user,
            "schedule.update" if current else "schedule.create",
            "definition",
            definition_id,
            {
                **{k: v for k, v in s.items() if k != "definition_id"},
                "connections": connections_of(json.loads(cv["config_text"])),
            },
        )

    ctx.s.store.change_schedule(definition_id, change)
    schedule = ctx.s.store.schedule_of(definition_id)
    return {"schedule": schedule, "warning": _budget_warning(ctx, definition_id)}


def _budget_warning(ctx: UserCtx, definition_id: str) -> str | None:
    """PB6: warn when measure checks starting together on one Power BI connection need
    more requests than Power BI allows a minute. Advice only: errors are logged."""
    from . import budget

    try:
        defs = {d["definition_id"]: d for d in ctx.s.store.list_definitions()}
        schedules = ctx.s.store.schedules()
        measured = {
            i: d
            for i, d in defs.items()
            if i in schedules and budget.model_connections(d["config"])
        }
        if definition_id not in measured:
            return None
        versions = [v for v in ctx.s.store.versions() if v["definition_id"] in measured]
        by_version = {v["config_version_id"]: v["definition_id"] for v in versions}
        summary = ctx.s.settings.results_table("recon_run_summary")
        rows = ctx.wh.query(
            f"SELECT config_version_id, evidence FROM {summary}"
            " WHERE engine = 'measure_grid' AND evidence IS NOT NULL"
            " AND array_contains(from_json(:ids, 'array<string>'), config_version_id)"
            " QUALIFY row_number() OVER"
            " (PARTITION BY config_version_id ORDER BY started_at DESC) = 1",
            {"ids": json.dumps(sorted(by_version))},
        )
        evidence = {by_version[r["config_version_id"]]: parse_json(r["evidence"]) for r in rows}
        sched = {
            i: budget.Scheduled(
                name=d["name"],
                cron=schedules[i]["cron"],
                timezone=schedules[i]["timezone"],
                paused=bool(schedules[i]["paused"]),
                connections=budget.model_connections(d["config"]),
                requests=budget.requests_per_run(d["config"], evidence.get(i)),
            )
            for i, d in measured.items()
        }
        this = sched.pop(definition_id)
        return budget.budget_warning(this, list(sched.values()))
    except Exception as e:  # noqa: BLE001 - advice only
        log.warning("could not check the Power BI request budget: %s", e)
        return None


@app.delete("/api/definitions/{definition_id}/schedule")
def delete_schedule(definition_id: str, ctx: User) -> dict:
    visible_definition(ctx, definition_id)

    def change(conn, current):
        if current is None:
            raise HTTPException(404, "no schedule")
        try:
            _jobs(ctx, "POST", "/api/2.2/jobs/delete", {"job_id": current["job_id"]})
        except DatabricksError as e:
            if getattr(e, "error_code", "") != "RESOURCE_DOES_NOT_EXIST":
                raise
        ctx.s.store.delete_schedule(conn, definition_id)
        ctx.s.store.audit(
            conn,
            ctx.user,
            "schedule.delete",
            "definition",
            definition_id,
            {"job_id": current["job_id"], "cron": current["cron"]},
        )

    ctx.s.store.change_schedule(definition_id, change)
    return {"schedule": None}


def follow_latest(ctx: UserCtx, definition_id: str) -> str | None:
    """After a new version is saved, point the schedule job at it. Returns a warning."""
    if ctx.s.settings.runner_job_id is None:
        return None
    d = visible_definition(ctx, definition_id)
    cv = ctx.s.store.config_of(definition_id)

    def change(conn, current):
        if current is None or current["version"] == cv["version"]:
            return None
        _apply_schedule(
            ctx,
            d,
            cv,
            current,
            current["cron"],
            current["timezone"],
            current["paused"],
            current["notify"],
        )
        ctx.s.store.put_schedule(conn, {**current, "version": cv["version"]}, ctx.user)
        ctx.s.store.audit(
            conn,
            ctx.user,
            "schedule.update",
            "definition",
            definition_id,
            {"version": cv["version"], "reason": "new config version"},
        )
        return None

    try:
        return ctx.s.store.change_schedule(definition_id, change)
    except (DatabricksError, ValueError) as e:
        log.warning("schedule of %s not moved to the new version: %s", definition_id, e)
        return "Saved, but the schedule still runs the previous version: " + str(e)[:300]


@app.get("/api/health")
def health() -> dict:
    return {"ok": True}


if (APP_ROOT / "static").is_dir():
    app.mount("/", StaticFiles(directory=APP_ROOT / "static", html=True), name="static")
