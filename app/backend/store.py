"""App state in Lakebase (Postgres): definitions, immutable config versions, schedules, audit.

The app's service principal creates and owns schema `recon` on startup. Run status and
results stay in Delta (written by the runner job) and are read as the user.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

log = logging.getLogger(__name__)

SCHEMA_SQL = """
CREATE SCHEMA IF NOT EXISTS recon;

CREATE TABLE IF NOT EXISTS recon.definition (
    definition_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name          text NOT NULL UNIQUE,
    description   text NOT NULL DEFAULT '',
    created_by    text NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    archived_at   timestamptz
);

CREATE TABLE IF NOT EXISTS recon.config_version (
    config_version_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    definition_id     uuid NOT NULL REFERENCES recon.definition (definition_id),
    version           int  NOT NULL,
    config            jsonb NOT NULL,
    config_text       text NOT NULL,
    config_hash       text NOT NULL,
    created_by        text NOT NULL,
    created_at        timestamptz NOT NULL DEFAULT now(),
    UNIQUE (definition_id, version)
);
CREATE INDEX IF NOT EXISTS config_version_hash ON recon.config_version (config_hash);

CREATE TABLE IF NOT EXISTS recon.audit_event (
    event_id    bigserial PRIMARY KEY,
    at          timestamptz NOT NULL DEFAULT now(),
    actor       text NOT NULL,
    action      text NOT NULL,
    entity_type text,
    entity_id   text,
    details     jsonb
);

-- One schedule per definition; job_id is its schedule job (owned by the app).
CREATE TABLE IF NOT EXISTS recon.schedule (
    definition_id uuid PRIMARY KEY REFERENCES recon.definition (definition_id),
    job_id        bigint NOT NULL,
    cron          text NOT NULL,
    timezone      text NOT NULL,
    paused        boolean NOT NULL DEFAULT false,
    notify        text[] NOT NULL,
    version       int NOT NULL,          -- config version the schedule job runs
    created_by    text NOT NULL,
    updated_by    text NOT NULL,
    updated_at    timestamptz NOT NULL DEFAULT now()
);

-- The app's own record of a Unity Catalog connection (Phase 1b). The connection and
-- its secret live in UC; this holds only what UC doesn't: archive state, last test.
CREATE TABLE IF NOT EXISTS recon.connection_meta (
    name              text PRIMARY KEY,
    type              text,
    archived_at       timestamptz,
    archived_by       text,
    last_test_at      timestamptz,
    last_test_ok      boolean,
    last_test_message text,
    updated_by        text NOT NULL,
    updated_at        timestamptz NOT NULL DEFAULT now()
);

-- A migration: a named set of tables in scope. An item is one of them; it has a
-- reconciliation once somebody set one up. A reconciliation is in one migration at most.
CREATE TABLE IF NOT EXISTS recon.migration (
    migration_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name         text NOT NULL,
    description  text NOT NULL DEFAULT '',
    source_label text NOT NULL,
    target_label text NOT NULL,
    created_by   text NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    archived_at  timestamptz
);
CREATE UNIQUE INDEX IF NOT EXISTS migration_name
    ON recon.migration (lower(name)) WHERE archived_at IS NULL;

CREATE TABLE IF NOT EXISTS recon.migration_item (
    item_id       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    migration_id  uuid NOT NULL REFERENCES recon.migration (migration_id),
    title         text NOT NULL,
    area          text NOT NULL DEFAULT '',
    source_table  text NOT NULL,
    target_table  text NOT NULL,
    definition_id uuid UNIQUE REFERENCES recon.definition (definition_id),
    added_by      text NOT NULL,
    added_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS migration_item_migration ON recon.migration_item (migration_id);

-- Config versions and audit events are append-only.
CREATE OR REPLACE FUNCTION recon.forbid_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END $$;

DROP TRIGGER IF EXISTS config_version_append_only ON recon.config_version;
CREATE TRIGGER config_version_append_only BEFORE UPDATE OR DELETE ON recon.config_version
    FOR EACH ROW EXECUTE FUNCTION recon.forbid_change();

DROP TRIGGER IF EXISTS audit_event_append_only ON recon.audit_event;
CREATE TRIGGER audit_event_append_only BEFORE UPDATE OR DELETE ON recon.audit_event
    FOR EACH ROW EXECUTE FUNCTION recon.forbid_change();
"""

# Serializes schema setup across app workers.
_MIGRATE_LOCK_ID = 727_001


class TokenSource:
    """Lakebase OAuth tokens last 1 hour; reuse one for 40 minutes."""

    def __init__(self, mint: Callable[[], str], max_age_s: int = 2400):
        self.mint = mint
        self.max_age_s = max_age_s
        self._token: str | None = None
        self._at = 0.0
        self._lock = threading.Lock()

    def __call__(self) -> str:
        with self._lock:
            if self._token is None or time.monotonic() - self._at > self.max_age_s:
                self._token = self.mint()
                self._at = time.monotonic()
            return self._token


def make_pool(conninfo: dict[str, Any], token: TokenSource) -> ConnectionPool:
    class LakebaseConnection(psycopg.Connection):
        @classmethod
        def connect(cls, conninfo: str = "", **kwargs):  # type: ignore[override]
            kwargs["password"] = token()
            return super().connect(conninfo, **kwargs)

    return ConnectionPool(
        kwargs={**conninfo, "sslmode": "require", "row_factory": dict_row},
        connection_class=LakebaseConnection,
        min_size=1,
        max_size=8,
        max_lifetime=3000,  # below the token lifetime
        check=ConnectionPool.check_connection,
        open=False,
    )


class Store:
    def __init__(self, pool: ConnectionPool):
        self.pool = pool

    def migrate(self) -> None:
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_MIGRATE_LOCK_ID,))
            conn.execute(SCHEMA_SQL)

    def audit(
        self,
        conn,
        actor: str,
        action: str,
        entity_type: str,
        entity_id: str,
        details: dict | None = None,
    ) -> None:
        conn.execute(
            "INSERT INTO recon.audit_event (actor, action, entity_type, entity_id, details)"
            " VALUES (%s, %s, %s, %s, %s)",
            (actor, action, entity_type, entity_id, Jsonb(details or {})),
        )

    def record(
        self, actor: str, action: str, entity_type: str, entity_id: str, details: dict
    ) -> None:
        with self.pool.connection() as conn:
            self.audit(conn, actor, action, entity_type, entity_id, details)

    def save_config(self, config_text: str, config_hash: str, actor: str) -> tuple[str, int, bool]:
        """Save a config as the next immutable version of its definition (by name).

        Creates the definition on first save. Saving the same content as the latest
        version is a no-op. `config_text` is the canonical JSON (ReconConfig.to_json) and
        `config_hash` its ReconConfig.content_hash, the value runs record.
        Returns (definition_id, version, created_new_version).
        """
        config = json.loads(config_text)
        with self.pool.connection() as conn, conn.transaction():
            conn.execute(
                "INSERT INTO recon.definition (name, description, created_by)"
                " VALUES (%s, %s, %s) ON CONFLICT (name) DO NOTHING",
                (config["name"], config.get("description", ""), actor),
            )
            # Row lock: concurrent saves of one definition get consecutive versions.
            def_id = str(
                conn.execute(
                    "SELECT definition_id FROM recon.definition WHERE name = %s FOR UPDATE",
                    (config["name"],),
                ).fetchone()["definition_id"]
            )
            latest = conn.execute(
                "SELECT version, config_hash FROM recon.config_version"
                " WHERE definition_id = %s ORDER BY version DESC LIMIT 1",
                (def_id,),
            ).fetchone()
            if latest and latest["config_hash"] == config_hash:
                return def_id, latest["version"], False
            version = (latest["version"] if latest else 0) + 1
            ver = conn.execute(
                "INSERT INTO recon.config_version (definition_id, version, config, config_text,"
                " config_hash, created_by) VALUES (%s, %s, %s, %s, %s, %s)"
                " RETURNING config_version_id",
                (def_id, version, Jsonb(config), config_text, config_hash, actor),
            ).fetchone()
            conn.execute(
                "UPDATE recon.definition SET description = %s WHERE definition_id = %s",
                (config.get("description", ""), def_id),
            )
            self.audit(
                conn,
                actor,
                "definition.create" if version == 1 else "config_version.create",
                "definition",
                def_id,
                {
                    "name": config["name"],
                    "version": version,
                    "config_version_id": str(ver["config_version_id"]),
                },
            )
            return def_id, version, True

    def seed(self, seed_dir: Path, normalize: Callable[[str], tuple[str, str]]) -> list[str]:
        """Import bundled example configs; a changed file becomes a new version.

        `normalize` validates a config and returns (canonical JSON, content hash).
        Returns the names saved.
        """
        saved = []
        for path in sorted(seed_dir.glob("*.json")):
            text, digest = normalize(path.read_text(encoding="utf-8-sig"))
            _, version, created = self.save_config(text, digest, "system:seed")
            if created:
                saved.append(f"{path.stem} v{version}")
        if saved:
            log.info("seeded config versions: %s", saved)
        return saved

    def list_definitions(self, archived: bool = False) -> list[dict]:
        """Definitions in use, or the hidden (archived) ones."""
        with self.pool.connection() as conn:
            return conn.execute(
                """
                SELECT d.definition_id::text, d.name, d.description, d.created_by,
                       d.created_at, v.config_version_id::text, v.version, v.config,
                       v.created_at AS version_created_at
                FROM recon.definition d
                JOIN LATERAL (
                    SELECT * FROM recon.config_version cv
                    WHERE cv.definition_id = d.definition_id
                    ORDER BY cv.version DESC LIMIT 1
                ) v ON true
                WHERE (d.archived_at IS NOT NULL) = %s
                ORDER BY d.name
                """,
                (archived,),
            ).fetchall()

    def archive_definition(self, definition_id: str, archived: bool, actor: str) -> None:
        """Hide a definition from the app, or show it again. Nothing is deleted."""
        with self.pool.connection() as conn, conn.transaction():
            conn.execute(
                "UPDATE recon.definition SET archived_at = CASE WHEN %s THEN now() END"
                " WHERE definition_id = %s",
                (archived, definition_id),
            )
            action = "definition.archive" if archived else "definition.restore"
            self.audit(conn, actor, action, "definition", definition_id)

    def submitters(self, run_ids: list[str]) -> dict[str, str]:
        """Who started each run from the app (the Jobs API only lists recent runs)."""
        with self.pool.connection() as conn:
            rows = conn.execute(
                "SELECT entity_id, actor FROM recon.audit_event"
                " WHERE action = 'run.submit' AND entity_id = ANY(%s)",
                (run_ids,),
            ).fetchall()
        return {r["entity_id"]: r["actor"] for r in rows}

    # ---------- migrations ----------

    def migrations(self) -> list[dict]:
        with self.pool.connection() as conn:
            rows = conn.execute(
                "SELECT migration_id::text, name, description, source_label, target_label,"
                " created_by, created_at FROM recon.migration WHERE archived_at IS NULL"
                " ORDER BY created_at DESC"
            ).fetchall()
        return [{**r, "created_at": r["created_at"].isoformat()} for r in rows]

    def migration_items(self) -> list[dict]:
        """Items of the migrations in use. A hidden reconciliation doesn't count, so its
        table shows as not checked."""
        with self.pool.connection() as conn:
            return conn.execute(
                "SELECT i.item_id::text, i.migration_id::text, i.title, i.area, i.source_table,"
                " i.target_table, d.definition_id::text, m.name AS migration_name"
                " FROM recon.migration_item i"
                " JOIN recon.migration m ON m.migration_id = i.migration_id"
                "  AND m.archived_at IS NULL"
                " LEFT JOIN recon.definition d ON d.definition_id = i.definition_id"
                "  AND d.archived_at IS NULL"
                " ORDER BY i.area, i.title"
            ).fetchall()

    def save_migration(self, migration_id: str | None, m: dict, actor: str) -> str:
        with self.pool.connection() as conn, conn.transaction():
            if migration_id is None:
                action = "migration.create"
                migration_id = conn.execute(
                    "INSERT INTO recon.migration (name, description, source_label,"
                    " target_label, created_by) VALUES (%(name)s, %(description)s,"
                    " %(source_label)s, %(target_label)s, %(actor)s)"
                    " RETURNING migration_id::text",
                    {**m, "actor": actor},
                ).fetchone()["migration_id"]
            else:
                action = "migration.update"
                conn.execute(
                    "UPDATE recon.migration SET name = %(name)s, description = %(description)s,"
                    " source_label = %(source_label)s, target_label = %(target_label)s"
                    " WHERE migration_id = %(id)s",
                    {**m, "id": migration_id},
                )
            self.audit(conn, actor, action, "migration", migration_id, m)
        return migration_id

    def archive_migration(self, migration_id: str, actor: str) -> None:
        """Hide a migration and let its reconciliations join another one."""
        with self.pool.connection() as conn, conn.transaction():
            conn.execute(
                "UPDATE recon.migration SET archived_at = now() WHERE migration_id = %s",
                (migration_id,),
            )
            conn.execute(
                "UPDATE recon.migration_item SET definition_id = NULL WHERE migration_id = %s",
                (migration_id,),
            )
            self.audit(conn, actor, "migration.archive", "migration", migration_id)

    def add_items(self, migration_id: str, items: list[dict], actor: str) -> None:
        with self.pool.connection() as conn, conn.transaction():
            for i in items:
                conn.execute(
                    "INSERT INTO recon.migration_item (migration_id, title, area, source_table,"
                    " target_table, definition_id, added_by) VALUES (%(migration_id)s,"
                    " %(title)s, %(area)s, %(source_table)s, %(target_table)s,"
                    " %(definition_id)s, %(actor)s)",
                    {**i, "migration_id": migration_id, "actor": actor},
                )
            details = {"items": items}
            self.audit(conn, actor, "migration.add_items", "migration", migration_id, details)

    def update_item(self, item: dict, actor: str) -> None:
        with self.pool.connection() as conn, conn.transaction():
            conn.execute(
                "UPDATE recon.migration_item SET title = %(title)s, area = %(area)s,"
                " definition_id = %(definition_id)s WHERE item_id = %(item_id)s",
                item,
            )
            self.audit(
                conn, actor, "migration.update_item", "migration", item["migration_id"], item
            )

    def remove_item(self, item: dict, actor: str) -> None:
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("DELETE FROM recon.migration_item WHERE item_id = %s", (item["item_id"],))
            self.audit(
                conn, actor, "migration.remove_item", "migration", item["migration_id"], item
            )

    def definition_id_by_name(self, name: str) -> str | None:
        with self.pool.connection() as conn:
            row = conn.execute(
                "SELECT definition_id::text FROM recon.definition WHERE name = %s", (name,)
            ).fetchone()
        return row["definition_id"] if row else None

    def names_starting(self, prefix: str) -> set[str]:
        """Names of every reconciliation, hidden ones included, that start with `prefix`."""
        with self.pool.connection() as conn:
            rows = conn.execute(
                "SELECT name FROM recon.definition WHERE starts_with(name, %s)", (prefix,)
            ).fetchall()
        return {r["name"] for r in rows}

    def versions_of(self, definition_id: str) -> list[dict]:
        with self.pool.connection() as conn:
            rows = conn.execute(
                "SELECT config_version_id::text, version, config_hash, created_by, created_at"
                " FROM recon.config_version WHERE definition_id = %s ORDER BY version DESC",
                (definition_id,),
            ).fetchall()
        return [{**r, "created_at": r["created_at"].isoformat()} for r in rows]

    def versions(self) -> list[dict]:
        """Every config version, for linking runs to definitions."""
        with self.pool.connection() as conn:
            return conn.execute(
                "SELECT config_version_id::text, definition_id::text, version, config_hash,"
                " created_by, created_at FROM recon.config_version"
            ).fetchall()

    def config_of(self, definition_id: str, version: int | None = None) -> dict | None:
        """A config version (the latest if version is None) with its text."""
        with self.pool.connection() as conn:
            return conn.execute(
                "SELECT config_version_id::text, version, config_text, config_hash"
                " FROM recon.config_version WHERE definition_id = %s"
                " AND (%s::int IS NULL OR version = %s::int)"
                " ORDER BY version DESC LIMIT 1",
                (definition_id, version, version),
            ).fetchone()

    def schedules(self) -> dict[str, dict]:
        with self.pool.connection() as conn:
            rows = conn.execute(
                "SELECT *, definition_id::text AS definition_id FROM recon.schedule"
            )
            return {r["definition_id"]: _schedule_out(r) for r in rows.fetchall()}

    def schedule_of(self, definition_id: str) -> dict | None:
        with self.pool.connection() as conn:
            row = conn.execute(
                "SELECT *, definition_id::text AS definition_id FROM recon.schedule"
                " WHERE definition_id = %s",
                (definition_id,),
            ).fetchone()
        return _schedule_out(row) if row else None

    def change_schedule(self, definition_id: str, change: Callable[[Any, dict | None], Any]):
        """Run `change(conn, current_schedule)` holding the definition's row lock.

        Serializes schedule edits (and new versions) of one definition, so two requests
        never create two schedule jobs. `change` does the Jobs API call and the write.
        """
        with self.pool.connection() as conn, conn.transaction():
            conn.execute(
                "SELECT 1 FROM recon.definition WHERE definition_id = %s FOR UPDATE",
                (definition_id,),
            )
            row = conn.execute(
                "SELECT *, definition_id::text AS definition_id FROM recon.schedule"
                " WHERE definition_id = %s",
                (definition_id,),
            ).fetchone()
            return change(conn, _schedule_out(row) if row else None)

    def put_schedule(self, conn, s: dict, actor: str) -> None:
        conn.execute(
            """
            INSERT INTO recon.schedule (definition_id, job_id, cron, timezone, paused, notify,
                                        version, created_by, updated_by)
            VALUES (%(definition_id)s, %(job_id)s, %(cron)s, %(timezone)s, %(paused)s,
                    %(notify)s, %(version)s, %(actor)s, %(actor)s)
            ON CONFLICT (definition_id) DO UPDATE SET
                job_id = EXCLUDED.job_id, cron = EXCLUDED.cron, timezone = EXCLUDED.timezone,
                paused = EXCLUDED.paused, notify = EXCLUDED.notify, version = EXCLUDED.version,
                updated_by = EXCLUDED.updated_by, updated_at = now()
            """,
            {**s, "actor": actor},
        )

    def delete_schedule(self, conn, definition_id: str) -> None:
        conn.execute("DELETE FROM recon.schedule WHERE definition_id = %s", (definition_id,))

    # ---------- connections (Phase 1b) ----------

    def connection_meta(self) -> dict[str, dict]:
        with self.pool.connection() as conn:
            rows = conn.execute(
                "SELECT name, type, archived_at, archived_by, last_test_at, last_test_ok,"
                " last_test_message FROM recon.connection_meta"
            ).fetchall()
        return {r["name"]: dict(r) for r in rows}  # the pool returns rows as dicts

    def connection_changed(
        self,
        name: str,
        ctype: str | None,
        actor: str,
        action: str,
        details: dict,
        archived: bool | None = None,
    ) -> None:
        """Record a change to a connection (create, update, archive, restore) and audit
        it in the same transaction. `details` must not hold secrets."""
        with self.pool.connection() as conn, conn.transaction():
            conn.execute(
                "INSERT INTO recon.connection_meta (name, type, updated_by) VALUES (%s, %s, %s)"
                " ON CONFLICT (name) DO UPDATE SET type = COALESCE(EXCLUDED.type,"
                " recon.connection_meta.type), updated_by = EXCLUDED.updated_by,"
                " updated_at = now()",
                (name, ctype, actor),
            )
            if archived is not None:
                conn.execute(
                    "UPDATE recon.connection_meta SET archived_at = CASE WHEN %s THEN now()"
                    " END, archived_by = CASE WHEN %s THEN %s END WHERE name = %s",
                    (archived, archived, actor, name),
                )
            self.audit(conn, actor, action, "connection", name, details)

    def connection_tested(
        self, name: str, ctype: str | None, actor: str, ok: bool, message: str, details: dict
    ) -> None:
        """Keep the latest test result and audit every test. No secrets in `details`."""
        with self.pool.connection() as conn, conn.transaction():
            conn.execute(
                "INSERT INTO recon.connection_meta (name, type, last_test_at, last_test_ok,"
                " last_test_message, updated_by) VALUES (%s, %s, now(), %s, %s, %s)"
                " ON CONFLICT (name) DO UPDATE SET type = COALESCE(EXCLUDED.type,"
                " recon.connection_meta.type), last_test_at = now(),"
                " last_test_ok = EXCLUDED.last_test_ok,"
                " last_test_message = EXCLUDED.last_test_message",
                (name, ctype, ok, message, actor),
            )
            self.audit(conn, actor, "connection.test", "connection", name, details)


def _schedule_out(r: dict) -> dict:
    return {
        "definition_id": r["definition_id"],
        "job_id": r["job_id"],
        "cron": r["cron"],
        "timezone": r["timezone"],
        "paused": r["paused"],
        "notify": list(r["notify"]),
        "version": r["version"],
        "created_by": r["created_by"],
        "updated_by": r["updated_by"],
        "updated_at": r["updated_at"].isoformat(),
    }
