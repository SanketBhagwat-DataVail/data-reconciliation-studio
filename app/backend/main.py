"""Data Reconciliation Studio API (FastAPI) and static frontend.

Identity: on Databricks Apps every data read uses the signed-in user's forwarded token,
so Unity Catalog decides what they see. The app's own identity is used only for
Lakebase (app state). A request without a user token is refused when deployed.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated

from databricks.sdk import WorkspaceClient
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .access import AccessCache, probe_sql, readable_tables
from .runs import VersionIndex, attach, runs_query, tables_to_check
from .settings import APP_ROOT, Settings, load
from .store import Store, TokenSource, make_pool
from .warehouse import SqlError, Warehouse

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


@dataclass
class State:
    settings: Settings
    store: Store
    access: AccessCache
    app_client: WorkspaceClient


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
    app.state.s = State(settings, store, AccessCache(settings.access_ttl_s), app_client)
    try:
        yield
    finally:
        pool.close()


app = FastAPI(title="Data Reconciliation Studio", lifespan=lifespan)


@app.exception_handler(SqlError)
async def sql_error(_: Request, e: SqlError) -> JSONResponse:
    log.warning("warehouse error: %s", e.message)
    return JSONResponse({"detail": f"SQL warehouse error: {e.message[:500]}"}, status_code=502)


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


def visible(ctx: UserCtx, warnings: list[str]) -> list[dict]:
    """Definitions whose tables the user can read."""
    defs = ctx.s.store.list_definitions()
    tables = {t for d in defs for t in tables_to_check(d["config"])}
    ok = readable_tables(
        ctx.user, tables, lambda t: ctx.wh.query(probe_sql(t)), ctx.s.access, warnings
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


def definition_out(d: dict) -> dict:
    c = d["config"]
    return {
        "definition_id": d["definition_id"],
        "name": d["name"],
        "description": d["description"],
        "created_by": d["created_by"],
        "created_at": d["created_at"].isoformat(),
        "version": d["version"],
        "config_version_id": d["config_version_id"],
        "source_table": ".".join(c["source"][k] for k in ("catalog", "schema", "table")),
        "source_system": c["source"].get("system", "databricks"),
        "target_table": ".".join(c["target"][k] for k in ("catalog", "schema", "table")),
        "engine": c.get("engine", "auto"),
        "join_keys": c.get("join_keys", []),
    }


@app.get("/api/me")
def me(ctx: User) -> dict:
    return {"user": ctx.user}


@app.get("/api/definitions")
def list_definitions(ctx: User) -> dict:
    warnings: list[str] = []
    defs = visible(ctx, warnings)
    _, runs = load_runs(ctx, defs)
    out = []
    for d in defs:
        mine = [r for r in runs if r["definition_id"] == d["definition_id"]]
        out.append(
            {**definition_out(d), "run_count": len(mine), "latest_run": mine[0] if mine else None}
        )
    return {"definitions": out, "warnings": warnings}


@app.get("/api/definitions/{definition_id}")
def get_definition(definition_id: str, ctx: User) -> dict:
    warnings: list[str] = []
    defs = [d for d in visible(ctx, warnings) if d["definition_id"] == definition_id]
    if not defs:
        raise HTTPException(404, "definition not found")
    _, runs = load_runs(ctx, defs)
    return {
        "definition": {**definition_out(defs[0]), "config": defs[0]["config"]},
        "runs": runs,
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


@app.get("/api/runs/{run_id}")
def get_run(run_id: str, ctx: User) -> dict:
    table = ctx.s.settings.results_table
    rows = ctx.wh.query(
        f"SELECT * FROM {table('recon_run_summary')} WHERE run_id = :run_id",
        {"run_id": run_id},
    )
    if not rows:
        raise HTTPException(404, "run not found")
    run = rows[0]
    ref = VersionIndex(ctx.s.store.versions()).resolve(run)
    warnings: list[str] = []
    defs = [d for d in visible(ctx, warnings) if ref and d["definition_id"] == ref.definition_id]
    if not defs:
        # Same answer as a missing run: do not reveal runs on tables the user can't read.
        raise HTTPException(404, "run not found")

    checks = ctx.wh.query(
        f"SELECT check_name, passed, observed, limit_value, unit, details"
        f" FROM {table('recon_check_result')} WHERE run_id = :run_id",
        {"run_id": run_id},
    )
    for c in checks:
        c["details"] = parse_json(c["details"])
    checks.sort(key=lambda c: check_sort_key(c["check_name"]))

    mismatches = ctx.wh.query(
        f"SELECT mismatch_type, column_name, count(*) AS rows,"
        f" bool_or(is_sampled) AS sampled"
        f" FROM {table('recon_mismatch')} WHERE run_id = :run_id"
        f" GROUP BY mismatch_type, column_name ORDER BY rows DESC",
        {"run_id": run_id},
    )
    run["config"] = parse_json(run.pop("config_json", None))
    return {
        "run": {**run, "definition_id": ref.definition_id, "version": ref.version},
        "definition": definition_out(defs[0]),
        "checks": checks,
        "stored_mismatches": mismatches,
        "warnings": warnings,
    }


@app.get("/api/health")
def health() -> dict:
    return {"ok": True}


if (APP_ROOT / "static").is_dir():
    app.mount("/", StaticFiles(directory=APP_ROOT / "static", html=True), name="static")
