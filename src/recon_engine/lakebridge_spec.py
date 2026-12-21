"""ReconConfig + ColumnPlan -> plain-dict arguments for Lakebridge's `Table`.

Kept free of Lakebridge imports so it is unit-testable locally; the runner turns these
dicts into Lakebridge dataclasses on the cluster.

Lakebridge facts this relies on (spike S3, v0.17.0):
- names are lowercased by Lakebridge;
- columns not present on both sides must be dropped, or the data report raises;
- column thresholds use string bounds; '%' in a bound means percentage mode;
- sample size max is 50,000 for Databricks sources;
- a non-Databricks source is read with `remote_query(<uc_connection_name>, database =>
  <source catalog>, query => ...)`: for SQL Server the "catalog" is the database name,
  not the foreign catalog (Lakebridge source, connectors/remote_query_reader.py).
"""

from __future__ import annotations

from typing import Any

from recon_engine.models import ReconConfig, SourceSystem
from recon_engine.plan import ColumnPlan

LAKEBRIDGE_MAX_SAMPLE_DATABRICKS = 50_000
LAKEBRIDGE_MAX_SAMPLE_EXTERNAL = 400
LAKEBRIDGE_DIALECTS = {SourceSystem.SQLSERVER: "tsql"}


def lakebridge_source(config: ReconConfig, database: str | None = None) -> dict[str, Any]:
    """Arguments for Lakebridge's SourceConnectionConfig. `database`: the source
    system's own database name, read from the foreign catalog (required if external)."""
    src = config.source
    if src.system == SourceSystem.DATABRICKS:
        return {"dialect": "databricks", "catalog": src.catalog, "schema": src.schema_}
    if src.system not in LAKEBRIDGE_DIALECTS:
        raise ValueError(f"Lakebridge can't read {src.system.value} sources")
    if not database:
        raise ValueError("the source database name is needed for an external source")
    return {
        "dialect": LAKEBRIDGE_DIALECTS[src.system],
        "catalog": database,
        "schema": src.schema_,
        "uc_connection_name": src.connection,
    }


def _num(x: float) -> str:
    s = format(x, "f").rstrip("0").rstrip(".")
    return s or "0"


def threshold_type(spark_type: str) -> str:
    """Spark simpleString type -> the type name passed to ColumnThresholds."""
    base = spark_type.split("(")[0].lower()
    return {"integer": "int", "long": "bigint"}.get(base, base)


def lakebridge_table_kwargs(
    config: ReconConfig,
    plan: ColumnPlan,
    target_types: dict[str, str],
    external_source: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    """Returns (kwargs, warnings)."""
    warnings: list[str] = []
    src = plan.source_names

    drop = sorted({c.lower() for c in [*plan.only_in_source, *plan.only_in_target, *plan.excluded]})

    mappings = [
        {"source_name": src[t].lower(), "target_name": t.lower()}
        for t in plan.all_columns
        if src[t].lower() != t.lower()
    ]
    transforms = []
    for m in config.column_mapping:
        if m.source_transform or m.target_transform:
            transforms.append(
                {
                    "column_name": m.source.lower(),
                    "source": m.source_transform or m.source,
                    "target": m.target_transform or m.target,
                }
            )

    thresholds = []
    for tol in config.tolerances:
        col = next(c for c in plan.all_columns if c.lower() == tol.column.lower())
        if tol.abs_tol and tol.rel_tol:
            warnings.append(
                f"{col}: Lakebridge takes one threshold; using abs_tol, ignoring rel_tol"
            )
        if tol.abs_tol:
            lo, hi = f"-{_num(tol.abs_tol)}", _num(tol.abs_tol)
        elif tol.rel_tol:
            lo, hi = f"-{_num(tol.rel_tol * 100)}%", f"{_num(tol.rel_tol * 100)}%"
        else:
            continue
        thresholds.append(
            {
                "column_name": src[col].lower(),
                "lower_bound": lo,
                "upper_bound": hi,
                "type": threshold_type(target_types[col]),
            }
        )

    filters = None
    if config.source_filter or config.target_filter:
        filters = {"source": config.source_filter, "target": config.target_filter}

    cap_max = (
        LAKEBRIDGE_MAX_SAMPLE_EXTERNAL if external_source else LAKEBRIDGE_MAX_SAMPLE_DATABRICKS
    )
    sample = min(config.mismatch_sample_cap, cap_max)
    if config.mismatch_sample_cap > cap_max:
        warnings.append(f"Lakebridge stores at most {cap_max} sample rows per bucket")

    return (
        {
            "source_name": config.source.table.lower(),
            "target_name": config.target.table.lower(),
            "join_columns": [src[k].lower() for k in plan.key_columns],
            "drop_columns": drop or None,
            "column_mapping": mappings or None,
            "transformations": transforms or None,
            "column_thresholds": thresholds or None,
            "filters": filters,
            "sample_value": max(sample, 1),
        },
        warnings,
    )
