"""Normalized results model (Delta). The same schema whatever engine ran.

Writes are idempotent per run_id (delete then insert), because serverless retries a
failed task within the same job run (spike S3 finding).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime

from recon_engine.checks import CheckResult

DDL = {
    "recon_run_summary": """
        run_id STRING, config_name STRING, config_version_id STRING, config_hash STRING,
        config_json STRING, engine STRING, routing_reasons ARRAY<STRING>,
        warnings ARRAY<STRING>, status STRING, error_message STRING,
        source_table STRING, target_table STRING, source_version BIGINT,
        target_version BIGINT, source_rows BIGINT, target_rows BIGINT, engine_ref STRING,
        detail_complete BOOLEAN, started_at TIMESTAMP, ended_at TIMESTAMP, evidence STRING""",
    "recon_check_result": """
        run_id STRING, check_name STRING, passed BOOLEAN, observed DOUBLE,
        limit_value DOUBLE, unit STRING, details STRING, written_at TIMESTAMP,
        verdict STRING, verdict_note STRING""",
    "recon_mismatch": """
        run_id STRING, mismatch_type STRING, key_json STRING, column_name STRING,
        source_value STRING, target_value STRING, is_sampled BOOLEAN,
        written_at TIMESTAMP""",
}

MISMATCH_COLUMNS = ["mismatch_type", "key_json", "column_name", "source_value", "target_value"]


def ddl_columns(ddl: str) -> list[tuple[str, str]]:
    """(name, type) pairs of a DDL column list (no nested commas in our DDL)."""
    return [tuple(c.split(None, 1)) for c in (x.strip() for x in ddl.split(",")) if c]


def missing_columns(ddl: str, existing: list[str]) -> list[tuple[str, str]]:
    have = {c.lower() for c in existing}
    return [(n, t) for n, t in ddl_columns(ddl) if n.lower() not in have]


def now() -> datetime:
    return datetime.now(UTC)


@dataclass
class RunSummary:
    run_id: str
    config_name: str
    config_version_id: str
    config_hash: str
    config_json: str
    engine: str | None
    routing_reasons: list[str]
    source_table: str
    target_table: str
    started_at: datetime
    warnings: list[str] = field(default_factory=list)
    status: str = "RUNNING"
    error_message: str | None = None
    source_version: int | None = None
    target_version: int | None = None
    source_rows: int | None = None
    target_rows: int | None = None
    engine_ref: str | None = None
    detail_complete: bool | None = None
    ended_at: datetime | None = None
    # How each side was read (measure checks): queries, versions, refresh times. JSON.
    evidence: str | None = None


class ResultStore:
    def __init__(self, spark, catalog: str, schema: str):
        self.spark = spark
        self.ns = f"`{catalog}`.`{schema}`"

    def table(self, name: str) -> str:
        return f"{self.ns}.`{name}`"

    def ensure(self) -> None:
        self.spark.sql(
            f"CREATE SCHEMA IF NOT EXISTS {self.ns} COMMENT 'Data Reconciliation Studio results'"
        )
        for name, cols in DDL.items():
            self.spark.sql(f"CREATE TABLE IF NOT EXISTS {self.table(name)} ({cols})")
            self._add_new_columns(name, cols)

    def _add_new_columns(self, name: str, cols: str, attempts: int = 5) -> None:
        """Columns added in later releases (e.g. verdicts) reach existing tables here.
        Runs that start together race to add them (DELTA_METADATA_CHANGED, seen in PB3),
        so a failure is retried after looking again at what the table has."""
        import time

        for attempt in range(attempts):
            add = missing_columns(cols, self.spark.table(self.table(name)).columns)
            if not add:
                return
            spec = ", ".join(f"`{n}` {t}" for n, t in add)
            try:
                self.spark.sql(f"ALTER TABLE {self.table(name)} ADD COLUMNS ({spec})")
                return
            except Exception:
                if attempt == attempts - 1:
                    raise
                time.sleep(2 + 3 * attempt)

    def _delete(self, name: str, run_id: str) -> None:
        self.spark.sql(
            f"DELETE FROM {self.table(name)} WHERE run_id = :run_id", args={"run_id": run_id}
        )

    def write_summary(self, s: RunSummary) -> None:
        self._delete("recon_run_summary", s.run_id)
        row = (
            s.run_id,
            s.config_name,
            s.config_version_id,
            s.config_hash,
            s.config_json,
            s.engine,
            s.routing_reasons,
            s.warnings,
            s.status,
            s.error_message,
            s.source_table,
            s.target_table,
            s.source_version,
            s.target_version,
            s.source_rows,
            s.target_rows,
            s.engine_ref,
            s.detail_complete,
            s.started_at,
            s.ended_at,
            s.evidence,
        )
        self.spark.createDataFrame([row], DDL["recon_run_summary"]).write.mode(
            "append"
        ).saveAsTable(self.table("recon_run_summary"))

    def write_checks(
        self, run_id: str, checks: list[CheckResult], verdicts: list[tuple[str, str | None]]
    ) -> None:
        """`verdicts`: (verdict, note) per check, in the same order (recon_engine.verdicts)."""
        self._delete("recon_check_result", run_id)
        ts = now()
        rows = [
            (
                run_id,
                c.name,
                c.passed,
                None if c.observed is None else float(c.observed),
                None if c.limit is None else float(c.limit),
                c.unit,
                json.dumps(c.details, default=str),
                ts,
                v,
                note,
            )
            for c, (v, note) in zip(checks, verdicts, strict=True)
        ]
        if rows:
            self.spark.createDataFrame(rows, DDL["recon_check_result"]).write.mode(
                "append"
            ).saveAsTable(self.table("recon_check_result"))

    def write_mismatches(self, run_id: str, frames: list, is_sampled: bool) -> None:
        """`frames`: DataFrames with MISMATCH_COLUMNS (strings)."""
        from pyspark.sql import functions as F

        self._delete("recon_mismatch", run_id)
        frames = [f for f in frames if f is not None]
        if not frames:
            return
        df = frames[0].select(*MISMATCH_COLUMNS)
        for f in frames[1:]:
            df = df.unionByName(f.select(*MISMATCH_COLUMNS))
        (
            df.select(
                F.lit(run_id).alias("run_id"),
                *MISMATCH_COLUMNS,
                F.lit(is_sampled).alias("is_sampled"),
                F.current_timestamp().alias("written_at"),
            )
            .write.mode("append")
            .saveAsTable(self.table("recon_mismatch"))
        )
