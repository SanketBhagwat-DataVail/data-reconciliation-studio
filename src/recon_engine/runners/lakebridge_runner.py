"""Lakebridge adapter (Reconcile `data` report, verified in spike S3 with v0.17.0).

Reads Lakebridge's metadata tables by recon_id and maps them to the normalized layout:
- metrics.row_comparison -> missing counts
- metrics.column_comparison -> absolute + threshold mismatches = failing rows
- details 'mismatch' rows: source_row/target_row variants + mismatch_columns array
- details 'threshold_mismatch' rows: record_key holds {c_source, c_databricks, c_match, ...}
Per-column counts come from the stored sample, so they are exact only below the cap.
Lakebridge's own metadata tables hold raw, unmasked values: restrict that schema.
"""

from __future__ import annotations

from recon_engine.lakebridge_spec import lakebridge_source, lakebridge_table_kwargs
from recon_engine.models import ReconConfig
from recon_engine.plan import ColumnPlan
from recon_engine.runners import EngineError, EngineResult

VOLUME = "reconcile_volume"
NULL_SENTINEL = "_null_recon_"


def _sql_list(values) -> str:
    return ", ".join("'" + v.replace("'", "''") + "'" for v in values) or "NULL"


def run(
    spark,
    config: ReconConfig,
    plan: ColumnPlan,
    target_types: dict[str, str],
    meta_catalog: str,
    meta_schema: str,
    source_database: str | None = None,
) -> EngineResult:
    from databricks.labs.lakebridge.config import (
        ReconcileConfig,
        ReconcileMetadataConfig,
        SourceConnectionConfig,
        TableRecon,
        TargetConnectionConfig,
    )
    from databricks.labs.lakebridge.reconcile.exception import ReconciliationException
    from databricks.labs.lakebridge.reconcile.recon_config import (
        ColumnMapping,
        ColumnThresholds,
        Filters,
        SamplingOptions,
        SamplingSpecifications,
        Table,
        Transformation,
    )
    from databricks.labs.lakebridge.reconcile.trigger_recon_service import TriggerReconService
    from databricks.sdk import WorkspaceClient

    external = config.source.system != "databricks"
    try:
        source = lakebridge_source(config, source_database)
    except ValueError as e:
        raise EngineError(str(e)) from e
    kw, warnings = lakebridge_table_kwargs(config, plan, target_types, external_source=external)
    meta = f"`{meta_catalog}`.`{meta_schema}`"
    spark.sql(
        f"CREATE SCHEMA IF NOT EXISTS {meta} COMMENT 'Lakebridge metadata (raw values: restricted)'"
    )
    spark.sql(f"CREATE VOLUME IF NOT EXISTS {meta}.`{VOLUME}`")

    table = Table(
        source_name=kw["source_name"],
        target_name=kw["target_name"],
        join_columns=kw["join_columns"],
        drop_columns=kw["drop_columns"],
        column_mapping=[ColumnMapping(**m) for m in kw["column_mapping"] or []] or None,
        transformations=[Transformation(**t) for t in kw["transformations"] or []] or None,
        column_thresholds=[ColumnThresholds(**c) for c in kw["column_thresholds"] or []] or None,
        filters=Filters(**kw["filters"]) if kw["filters"] else None,
        sampling_options=SamplingOptions(
            specifications=SamplingSpecifications(value=kw["sample_value"])
        ),
    )
    rc = ReconcileConfig(
        report_type="data",  # schema is checked by us (Lakebridge ignores target-only columns)
        source=SourceConnectionConfig(**source),
        target=TargetConnectionConfig(catalog=config.target.catalog, schema=config.target.schema_),
        metadata_config=ReconcileMetadataConfig(
            catalog=meta_catalog, schema=meta_schema, volume=VOLUME
        ),
    )
    try:
        out = TriggerReconService.trigger_recon(
            WorkspaceClient(), spark, TableRecon(tables=[table]), rc
        )
    except ReconciliationException as e:
        out = e.reconcile_output
        errors = [r.exception_message for r in out.results if r.exception_message]
        if errors:
            raise EngineError(f"Lakebridge recon {out.recon_id} failed: {errors[0][:2000]}") from e
    recon_id = out.recon_id

    m = spark.sql(
        f"SELECT m.recon_table_id, m.recon_metrics FROM {meta}.main mn "
        f"JOIN {meta}.metrics m USING (recon_table_id) WHERE mn.recon_id = :rid",
        args={"rid": recon_id},
    ).collect()
    if len(m) != 1:
        raise EngineError(f"expected one metrics row for recon_id {recon_id}, got {len(m)}")
    table_id = m[0]["recon_table_id"]
    metrics = m[0]["recon_metrics"].asDict(recursive=True)
    rc_, cc = metrics["row_comparison"] or {}, metrics["column_comparison"] or {}
    absolute = int(cc.get("absolute_mismatch") or 0)
    threshold = int(cc.get("threshold_mismatch") or 0)

    masked = {c.lower() for c in config.masked_columns}
    keys = [plan.source_names[k].lower() for k in plan.key_columns]
    # Map Lakebridge (source, lowercased) column names back to our target names.
    to_target = {plan.source_names[c].lower(): c for c in plan.all_columns}
    name_map = "map(" + ", ".join(f"'{s}', '{t}'" for s, t in to_target.items()) + ")"

    masked_sql = _sql_list(masked)
    keys_sql = _sql_list(keys)
    target_name = f"coalesce({name_map}[c], c)"

    # Lakebridge writes NULL as the sentinel '_null_recon_'; turn it back into NULL.
    def val(expr: str) -> str:
        v = f"nullif({expr}, '{NULL_SENTINEL}')"
        return f"CASE WHEN lower({target_name}) IN ({masked_sql}) THEN sha2({v}, 256) ELSE {v} END"

    def masked_row(col: str) -> str:
        return (
            f"to_json(transform_values(from_json(to_json({col}), 'map<string,string>'), "
            f"(k, v) -> CASE WHEN k IN ({masked_sql}) THEN sha2(nullif(v, '{NULL_SENTINEL}'), 256) "
            f"ELSE nullif(v, '{NULL_SENTINEL}') END))"
        )

    details = f"{meta}.details"
    src_val, tgt_val = val("s[c]"), val("t[c]")
    mism = spark.sql(f"""
        SELECT 'value_mismatch' AS mismatch_type,
               to_json(record_key) AS key_json,
               {target_name} AS column_name,
               {src_val} AS source_value,
               {tgt_val} AS target_value
        FROM (SELECT record_key, from_json(to_json(source_row), 'map<string,string>') s,
                     from_json(to_json(target_row), 'map<string,string>') t, mismatch_columns
              FROM {details} WHERE recon_table_id = {table_id} AND recon_type = 'mismatch')
        LATERAL VIEW explode(mismatch_columns) x AS c""")
    thr_src, thr_tgt = val("r[c || '_source']"), val("r[c || '_databricks']")
    thr = spark.sql(f"""
        SELECT 'value_mismatch' AS mismatch_type,
               to_json(map_from_entries(transform(array({keys_sql}),
                       k -> struct(k, r[k || '_source'])))) AS key_json,
               {target_name} AS column_name,
               {thr_src} AS source_value,
               {thr_tgt} AS target_value
        FROM (SELECT r, substring(mk, 1, length(mk) - 6) AS c
              FROM (SELECT from_json(to_json(record_key), 'map<string,string>') r
                    FROM {details} WHERE recon_table_id = {table_id}
                      AND recon_type = 'threshold_mismatch')
              LATERAL VIEW explode(
                  filter(map_keys(r), k -> right(k, 6) = '_match' AND r[k] = 'Failed')) x AS mk)""")
    value_detail = mism.unionByName(thr)

    src_row, tgt_row = masked_row("source_row"), masked_row("target_row")
    missing = spark.sql(f"""
        SELECT recon_type AS mismatch_type, to_json(record_key) AS key_json,
               CAST(NULL AS STRING) AS column_name,
               CASE WHEN recon_type = 'missing_in_target' THEN {src_row} END AS source_value,
               CASE WHEN recon_type = 'missing_in_source' THEN {tgt_row} END AS target_value
        FROM {details}
        WHERE recon_table_id = {table_id}
          AND recon_type IN ('missing_in_source', 'missing_in_target')""")

    per_column = {
        r["column_name"]: int(r["n"])
        for r in value_detail.groupBy("column_name")
        .count()
        .withColumnRenamed("count", "n")
        .collect()
    }
    miss_t = int(rc_.get("missing_in_target") or 0)
    miss_s = int(rc_.get("missing_in_source") or 0)
    cap = kw["sample_value"]
    complete = max(absolute + threshold, miss_t, miss_s) <= cap
    if not complete:
        warnings.append(f"Lakebridge sampled mismatch detail at {cap} rows per bucket")
    return EngineResult(
        engine="lakebridge",
        engine_ref=recon_id,
        missing_in_target=miss_t,
        missing_in_source=miss_s,
        rows_mismatched=absolute + threshold,
        per_column=per_column,
        value_detail=value_detail,
        missing_detail=[missing],
        detail_complete=complete,
        per_column_from_sample=not complete,
        warnings=warnings,
    )
