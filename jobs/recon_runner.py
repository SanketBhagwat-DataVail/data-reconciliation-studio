"""recon-runner job: one ReconConfig version -> normalized results.

Steps: load config -> plan columns (our schema check) -> snapshot versions -> row counts
-> duplicate-key gate -> aggregates -> route -> engine compare -> threshold evaluation
-> write results (idempotent per run_id).

The run's status is its worst check verdict (recon_engine.verdicts): PASSED,
PASSED_WITH_LIMITS, NOT_COMPARED or FAILED. A FAILED status is a data finding: the job
still succeeds, unless --fail-on-breach is true (scheduled runs), so that the job's
failure notification reports it. ERROR (an
exception) always fails the job, after the error is recorded in the run summary.

Parameters:
  --config-path        JSON ReconConfig (workspace file or UC volume path), or
  --config-b64         the config itself: base64url of zlib-compressed JSON (app runs)
  --config-version-id  id from the app's config store (defaults to path@hash)
  --fail-on-breach     "true": fail the job when a check fails (after writing results)
  --run-id             defaults to the job run id ({{job.run_id}}), so task retries overwrite
  --results-catalog / --results-schema / --lakebridge-schema
  --src-path           folder containing recon_engine (bundle files/src)
"""

from __future__ import annotations

import argparse
import base64
import sys
import traceback
import zlib


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--config-path", default="")
    p.add_argument("--config-b64", default="")
    p.add_argument("--config-version-id", default="")
    p.add_argument("--fail-on-breach", default="false")
    p.add_argument("--run-id", required=True)
    p.add_argument("--results-catalog", default="sandbox")
    p.add_argument("--results-schema", default="recon_results")
    p.add_argument("--lakebridge-schema", default="recon_lakebridge")
    p.add_argument("--src-path", required=True)
    args = p.parse_args()
    if not (args.config_path or args.config_b64):
        p.error("one of --config-path or --config-b64 is required")
    return args


class ThresholdBreached(Exception):
    """A check failed and the caller asked for the job to fail (scheduled runs)."""


def read_config_text(args) -> str:
    if args.config_b64:  # compact JSON, zlib-compressed (backend/runner_jobs.encode_config)
        packed = base64.urlsafe_b64decode(args.config_b64.encode())
        return zlib.decompress(packed).decode("utf-8")
    with open(args.config_path, encoding="utf-8-sig") as f:  # tolerate a BOM
        return f.read()


def foreign_database(catalog: str, connection: str | None) -> str:
    """The source system's database behind a foreign catalog, after checking the catalog
    belongs to the connection the config names (the app checked it as the user too)."""
    from databricks.sdk import WorkspaceClient

    info = WorkspaceClient().catalogs.get(catalog)
    if (info.connection_name or "").lower() != (connection or "").lower():
        raise ValueError(f"{catalog} is not the catalog of the connection {connection}")
    database = (info.options or {}).get("database")
    if not database:
        raise ValueError(f"{catalog} names no source database")
    return database


def cut_columns(spark, config, database: str, source_types, warnings: list[str]) -> set[str]:
    """SQL Server columns whose 7th fractional digit is lost on the way here. If their
    precision can't be read, every date-time column counts, and the run says so."""
    from recon_engine import precision

    timestamps = precision.timestamp_columns(source_types)
    if config.source.system != "sqlserver" or not timestamps:
        return set()
    src = config.source
    try:
        query = precision.precision_query(src.connection, database, src.schema_, src.table)
        rows = [(r["column_name"], r["digits"]) for r in spark.sql(query).collect()]
        if not rows:
            raise ValueError("the source lists no columns for this table")
        return precision.cut_source_columns(rows)
    except Exception as e:  # noqa: BLE001 - only the wording of a limit depends on it
        print(f"date-time precision not read: {type(e).__name__}: {str(e)[:500]}")
        warnings.append(
            "The precision of the source's date-time columns couldn't be read, so all of them"
            " are treated as finer than a microsecond."
        )
        return timestamps


def run_measure(spark, store, args, config, config_json: str, config_hash: str) -> None:
    """A measure check (PB3): both grids read in place and compared in memory."""
    import json

    from recon_engine import measure_runner as mr
    from recon_engine import verdicts as vd
    from recon_engine.results import RunSummary, now

    summary = RunSummary(
        run_id=args.run_id,
        config_name=config.name,
        config_version_id=args.config_version_id
        or f"{args.config_path or 'inline'}@{config_hash[:12]}",
        config_hash=config_hash,
        config_json=config_json,
        engine=mr.ENGINE,
        routing_reasons=["measure check: grids compared in memory"],
        source_table=mr.side_label(config.source),
        target_table=mr.side_label(config.target),
        started_at=now(),
    )
    store.write_summary(summary)
    try:
        result = mr.run(spark, config)
        summary.source_rows = result.rows.get("source")
        summary.target_rows = result.rows.get("target")
        summary.source_version = result.versions.get("source")
        summary.target_version = result.versions.get("target")
        summary.detail_complete = result.complete
        summary.warnings.extend(result.warnings)
        summary.evidence = json.dumps(result.evidence, default=str)
        rows = vd.apply(
            [
                {
                    "check_name": c.name,
                    "passed": c.passed,
                    "observed": c.observed,
                    "details": c.details,
                }
                for c in result.checks
            ],
            summary.engine,
            summary.detail_complete,
        )
        verdicts = [(r["verdict"], r["verdict_note"]) for r in rows]
        store.write_checks(args.run_id, result.checks, verdicts)
        frames = []
        if result.records:
            frames.append(
                spark.createDataFrame(
                    result.records,
                    "mismatch_type string, key_json string, column_name string,"
                    " source_value string, target_value string",
                )
            )
        store.write_mismatches(args.run_id, frames, is_sampled=not result.complete)
        summary.status = vd.run_verdict([v for v, _ in verdicts])
    except Exception as e:  # noqa: BLE001 - record, then fail the job
        summary.status = "ERROR"
        summary.error_message = f"{type(e).__name__}: {e}\n{traceback.format_exc()[-3000:]}"
        summary.ended_at = now()
        store.write_summary(summary)
        raise
    summary.ended_at = now()
    store.write_summary(summary)
    print(f"run {args.run_id}: {summary.status} engine={summary.engine}")
    for c in result.checks:
        print("CHECK", c.name, c.passed, c.observed, c.limit, c.unit)
    if summary.status == "FAILED" and args.fail_on_breach.lower() == "true":
        failed = [c.name for c in result.checks if c.passed is False]
        raise ThresholdBreached(f"run {args.run_id} failed checks: {', '.join(failed)}")


def main() -> None:
    args = parse_args()
    sys.path.insert(0, args.src_path)

    from pyspark.sql import SparkSession

    from recon_engine import checks as ck
    from recon_engine import precision
    from recon_engine import spark_ops as ops
    from recon_engine import verdicts as vd
    from recon_engine.models import Engine, ReconConfig
    from recon_engine.plan import plan_columns
    from recon_engine.results import ResultStore, RunSummary, now
    from recon_engine.routing import route

    spark = SparkSession.builder.getOrCreate()
    store = ResultStore(spark, args.results_catalog, args.results_schema)
    store.ensure()

    config = ReconConfig.from_json(read_config_text(args))
    config_json = config.to_json()
    config_hash = config.content_hash()
    if config.measure_check is not None:
        run_measure(spark, store, args, config, config_json, config_hash)
        return
    decision = route(config)

    summary = RunSummary(
        run_id=args.run_id,
        config_name=config.name,
        config_version_id=args.config_version_id
        or f"{args.config_path or 'inline'}@{config_hash[:12]}",
        config_hash=config_hash,
        config_json=config_json,
        engine=decision.engine.value,
        routing_reasons=decision.reasons,
        warnings=list(decision.warnings),
        source_table=config.source.full_name,
        target_table=config.target.full_name,
        started_at=now(),
    )
    store.write_summary(summary)
    results: list[ck.CheckResult] = []
    mismatch_frames = []
    try:
        # An external source (SQL Server) is read through its connection's foreign
        # catalog (Lakehouse Federation); Lakebridge reads it with remote_query.
        external = config.source.system != "databricks"
        source_database = (
            foreign_database(config.source.catalog, config.source.connection) if external else None
        )

        src_types = ops.column_types(spark, config.source.full_name)
        tgt_types = ops.column_types(spark, config.target.full_name)
        plan = plan_columns(config, src_types, tgt_types)
        results.append(ck.schema_check(plan))

        if not external:  # a federated table has no Delta history
            summary.source_version = ops.delta_version(spark, config.source.full_name)
        summary.target_version = ops.delta_version(spark, config.target.full_name)

        src = ops.load(spark, config.source.full_name, plan.source_select, config.source_filter)
        tgt = ops.load(spark, config.target.full_name, plan.target_select, config.target_filter)
        cut = (
            cut_columns(spark, config, source_database, src_types, summary.warnings)
            if external
            else set()
        )
        summary.source_rows, summary.target_rows = src.count(), tgt.count()
        th = config.thresholds
        if config.checks.row_count:
            results.append(
                ck.row_count_check(
                    summary.source_rows, summary.target_rows, th.max_row_count_diff_pct
                )
            )

        gate_ok = True
        if plan.key_columns:
            cap = config.mismatch_sample_cap
            for side, df in (("source", src), ("target", tgt)):
                k, surplus, sample = ops.duplicate_keys(df, plan.key_columns, side, cap)
                results.append(ck.duplicate_check(side, k, surplus))
                if k:
                    gate_ok = False
                    mismatch_frames.append(sample)

        if config.checks.aggregates:
            tol = {t.column.lower(): t for t in config.tolerances}
            results.extend(ops.aggregate_checks(src, tgt, config.checks.aggregates, tol))

        if config.checks.row_hash:
            results.append(
                ck.skipped("row_hash", "keyless row-hash checks are not in the MVP runner yet")
            )

        if config.checks.column_compare:
            if not gate_ok:
                results.append(
                    ck.skipped("column_compare", "duplicate join keys: comparison would miscount")
                )
                summary.engine = None
            else:
                if decision.engine == Engine.DATACOMPY:
                    from recon_engine.runners import datacompy_runner

                    er = datacompy_runner.run(spark, src, tgt, config, plan)
                else:
                    from recon_engine.runners import lakebridge_runner

                    er = lakebridge_runner.run(
                        spark,
                        config,
                        plan,
                        tgt_types,
                        args.results_catalog,
                        args.lakebridge_schema,
                        source_database,
                    )
                summary.engine_ref = er.engine_ref
                summary.detail_complete = er.detail_complete
                summary.warnings.extend(er.warnings)
                results.append(
                    ck.missing_check(
                        "target", er.missing_in_target, summary.source_rows, th.max_missing_pct
                    )
                )
                results.append(
                    ck.missing_check(
                        "source", er.missing_in_source, summary.target_rows, th.max_missing_pct
                    )
                )
                common = summary.source_rows - er.missing_in_target
                results.extend(
                    ck.mismatch_checks(
                        er.rows_mismatched,
                        common,
                        er.per_column,
                        th.max_mismatch_pct,
                        er.per_column_from_sample,
                    )
                )
                mismatch_frames.extend([er.value_detail, *er.missing_detail])

        if cut:
            compared = {f.name: f.dataType.simpleString() for f in src.schema}
            affected = precision.affected_columns(config, plan, cut, compared)
            results = precision.limit_checks(results, plan, affected)

        rows = vd.apply(
            [
                {
                    "check_name": c.name,
                    "passed": c.passed,
                    "observed": c.observed,
                    "details": c.details,
                }
                for c in results
            ],
            summary.engine,
            summary.detail_complete,
        )
        verdicts = [(r["verdict"], r["verdict_note"]) for r in rows]
        store.write_checks(args.run_id, results, verdicts)
        store.write_mismatches(
            args.run_id, mismatch_frames, is_sampled=not bool(summary.detail_complete)
        )
        # FAILED, NOT_COMPARED, PASSED_WITH_LIMITS or PASSED (the worst check verdict).
        summary.status = vd.run_verdict([v for v, _ in verdicts])
    except Exception as e:  # noqa: BLE001 - record, then fail the job
        summary.status = "ERROR"
        summary.error_message = f"{type(e).__name__}: {e}\n{traceback.format_exc()[-3000:]}"
        summary.ended_at = now()
        store.write_summary(summary)
        raise
    summary.ended_at = now()
    store.write_summary(summary)
    print(
        f"run {args.run_id}: {summary.status} engine={summary.engine} "
        f"checks={len(results)} failed={sum(c.passed is False for c in results)}"
    )
    for c in results:
        print("CHECK", c.name, c.passed, c.observed, c.limit, c.unit)
    if summary.status == "FAILED" and args.fail_on_breach.lower() == "true":
        failed = [c.name for c in results if c.passed is False]
        raise ThresholdBreached(f"run {args.run_id} failed checks: {', '.join(failed)}")


if __name__ == "__main__":
    main()
