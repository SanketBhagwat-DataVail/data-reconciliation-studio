# Data Reconciliation Studio — Final Plan

*A Databricks Apps accelerator for migration and ongoing data validation. Status: proposal, December 2026.*

## 1. Positioning

We will **not** build a new comparison engine. Databricks Labs **Lakebridge Reconcile** and Capital One **DataComPy** already cover most comparison logic. Our product is the layer around them: a **reconciliation operations app** where people configure checks without code, run and schedule them, investigate mismatches, assign and resolve exceptions, and produce client-ready validation reports.

Target users: migration QA teams, business analysts, and client stakeholders who will not touch notebooks, CLI commands or JSON config files.

## 2. Verified baseline (docs checked December 2026)

### Lakebridge Reconcile (default engine)

| Capability | Status | Notes |
|---|---|---|
| Sources | ✅ | Oracle, Snowflake, SQL Server/Synapse, Redshift, Teradata, BigQuery, Databricks |
| Target | Databricks only | Databricks → Databricks (Silver vs Gold) works |
| `schema` report | ✅ | Column names and types |
| `row` report | ✅ | Row hash with no key needed; reports only missing rows on each side |
| `data` report | ✅ | Join on keys; mismatches per column; missing rows on each side |
| `all` report | ✅ | `data` + `schema` |
| Aggregates | ✅ | Separate config block: MIN/MAX/COUNT/SUM/AVG/MEDIAN/STDDEV…, with `group_by_columns` |
| Thresholds | ✅ | Per column (± %, numeric/temporal) and per table (mismatch model) |
| Filters, transformations, column mapping | ✅ | Raw dialect SQL; **not validated** by Lakebridge |
| JDBC partitioning, sampling | ✅ | |
| Execution | ✅ | CLI, deployed Job (serverless by default), Python API (`TriggerReconService.trigger_recon`) |
| Results + dashboard | ✅ | Metadata in `lakebridge.reconcile`, AI/BI dashboard, `recon_id` per run |

**Lakebridge limits that shape this plan:**
1. **No case-insensitive or collation-aware comparison**, and column names are lowercased. This matters for SQL Server sources, where collations are usually case-insensitive and ignore trailing spaces.
2. **Mismatch detail is sampled, not complete:** at most **400 rows** per bucket for non-Databricks sources and 50,000 for Databricks sources. Aggregates always sample 50 rows. Users cannot get a full exception file from it.
3. Filters and transformations are unvalidated SQL strings.
4. Auto-configure is experimental and does not infer keys, thresholds or transformations.
5. It needs Unity Catalog connections with the `remote_query` preview enabled. Classic clusters need DBR 17.3+.
6. The output table schemas are not documented in the pages we read.
7. It is a Databricks Labs project. Confirm the support position before committing it to a client.

### DataComPy 1.x (secondary engine)

| Capability | Status |
|---|---|
| Backends: pandas, Polars, Spark (classic **and Spark Connect**), Snowflake/Snowpark | ✅ |
| `ignore_case`, `ignore_spaces` (string and join columns) | ✅ |
| `abs_tol` / `rel_tol`, **per column** through a dict | ✅ |
| Null-safe join; duplicate join keys handled with a generated ID inside each key group | ✅ |
| Structured report: `build_report_data()` → `ReportData.to_dict()` (JSON-serializable), HTML output | ✅ |
| Databricks serverless | ✅ with `cache_intermediates=False` |
| Connectors, history, scheduling, UI | ❌ it is a library only |

**Key finding:** DataComPy fills Lakebridge limits 1 and 2. It does case- and space-insensitive comparison and returns complete mismatch output. The two engines complement each other, so this is more than a fallback.

### Corrections to the draft assessment
- The capability table should list **aggregates** (supported through config). The draft omits them.
- The table should state limits 1 and 2 explicitly. They directly affect two features we plan to sell: SQL Server fidelity and full exception download.
- "Interactive mismatch investigation" built on Lakebridge output is limited by the sampling caps. Drill-down covers samples, not full sets, unless the DataComPy path is used.
- The DataComPy claims (Spark Connect, JSON and HTML reports) are confirmed.

## 3. What we build

| # | Capability | Engine dependency |
|---|---|---|
| 1 | **No-code configuration wizard:** pick source and target from Unity Catalog, auto-suggest keys and column mapping, choose checks, set tolerances and pass/fail thresholds | Generates the Lakebridge config / DataComPy parameters |
| 2 | **Config validation before run:** table access, column compatibility, key uniqueness, and SQL validation of filters and transformations | Ours |
| 3 | **Versioned configs:** every run is tied to the config version it used | Ours |
| 4 | **Run orchestration and monitoring:** run now, run status, retries | Databricks Jobs |
| 5 | **Scheduling and notifications** | Job schedules and notifications; Teams via webhook |
| 6 | **Unified results model:** one summary/mismatch schema whatever engine ran | Adapter per engine |
| 7 | **Investigation UI:** filter, key search, column hotspots, run-to-run comparison, trends | Ours |
| 8 | **Exception management:** assign, comment, resolve, accept as known difference | Ours |
| 9 | **Client-ready validation report** (PDF/HTML) with snapshot versions and sign-off | Ours, plus the DataComPy HTML where it helps |
| 10 | **AI investigation:** Genie space over the results first, then an LLM narrative that separates verified facts from hypotheses | Ours |

We do **not** rebuild the hashing, joining, schema diff or source connectors.

## 4. Architecture

```
Databricks App (FastAPI + React)
   │  user auth (on-behalf-of-user) for catalog browsing & validation
   ▼
Lakebase Postgres ── configs, config_versions, runs, exceptions, assignments, audit
   │
   ▼ submit run (config_version_id, engine)
Databricks Job "recon-runner" (serverless)
   ├─ engine = lakebridge → build Lakebridge config → TriggerReconService
   ├─ engine = datacompy  → load DataFrames → SparkSQLCompare → ReportData.to_dict()
   └─ adapter → normalized Delta results
   ▼
Delta (Unity Catalog): recon_run_summary, recon_check_result, recon_mismatch (masked), recon_snapshot
   │
   ├─ App results / investigation screens (SQL warehouse)
   ├─ Genie space for natural-language questions
   └─ Lakebridge AI/BI dashboard (kept as a secondary view)
```

**Engine routing rule (default Lakebridge):**

| Situation | Engine |
|---|---|
| External source (SQL Server, Oracle, Snowflake…), case-sensitive data, sampled detail is enough | Lakebridge |
| Case- or space-insensitive comparison needed (typical for SQL Server) | DataComPy on a staged or federated read, or Lakebridge with `lower(trim())` transformations |
| Full exception file required | DataComPy |
| Databricks → Databricks | Either; DataComPy for full detail |
| Schema-only or no-key (row-hash) checks | Lakebridge |
| Large tables | Aggregates by partition first (Lakebridge `group_by`), then row-level checks on failing partitions only |

**Why Lakebase for app state:** config CRUD, status updates, assignments and audit are OLTP workloads, and Delta through a SQL warehouse is slow and handles concurrent writes poorly. High-volume results stay in Delta.

## 5. Engineering rules

- **Duplicate-key check is a gate** before any key-based comparison. Report duplicates as a finding; never let them silently inflate counts.
- **Reproducibility:** each run records the Delta table version and the source snapshot time or watermark.
- **Pass/fail:** explicit per check (mismatch rate ≤ X%, tolerance per column), stored in the config version.
- **Cap stored mismatches** on the Lakebridge path, and record full counts. Store complete detail only when the DataComPy path is chosen and data policy allows it.
- **Cross-system type mapping table** (SQL Server → Databricks) maintained in the repo: datetime precision, time zones, decimal scale, collation.

## 6. Security and governance

- The app browses and validates as the **user**, so users cannot reconcile tables they cannot read.
- Runs execute under an identity whose Unity Catalog grants are checked against the requesting user at submission time.
- `recon_mismatch` lives in a governed schema with **column masks**. Sensitive columns are hashed or masked at write time, based on config flags.
- No free-form custom SQL in v1. Filters and transformations are validated as single read-only expressions.
- The AI layer receives counts, column names and masked samples only, never raw sensitive values.
- Every config change, run and resolution is written to the audit table.

## 7. Phases

### Phase 0 — Validation spike (2 weeks), go/no-go
Validate on a realistic orders dataset (around 10M rows, SQL Server → Databricks, plus Silver → Gold):

| Test | Pass criterion |
|---|---|
| Lakebridge `all` + aggregates, SQL Server source | Results correct against the seeded differences |
| Lakebridge triggered from a Job with app-generated config | No manual CLI steps |
| Lakebridge output tables | Stable enough to map into the normalized schema |
| Collation and trailing-space cases | Handled by transformations or routed to DataComPy |
| DataComPy `SparkSQLCompare` on serverless | Correct, acceptable runtime, `to_dict()` maps to our schema |
| Runtime and cost at 10M rows, both engines | Within the agreed budget |
| Support position on Lakebridge | Acceptable for client delivery |

**Outcomes:**
- **Go:** both engines pass, and we build the MVP as described.
- **Lakebridge fails on output or stability:** DataComPy becomes the primary engine, and Lakehouse Federation or staged snapshots provide source access.

### Phase 1 — MVP (6–8 weeks)
- Configuration wizard for Unity Catalog tables (federated sources included), with versioned configs.
- Checks: row count, schema, aggregates, key-based column comparison, duplicate gate, tolerances, thresholds.
- Both engines behind the routing rule, with the normalized results layer.
- Dashboard (latest status per definition, plus run history), results and drill-down, CSV export.
- Scheduling through Jobs, with email notification.
- On-behalf-of-user permissions, masking, audit.

### Phase 2
- Exception assignment and resolution workflow.
- Client validation report export.
- Genie space over the results, then an AI narrative with verified facts kept separate from hypotheses.
- Teams notifications.
- Trend analysis and comparison of a run against the previous one.

### Phase 3
- Approval and sign-off workflows.
- Business-rule checks as a governed library.
- Incident creation (ServiceNow/Jira).
- A multi-client template library.

## 8. Risks and open questions

| Risk | Mitigation |
|---|---|
| Lakebridge output schema changes between releases | Pin the version; the adapter layer isolates the UI |
| Labs project support status | Confirm in Phase 0; DataComPy is the fallback |
| Source load from live comparisons | Aggregate-first strategy, JDBC partitioning, off-peak schedules, staged snapshots for large tables |
| Sensitive data copied into results | Masking at write, column masks, restricted schema |
| Overlap with what Lakebridge already ships | Differentiate on operations, exceptions and reporting; reuse its dashboard where useful |

**Open questions:**
- Which first client or engagement do we target for the pilot?
- What are the clients' data-residency rules for storing mismatch values?
- Is Lakebase available in the target workspaces?
- Which LLM endpoint is approved for Phase 2?

## Sources
- [Lakebridge Reconcile Guide](https://databrickslabs.github.io/lakebridge/docs/reconcile/)
- [Lakebridge Reconcile Configuration](https://databrickslabs.github.io/lakebridge/docs/reconcile/configuration/)
- [Lakebridge Running Reconcile](https://databrickslabs.github.io/lakebridge/docs/reconcile/running/)
- [DataComPy docs](https://capitalone.github.io/datacompy/)
- [DataComPy Spark usage](https://capitalone.github.io/datacompy/spark_usage.html)
- [DataComPy README](https://raw.githubusercontent.com/capitalone/datacompy/main/README.md)
