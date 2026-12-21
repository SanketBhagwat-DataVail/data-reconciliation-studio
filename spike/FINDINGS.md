# Phase 0 spike — Findings

Workspace: dev (`target` profile). Data: `sandbox.recon_test` (see `seed_manifest`).

## S1 — Seed dataset ✅ (2026-12-09)

`spike/seed_orders.py`, job `recon-seed-orders` (serverless, ~45 s for 10M rows).

| Table | Rows |
|---|---|
| `orders_source` | 10,010,000 (10,000 duplicate keys) |
| `orders_target` | 9,995,000 (+ `etl_load_ts` column) |

Eight row-level difference types, 10,000 rows each, plus 5,000 target-only rows and one extra target column. An independent SQL check confirmed every count exactly with no overlap. The first 10M run had 6 timestamps already on whole seconds, which the generator now prevents.

## S7 — DataComPy on serverless ✅ (2026-12-09)

`spike/datacompy_spike.py`, job `recon-spike-datacompy`. Results in `spike_s7_results` and `spike_s7_raw`.

**Environment:** datacompy 1.3.0 on serverless environment v4 (Spark Connect, pyspark 4.0 / DBR 17.3). Installed with a single job dependency, no extra configuration.

**Accuracy: 16 of 16 checks match the manifest.**

| | Strict | Relaxed (`abs_tol={"amount":0.011}`, `ignore_case`, `ignore_spaces`) |
|---|---|---|
| amount | 20,000 ✅ | 10,000 ✅ (+0.01 drift tolerated) |
| status (case only) | 10,000 ✅ | 0 ✅ |
| customer_name (trailing space) | 10,000 ✅ | 0 ✅ |
| ship_date (NULL vs value) | 10,000 ✅ | 10,000 ✅ (null-safe) |
| order_ts (ms truncated) | 10,000 ✅ | 10,000 ✅ |
| target-only rows | 5,000 ✅ | 5,000 ✅ |
| rows with any mismatch / `all_mismatch()` rows | 60,000 / 60,000 ✅ | 30,000 / 30,000 ✅ |

**Runtime at 10M rows (serverless):**

| Step | Strict | Relaxed |
|---|---|---|
| Compare (construct) | 29 s | 18 s |
| `build_report_data()` | 61 s | 33 s |
| `all_mismatch().count()` | 8 s | 8 s |
| Whole job, incl. environment start-up and pip install | 3 min 23 s for both scenarios | |

DBU cost goes into S8, from `system.billing.usage`.

### Confirmed API (fills the gaps in the docs)
- Constructor parameters: `spark_session, df1, df2, join_columns, abs_tol, rel_tol, df1_name, df2_name, ignore_spaces, ignore_case, cast_column_names_lower, cache_intermediates, custom_comparators, symmetric_tolerance`.
- **Per-column tolerance dict works:** `abs_tol={"amount": 0.011}`.
- `build_report_data().to_dict()` is JSON-serializable and small (6–7 KB). Top-level keys: `row_summary, column_summary, column_comparison, mismatch_stats, df1_unique_rows, df2_unique_rows, df1_shape, df2_shape, df1_name, df2_name, column_count`. Mismatch counts are in `mismatch_stats.stats[].{column, unequal_cnt, max_diff, null_diff}`.
- **Complete mismatch detail:** `all_mismatch()` returns a Spark DataFrame with every mismatching row (60,000 of 60,000), unsampled. This confirms the plan's reason for using DataComPy for full exception files.
- Other methods relevant to us: `sample_mismatch`, `columns_with_mismatches`, `count_matching_rows`, `all_rows_overlap`, `subset`, `matches`. It also has `sensitive_columns`, `hide_sensitive_columns` and `reveal_sensitive_columns`, which we should evaluate for masking (PLAN §6).

### Findings that affect the design
1. **Duplicate keys inflate "missing" counts silently.** `df1_unique` = 20,000, which is 10,000 genuinely missing rows plus 10,000 surplus duplicate rows. The report only sets `has_duplicates: true`. This **confirms the duplicate-key gate** (PLAN §5): the runner must detect and report duplicates before comparing, and must never present `df1_unique` as the "missing in target" count while duplicates exist.
2. `max_diff` cannot be computed for DATE columns (a warning, defaulting to 0). The adapter should treat `max_diff` as numeric-only.
3. The schema difference (`etl_load_ts`) was excluded here on purpose. Schema checks are done separately, through Lakebridge `schema` or our own `DESCRIBE` comparison.
4. `build_report_data()` is the slowest step (about 2× the compare). For the runner, read counts from it once; for full detail, write `all_mismatch()` straight to Delta instead of collecting it.

## S3 + S4 — Lakebridge Reconcile from a job, Databricks → Databricks ✅ with gaps (2026-12-09)

`spike/lakebridge_spike.py`, job `recon-spike-lakebridge`. Lakebridge **0.17.0**, installed as a job dependency on serverless environment v4. Metadata goes to `sandbox.recon_lakebridge`.

**S4 passes:** the config is built in Python (`ReconcileConfig` v2 + `TableRecon`) and run with `TriggerReconService.trigger_recon` / `TriggerReconAggregateService.trigger_recon_aggregates`. No CLI, no `configure-reconcile`, no installed dashboard. Lakebridge created its metadata tables on the first run.

**Accuracy against the manifest (10M rows):**

| Check | Expected | Lakebridge | |
|---|---|---|---|
| missing_in_target | 10,000 | 10,000 | ✅ |
| missing_in_source | 5,000 | 5,000 | ✅ |
| amount +10.00 / +0.01, status case, ship_date NULL, order_ts ms | 10,000 each | 10,000 each | ✅ |
| **customer_name trailing space** | 10,000 | **0** | ❌ never detected, even in strict mode |
| Rows with any mismatch (strict) | 60,000 | 50,000 | ❌ (the trailing-space bucket) |
| Threshold ±0.011 on amount: +0.01 passes, +10 breaches | 10,000 `threshold_mismatch` | 10,000 | ✅ |
| **Duplicate keys in source** (10,000) | reported | **not visible anywhere** | ❌ silent |
| **Target-only column `etl_load_ts`, `schema` report** | reported | **not listed**; `schema_comparison: true` | ❌ |
| Aggregates: SUM(amount) by region / MAX(amount) by region / COUNT(order_id) / MIN(order_ts) | 5 / 3 / 1 / 0 mismatching groups (SQL ground truth) | 5 / 3 / 1 / 0 | ✅ |

**Runtime (10M rows, serverless, wall-clock per call):** `schema` 14 s, `all` about 60 s, aggregates (4 rules) 68 s. Lakebridge's own `main.start_ts`/`end_ts` show only 25–30 s for `all`; the rest is set-up and metadata writes. End to end, that is **comparable to DataComPy** (60–100 s).

### Findings that affect the design
1. **A different column set breaks the data report.** When the target has a column the source lacks, `all`/`data` raises `ColumnMismatchException` ("source and target should have same columns for capturing the mismatch data") instead of reporting it. Migrated targets often carry audit columns. → The wizard must compute the common column set and pass `drop_columns` / `select_columns`; our own schema check reports the extra columns.
2. **The schema report ignores target-only columns.** It only lists source columns and their matches. → We run our own column-set diff (both directions) before routing, and do not rely on Lakebridge `schema` alone.
3. **Trailing-space differences are invisible.** Strict mode never flagged `"Customer 1"` vs `"Customer 1 "`; this looks like default trimming in Lakebridge's hashing. It is SQL Server-like behaviour, but it is neither documented as such nor configurable. → It goes in the routing rule: when space fidelity matters, use DataComPy (`ignore_spaces=False`).
4. **Duplicate keys are silent.** `missing_in_target` stays correct (unlike DataComPy), but nothing reports the duplicates. Record counts include them (10,010,000). → This again confirms the duplicate gate as a runner step that runs before either engine.
5. **Threshold semantics:** rows that breach a column threshold move from `mismatch` to `threshold_mismatch`; rows within the threshold pass. `absolute_mismatch` therefore excludes threshold columns. → The adapter must add both to get the failing rows.
6. **`details` row shape differs by `recon_type`.** `threshold_mismatch` rows store `{col_source, col_databricks, col_match, <key>_source}` in `record_key`/`source_row`, with `target_row` NULL. `mismatch` rows use `source_row`/`target_row`. → The adapter needs a mapping per `recon_type`.
7. **Sampling:** with `value=50,000`, all 50,000 mismatches were stored. The cap was not exceeded here, so the cap is not yet demonstrated at 10M rows.
8. **Check table:** `sandbox.recon_test.spike_s3_results` (23 checks; the failed ones are the gaps above, by design).
9. **Operational:** Lakebridge leaves short-lived views (`*_df_threshold_vw`) in the metadata schema, and one non-fatal error while deleting volume files was logged. Our first harness crashed by reading one of those views; that was our bug and is now fixed. The serverless task retried itself after the failure, so **every run was written twice**. → The runner must be idempotent per run ID and set `max_retries` explicitly.

### S5 — Output tables (input for the adapter)
Created in the metadata schema: `main`, `metrics`, `details`, `schema_details`, `recon_run_context`, `aggregate_rules`, `aggregate_metrics`, `aggregate_details`. The full schemas are in `spike_s3_raw.output_schemas`. Key shape:
- `main(recon_table_id bigint, recon_id string, source_table struct, target_table struct, report_type, operation_name, start_ts, end_ts)`
- `metrics.recon_metrics = {source_record_count, target_record_count, row_comparison{missing_in_source, missing_in_target}, column_comparison{absolute_mismatch, threshold_mismatch, mismatch_columns (comma string)}, schema_comparison bool}`; `run_metrics{status, run_by_user, exception_message}`
- `details(recon_type, record_key variant, source_row variant, target_row variant, mismatch_columns array<string>)`
- `aggregate_metrics.recon_metrics{missing_in_source, missing_in_target, mismatch}`, joined to `aggregate_rules.rule_info map{agg_type, agg_column, group_by_columns}`

### Engine comparison so far

| | Lakebridge 0.17 | DataComPy 1.3 |
|---|---|---|
| Speed at 10M rows (wall-clock) | ~60 s | ~60–100 s |
| Case-insensitive compare | ❌ | ✅ |
| Trailing spaces | always ignored (not configurable) | configurable |
| Duplicate keys | silent | inflate unique-row counts, `has_duplicates` flag |
| Extra target column | data report crashes | ignored in compare, listed in `column_summary` |
| Full mismatch detail | sampled (≤50k Databricks source) | complete (`all_mismatch()`) |
| Aggregates | ✅ built in | ❌ (we would write SQL) |
| External sources | ✅ (UC connection) | needs federation/staging |

Both engines are viable. The routing rule in PLAN.md holds, with two changes: the space-fidelity rule above, and a common column set that we always compute ourselves.

## S8 — Runtime and cost ✅ (2026-12-09, DBUs read 2026-12-14)

**DBU cost per comparison (from `system.billing.usage`, `spike/s8_cost.sql`).** SKU `ENTERPRISE_JOBS_SERVERLESS_COMPUTE_US_WEST_OREGON`, list price **$0.45 per DBU**. One `recon-runner` run = one full comparison of 10M source rows against about 10M target rows, including row counts, the duplicate-key gate, aggregates, the engine comparison and writing results:

| Engine | Runs | DBU per run | List price per run | Runner time (results summary) |
|---|---|---|---|---|
| Lakebridge | 8 | 0.79–1.08 (median 0.86) | $0.36–0.49 (median $0.39) | 79–124 s |
| DataComPy | 2 | 0.86–1.20 | $0.39–0.54 | 81–82 s |
| Stopped at the duplicate-key gate | 1 | 0.34 | $0.15 | 25 s |
| Lakebridge, auto-retried by serverless (before the M5 fix) | 1 | 1.71 | $0.77 | two attempts |

- **About 1 DBU, under $0.55 at list price, per 10M-row comparison, with either engine.** Cost does not decide the engine choice. A daily schedule on one 10M-row pair costs about $12–16 a month at list price.
- The duplicate-key gate saves about two thirds of the cost when it stops a run.
- The retried run cost double. This confirms the value of `disable_auto_optimization: true` (M5).
- The spike jobs themselves: seed 10M rows 0.42–0.53 DBU; the DataComPy spike (2 comparisons + report) 2.07 DBU; the Lakebridge spike 0.85–1.69 DBU.
- Not included: SQL warehouse time for the app's reads (shared warehouse, small queries), Lakebase (0.5–1 CU, scales to zero), the app's compute. Usage is billed per hour bucket, so runs started in the same hour are attributed by `job_run_id`, not by time.

**Run durations (serverless, from the Jobs API):**

| Job run | Contents | Total | Setup | Execution |
|---|---|---|---|---|
| seed (10M) | generate + write 2 tables + manifest | 40 s | 3 s | 37 s |
| datacompy `704716114836144` | 2 full comparisons + report + `all_mismatch` count | 201 s | 3 s | 197 s |
| lakebridge `831883186233199` | schema + 2 × `all` + aggregates + output reads | 268 s | 3 s | 263 s |
| lakebridge `150002604613441` (failed, auto-retried) | as above, twice | 491 s | 5 s | 483 s |

Serverless start-up is negligible (3–5 s). Per 10M-row comparison, both engines take about **1–1.5 minutes of serverless compute**. At that scale, cost is unlikely to be a deciding factor between the engines; we confirm with DBUs.

## S9 — Lakebridge support position ✅ (2026-12-09)

Sources: Lakebridge README "Project Support", the LICENSE file, the GitHub API (releases and issues), and databricks.com/learn/labs. Read on 2026-12-09.

- **No support, no SLA.** The README says: *"not formally supported by Databricks with Service Level Agreements (SLAs)"*, *"provided AS-IS"*, *"Please do not submit a support ticket"*. Issues go to GitHub and are *"reviewed as time permits"*. The same disclaimer applies to all Databricks Labs projects. No page mentions professional-services or account-team support.
- **License: custom "Databricks License", not OSI.** Use is limited to *"within or connecting to the Databricks Services"* (fine for us). It is AS-IS, **liability is capped at $1,000**, and Databricks may terminate it on notice. → Client contracts need a legal check before we ship Lakebridge as a dependency.
- **Active development:** 16 releases in 12 months (v0.11.2 → v0.17.0), about **every 24 days**, roughly 20 days since June 2026. The last push was 2026-12-08.
- **Change risk on our integration surface:** v0.13.0 moved to config v2 (v1 is auto-migrated); v0.12.2 changed the metrics output tables (with an upgrade script); v0.12.1 changed intermediate storage. No release says "breaking", yet in one year both our config surface and our output surface changed.
- **Issue responsiveness:** 110 reconcile issues (22 open). Recent closures took 1–24 days. Some open items date from 2024, and several have no reply.

**Conclusion: acceptable for client delivery, under these conditions.**
1. **Pin** the version (`databricks-labs-lakebridge==0.17.0`) and upgrade on purpose. Each upgrade runs the spike jobs as regression tests: they already check outputs against the seed manifest.
2. The **adapter layer is mandatory**. UI and results never read Lakebridge tables directly, and an output-schema contract test fails the build on drift.
3. **DataComPy stays a full second engine**, not just a fallback. It is the documented exit path if Lakebridge changes or stalls. (Its Apache-2.0 license still needs confirming.)
4. **We own first-line support** for our runner; client documentation states that Lakebridge is a Databricks Labs project.
5. **Legal review** of the Databricks License before the first client engagement.

## PB0 — Power BI connector spike ✅ except RLS (2026-12-14 to 2026-12-15)

### Documentation check (Microsoft Learn, read 2026-12-14)
| Topic | Finding | Effect on the design |
|---|---|---|
| Execute Queries limits | 100,000 rows or 1,000,000 values per query, 15 MB per response, 120 requests/min per user, one query per call | Paging by dimension slices; a result that reaches a limit fails rather than being truncated (implemented) |
| Execute Queries scope | DAX only; **INFO functions and DMVs are not supported** | Model metadata (measures, columns) cannot come from `executeQueries`. Use XMLA or the Fabric item-definition API (to test) |
| **Service principal + RLS** | Execute Queries: service principals "aren't supported for datasets with RLS … or SSO enabled" | **The planned path fails on any model that has RLS roles**, even though RLS would not filter the principal. Alternatives to test: XMLA as the principal, where RLS is not applied, or a dedicated Contributor user account on `executeQueries` |
| RLS and roles | RLS does not apply to workspace Admin, Member or Contributor. A service principal cannot be added to an RLS role, so RLS is never applied to it | Confirms the "unfiltered" rule for XMLA access |
| Tenant settings | "Dataset Execute Queries REST API"; service principals allowed to use the APIs through a security group. The setting's exact current name differs between pages | Admin checklist (PB-P2) |
| Fabric F SKU | Bought through an Azure subscription, pay-as-you-go, can be paused. **Below F64, people who publish or view reports need a Power BI Pro licence**; service principals do not | F2 is enough for the spike. The person who builds the sample model needs Pro or a trial licence |
| XMLA | Available on Premium, PPU and Embedded workspaces; read-only by default. F2 and A1 are not named explicitly | Confirm on the capacity we create |
| Fabric trial | 60 days, F4 or F64; service principal and XMLA support not stated | A possible zero-cost alternative to F2; confirm both |

Not verified from the docs: the F2 hourly price (use the Azure pricing calculator); adding a service principal to a workspace role (expected to work; test it).

### Built offline (no Azure access yet)
`src/recon_engine/connectors/powerbi.py`, with tests in `tests/test_powerbi_connector.py` (14 tests):
- DAX generation (`SUMMARIZECOLUMNS`, no business filters) with escaping of table, column and measure names;
- paging slices through `TREATAS`;
- response parsing (`Table[Column]` / `[alias]` → aliases; BLANK → None);
- limit checks that fail on a truncated result, and slice planning;
- a standard-library HTTP client with client credentials, retry on 429/503, and endpoints for workspaces, models, refresh history and Execute Queries.

### Access check, DatavailDEV tenant (2026-12-14, through the portals, read-only)
| Item | Finding | Effect |
|---|---|---|
| Tenant | `Sanket.Bhagwat@DatavailDEV.com`, Default Directory `DatavailDEV.com` (c259298b-8226-47e0-8fb8-28b8d0fee073); the only directory | — |
| Azure subscription | **None.** The portal shows "Welcome to Azure! Don't have a subscription?", with 0 subscriptions and no resource groups | No F2 capacity, Azure SQL or Key Vault until a subscription is assigned |
| Entra app registration | "Users can register applications" = **Yes**; user settings are read-only to us (not a tenant admin) | We can create the service principal ourselves |
| Power BI licence | **Free account**; the Fabric 60-day trial is offered ("Start trial") | The trial gives trial capacity and paid features: a free path for PB0 |
| Fabric/Power BI admin | **No.** The admin portal shows only capacity settings; there are no tenant settings | The service-principal and Execute Queries tenant settings need the tenant's Fabric admin |
| Power BI Desktop | Installed (Microsoft Store version) | We can build and publish the sample model locally |

### Set-up done (2026-12-14)
- **Fabric and Power BI trial activated** on the user's account: 60 days, trial capacity in the tenant home region (Central India), plus a Power BI individual trial for paid features.
- **App registered:** `recon-studio-pbi`, single tenant (Default Directory). Client ID `6b6cfe72-0234-4437-9ebb-9add4d034683`, tenant `c259298b-8226-47e0-8fb8-28b8d0fee073`. No secret and no API permissions yet. Power BI service-principal access is controlled by tenant settings, not by API permissions.

### Sample model and first grid query ✅ (2026-12-14)
- **Service principal added to `recon-pb0` as Contributor** through the Power BI REST API (`POST /groups/{id}/users`, `principalType: App`, the Entra object id `0aa6438d-…`), signed in as the workspace admin with a device code. The probe job then listed `recon-pb0` (on capacity) through both the Power BI and the Fabric API.
- **`recon_orders_demo` built without Power BI Desktop** (`spike/powerbi_sample_model.py`, job `recon-powerbi-sample-model`): `orders_target` at Delta version 3, aggregated by Month × Region × Status (1,650 rows), embedded in the model's Power Query as raw-deflated JSON, so a refresh in the service needs no Databricks credentials. Measures `Sales Amount`, `Order Count`, `Sales YTD` (TOTALYTD over a calculated, marked date table). Created by the service principal with the Fabric item-definition API (`model.bim` + `definition.pbism` version 4.0, compatibility level 1567); model id `a53b02cc-42f3-4259-bad0-af20b8bc30ea`.
- **Refresh** through the Power BI REST API as the service principal: completed in about 2 s.
- **`executeQueries` as the service principal works**, so the "Dataset Execute Queries REST API" tenant setting is on. A `SUMMARIZECOLUMNS` grid of Month × Region with two measures returned 165 rows, which **equal Spark SQL on the same Delta version, with 0 differences**. Response shape as the parser expects: dimensions as `Table[Column]`, measures as `[alias]`, dates as `2024-01-01T00:00:00`, decimals as JSON numbers.
- **Time intelligence:** `Sales YTD` at 2025-12-31 = 18,234,372,712.38, equal to the 2025 total in Databricks.
- Limit of this sample: it is a snapshot (Delta version 3) at Month × Region × Status grain, so grids finer than that need either a finer model or a generated DAX table (`GENERATESERIES`).

### Limits, throttling, metadata and credentials ✅ (2026-12-15)
`spike/powerbi_pb0_checks.py`, job `recon-powerbi-pb0-checks`, runs 777027796177954 and 374403089486891 (the second with `skip_throttle=true`), all as the service principal on `recon_orders_demo`.

| Check | Result |
|---|---|
| Rows | 100,000 rows come back in full. At 100,001 or more, the answer is **HTTP 200** with the rows **cut to 100,000** and an error on the table: `DaxRowCountNotSupported`. |
| Values | The row cap is floor(1,000,000 / columns): 11 columns gave 90,909 rows plus the same error. 950k values in one answer worked (12.3 MB). |
| Bytes | The data limit is 15,728,640 bytes: `DaxByteCountNotSupported` at 48,430 rows (body 15,728,818 bytes), again HTTP 200 with partial rows. |
| Throttling | 130 queries in 11.9 s: 113 × 200, then 17 × 429 with `Retry-After: 60`. With the 7 earlier queries that is exactly **120 a minute** per service principal. |
| Metadata | `INFO.VIEW.MEASURES()` **works** through `executeQueries` (3 rows), unlike the docs say. The Fabric `getDefinition` API returns the model as TMDL (default) or TMSL (`?format=TMSL`) and lists tables, columns and measures. |
| UC HTTP connection | `CREATE CONNECTION … TYPE HTTP` with OAuth M2M (`client_secret secret('recon-studio','pbi-client-secret')`, token endpoint, scope) works: `http_request` GET `/groups` returned 200, and POST `executeQueries` returned 200 (Order Count 9,995,000). The test connection was dropped afterwards. |

**What this changes in the design:**
- **The truncation is silent at HTTP level.** The connector must check every table for an `error` even on 200; `parse_grid_response` already does, and a contract test now uses the recorded response. The client's own size guard is only a backstop above the service's 15 MB.
- **Paging must count values, not rows:** page size = min(100,000, floor(1,000,000 / columns)), with a margin for bytes on wide text columns.
- **Throttling is one budget for all runs** of the service principal: honour `Retry-After`, and space pages so a run stays well under 120 a minute.
- **Metadata needs no XMLA:** INFO functions for measures in the wizard, Fabric `getDefinition` as the fallback.
- **Credentials can live in a UC HTTP connection,** governed by `USE CONNECTION` grants, so access to a Power BI connection is a Unity Catalog grant instead of an app allow-list. The trade-off: `http_request` runs in SQL and returns text, so the runner would call it through Spark SQL.

### UC HTTP connection as the transport (PB2, 2026-12-15)
- `http_request` URL-encodes a `?` in `path`; pass query strings in `params` (a `map<string,string>`).
- A non-2xx answer raises `REMOTE_FUNCTION_HTTP_FAILED_ERROR` ("failed with code 404 … error message '<body>'") instead of returning `status_code`; there are no response headers, so `Retry-After` is not available.
- Large answers are fine: 90,000 rows, 11 MB, in 7.5 s.

### Still open
- **RLS models** (set aside for now): `executeQueries` as the service principal is documented to fail; XMLA as the service principal is untested.

## S2 — UC connection to SQL Server ✅ on a Fabric SQL stand-in (2026-12-15)

No SQL Server instance has come from the team yet, and at the time of this test the DatavailDEV account showed no Azure subscription, so Azure SQL was not possible. (Later on 2026-12-15 the `MySQL-Team` subscription became available; see PLAN.md §1. An Azure SQL database there is proposed as the lasting instance.) A **SQL database in Microsoft Fabric** (Azure SQL engine) on the trial capacity stands in. The user decided to try it first, with a free SQL Server as the fallback.

### Set-up
| Item | Value |
|---|---|
| Fabric SQL database | `recon_test` in workspace `recon-pb0`, item `e9558ec4-1db5-4713-8d79-4d6e7819bd68`; database name `recon_test-e9558ec4-1db5-4713-8d79-4d6e7819bd68`; host `rmuvtqrgqlqepd5yfc4nb7xaom-3kq6lzzkrqauhfxusq2cwjussq.database.fabric.microsoft.com`, port 1433 |
| Collation | `SQL_Latin1_General_CP1_CI_AS` (case-insensitive, accent-sensitive) |
| Test table | `dbo.spike_orders (order_id INT PK, customer VARCHAR(50), amount DECIMAL(18,2), created_at DATETIME2(7))`, 4 rows: `Customer 1`, `customer 2 ` (trailing space), `CUSTOMER 3`, and a row of NULLs; 7-digit fractional seconds |
| Database access | `CREATE USER [recon-studio-pbi] FROM EXTERNAL PROVIDER` + `db_datareader` (no logins in Fabric) |
| UC connection | `recon_fabric_sqltest`, type SQL Server, credential type `OAUTH_M2M`: client ID and secret of `recon-studio-pbi`, token endpoint `https://login.microsoftonline.com/<tenant>/oauth2/v2.0/token`, scope `https://database.windows.net/.default`. Created by CLI (REST), not the app |
| Foreign catalog | `recon_fabric_sqltest`, `OPTIONS (database 'recon_test-e9558ec4-…')` |

### Results (Serverless Starter Warehouse, Statement Execution API)
| Check | Result |
|---|---|
| `SELECT count(*) FROM recon_fabric_sqltest.dbo.spike_orders` | **4** (S2 done-when met) |
| All rows | Read correctly; the trailing space in `customer 2 ` is kept; NULLs stay NULL |
| `datetime2(7)` | **Cut to microseconds**: `.1234567` → `.123456`, `.9999999` → `.999999` (truncated, not rounded) |
| `WHERE customer = 'customer 1'` | Returned order 1 (`Customer 1`): the filter is pushed down and follows the **source's case-insensitive collation**, not Spark's case-sensitive `=` |

### Findings that affect the design
- **Fabric SQL database works as a federation source** through the SQL Server connector, although Databricks does not list it (docs list SQL Server, Azure SQL Database and Azure SQL Managed Instance).
- **Service-principal sign-in is undocumented as API options.** The docs show only Catalog Explorer fields. The API's errors give the names: the presence of `token_endpoint` selects `OAUTH_M2M`; supported options are `host`, `port`, `client_id`, `client_secret`, `token_endpoint`, `oauth_scope`, `trustServerCertificate`, `userProvidedServerCertificate`, `applicationIntent`, `named_instance`; `user` is refused. With `client_id` but no `token_endpoint`, the API expects the U2M flow (`pkce_verifier`, `oauth_scope`, `authorization_code`); with neither, `user` and `password`. → Input for the C1 connector registry.
- **The secret was stored as a value**, copied from `secret('recon-studio','pbi-client-secret')`; rotating it means updating the connection. The UC HTTP connection accepts a `secret(...)` reference (PB0); whether the SQL Server connection does too is untested (C0/C1).
- The "Azure SQL Database › user_impersonation" API permission that the Databricks docs list for M2M was **not needed**.
- **Collation pushes down.** Any filter or join evaluated at the source can match values that differ only in case. This affects S6: case-only differences may be hidden before either engine sees them, and comparisons must not rely on pushed-down equality for case-sensitive checks.
- **Datetime precision loss is silent.** A SQL Server `datetime2(7)` value differs from a Databricks timestamp only in the 7th digit, which federation drops; the type map (`type_map.py`) must treat 100 ns as unrepresentable and say so in the verdict.

### Limits of this test
- Azure SQL, not boxed SQL Server: Entra sign-in only, one collation. Results on an on-premises instance (SQL logins, other collations, `datetime` rounding to 1/300 s) are untested.
- The stand-in lives on the Fabric trial and disappears about 2027-02-12 unless paid capacity (an Azure subscription) is in place.
- Lakebridge's JDBC path (S3 source side) is not tested yet.

## C0 — Connections from the app, as the signed-in admin ✅ (2026-12-15)

A temporary endpoint in the dev app (removed afterwards) ran each step with the token of the signed-in user (a workspace admin) and, for comparison, as the app's own service principal. Every object was named `recon_c0_*` and dropped at the end.

| Step | As the user | As the app's service principal |
|---|---|---|
| `CREATE CONNECTION … TYPE SQLSERVER` (Fabric SQL stand-in, OAuth M2M) with `client_secret secret('recon-studio', 'pbi-client-secret')` | ✅ `sql` scope only. **A `secret(...)` reference works for SQL Server connections too** (untested in S2) | — |
| `CREATE FOREIGN CATALOG … USING CONNECTION` and `SELECT count(*)` through it | ✅ 4 rows | — |
| `CREATE CONNECTION … TYPE HTTP` with a `secret(...)` reference, then `http_request` | ✅ HTTP 200 from `GET /groups` | — |
| `GRANT USE CONNECTION … TO \`recon-studio-users\`` | ✅ (the creator owns the connection) | — |
| `DESCRIBE CONNECTION` | Secret options show as `*********(redacted)`; a literal secret is never echoed back | — |
| UC REST API `POST /unity-catalog/connections` | ✅ with the new `catalog.connections` scope (the call reached the credential check) | ❌ "does not have CREATE CONNECTION on Metastore" |
| `CREATE CONNECTION` in SQL without the privilege | — | ❌ `PERMISSION_DENIED: … does not have CREATE CONNECTION on Metastore 'metastore_aws_us_west_2'`: a clear refusal, nothing half-created |
| Write a secret (`secrets/put`) | ❌ "Provided OAuth token does not have required scopes: secrets": **no app scope covers secrets** | ❌ no permission on the scope (it has no ACL there) |

**Other findings**
- **Unity Catalog checks OAuth credentials when a connection is created** (the token exchange runs at `CREATE`; a wrong client secret fails with `UC_CONNECTION_OAUTH_EXCHANGE_FAILED`, AADSTS7000215). Creating a connection is therefore its own first credential test.
- **The app's scopes** are now `sql`, `catalog.connections`, `catalog.catalogs` (plus the defaults `iam.access-control:read`, `iam.current-user:read`). Apps can't request a `secrets` scope (Databricks Apps docs, "Supported scopes").
- **Query history:** every statement in this workspace's query history shows `<REDACTED>` as its text (system table and API, all statements). The statements are attributed to the signed-in user and the app's statements to its own identity, so audit attribution is right. Other workspaces may keep statement text, so **a secret must never be put into SQL text**; use `secret(...)` or the REST API body.

**Answer to PLAN.md §8 question 17:** everything runs as the signed-in admin except writing a secret into a secret scope. Two ways to avoid that one step:
1. **The connection holds the secret.** Create the connection through the UC REST API as the admin (`catalog.connections` scope), with the secret in the request body. Unity Catalog stores it, redacts it, and checks it at creation. No secret scope and no service-principal privilege are involved; rotating means updating the connection.
2. **A secret scope written by the app.** The app's service principal gets WRITE on a dedicated scope (for example `recon-studio-connections`) and writes the secret there, and the connection references it with `secret(...)`. This works for both connection types, but WRITE includes READ, so the app's identity could read every connection secret.

## S3 source side and S6 — SQL Server through a UC connection ✅ (2026-12-17)

Source: the Fabric SQL stand-in, `recon_fabric_sqltest.dbo.spike_orders` (4 rows, collation `SQL_Latin1_General_CP1_CI_AS`). Target: `sandbox.recon_s6.spike_orders_target`, a Databricks copy made through the foreign catalog with seeded differences (`spike/s6_seed.sql`). Each engine ran on `recon-runner`, strict and case/space-insensitive (configs `s6_*`).

| Case (SQL Server → Databricks) | DataComPy strict | DataComPy ignore case/spaces | Lakebridge strict | Lakebridge `lower(trim())` transformations |
|---|---|---|---|---|
| `Customer 1` → `customer 1` (case only) | mismatch | equal | mismatch | equal |
| `customer 2 ` → `customer 2` (trailing space) | mismatch | equal | **not seen** | equal |
| All-NULL row on both sides | equal | equal | equal | **missing on both sides** |
| `datetime2(7)` values (3 rows) | equal | equal | **all 3 differ** | **all 3 differ** |
| Row only in the target | found | found | found | found |

- **S3 source side works**: Lakebridge 0.17 reads a SQL Server source through the UC connection with `remote_query(<connection>, database => <SQL Server database>, query => ...)` (`dialect: tsql`, `uc_connection_name`). The "catalog" it needs is the SQL Server database name, read from the foreign catalog's `database` option. No secret scope involved.
- **Lakebridge reads `datetime2` as 7-digit text** (`2026-01-01 10:00:00.1234567`, `…11:30:00.0000000`), so every timestamp differs from Databricks' microseconds. Any table with a `datetime2` column fails on every row.
- **Lakebridge with `lower(trim())` transformations loses NULL rows**: the all-NULL row is reported missing in the source *and* in the target.
- Lakebridge strict ignores trailing spaces, as on Databricks sources (the "trailing spaces not compared" limit).
- **DataComPy through the foreign catalog was right in both modes.** Limits: `datetime2(7)` arrives cut to microseconds (`.9999999` → `.999999`, truncated, not rounded), so a 7th-digit difference is invisible; filters push down and follow the source collation (S2).
- **Decision (PLAN §8 #15, 2026-12-17): SQL Server sources always use DataComPy**; join keys are required; a pinned `lakebridge` engine is refused. Case and trailing-space options stay **off** by default, so a value whose case changed in migration is reported.

## PB3 — measure checks in the runner ✅ (2026-12-17)

`recon-runner` runs a measure check (config v2, `configs/pb3_*.json`): each side is read in place (Power BI through the connector, Databricks as one `GROUP BY ALL` query), both grids are collected and compared in memory (`recon_engine/measure_compare.py`, `measure_runner.py`); only differences and evidence are stored (`recon_run_summary.evidence`, JSON).

| Run | Result |
|---|---|
| `orders_target` vs `recon_orders_demo`, Sales and Orders by Month × Region | **Passed**, 165 = 165 cells, 0 differences |
| The model against itself | **Passed**, 0 differences |
| Seeded: orders with `order_id % 50 = 0` left out of the Databricks side | **Failed**, 165 cells differ on both measures; SQL ground truth: 165 / 165; values match exactly (e.g. 2024-01 CENTRAL: 58,641 vs 59,862 orders) |
| `Sales YTD` vs `sum(amount)` by month | **Failed** as expected: the model returns YTD for 9 of 33 months (TOTALYTD needs the Date table in the filter), so time-intelligence measures are compared through their base measure |
| A table created after the model's last refresh | **Couldn't compare**: "the model was refreshed at 2026-12-14T16:51:25Z, before the oldest version … still has (2026-12-17 …)" |

- **Pinning needs one more rule.** The model's refresh read `orders_target` version 3 (2026-12-09). Predictive optimization later ran VACUUM (versions 4–5, 2026-12-16), and Delta refuses time travel past its file retention: `DELTA_UNSUPPORTED_TIME_TRAVEL_BEYOND_DELETED_FILE_RETENTION_DURATION` (168 hours). Without a fix, every model refreshed more than a week ago could not be compared. The runner now reads **the newest version with the same rows**: later commits that only tidy files (OPTIMIZE, VACUUM, property and constraint changes) are skipped over, and the evidence records the version at the refresh (3), the version read (5) and the commits skipped. A data-changing commit after the refresh keeps the pin; if that version is past retention, the check is "Couldn't compare".
- **The comparison is in memory, not DataComPy.** Grids are aggregates (165 rows here; capped at 2M, then "use a coarser grain"). The rules that matter are not DataComPy features: keys match across types (Power BI sends a month as a midnight timestamp, Databricks as a date), a row the model dropped counts as zeros (`blank_equals_zero`), and a "(Blank)" member only the model has is "unmatched in model". Engine recorded as `measure_grid`.
- A table-side dimension can be a row expression, e.g. `trunc(order_date, 'MM')` (validated like transforms).
- Evidence per run: the job identity, the model's service principal (client ID from the connection), the DAX and SQL, the model refresh, the Delta versions, row counts and times.
- Found while testing: four runs starting together raced to add the new `evidence` column (`DELTA_METADATA_CHANGED`); adding columns now retries.

## PB4 — measure checks in the wizard (2026-12-17)

Tested through the app's API as the signed-in user (the browser tool wasn't available, so the screens are type-checked but not yet clicked through).

| Step | Result |
|---|---|
| Pickers | `recon_pbi` → workspace `recon-pb0` → model `recon_orders_demo`; tables `Date`, `Orders` with their columns; measures `Order Count`, `Sales Amount`, `Sales YTD` (marked "year to date") |
| Validate `pb3_gold_vs_model`, `pb3_model_vs_model` | Valid; "The model returns 165 rows at this grain" |
| Validate `pb3_ytd_vs_base` | Valid with a warning: one side looks like a year-to-date calculation |
| A misspelt table column (`amout`) and model column (`Regoin`) | Both refused, each named (`UNRESOLVED_COLUMN` from the warehouse; "The model has no column Orders[Regoin]") |
| Save `pb4_gold_vs_model` through the app, then Run now | Saved as v1; the run **Passed**: 0 differences on both measures |
| Save it again unchanged | "No changes" (same content hash) |

- `INFO.VIEW.TABLES/COLUMNS/MEASURES()` work through `executeQueries` from the warehouse, but **`Expression` is null for the service principal**, so time intelligence is recognised from measure names unless a model shows its DAX.
- The app's Power BI calls use the same `http_request` through the user's warehouse session, so `USE CONNECTION` is checked for the user, not the app.
- A model side's visibility check is one `GET /groups?$top=1` through its connection per user, cached like table probes.

## PB5 — measure results and evidence in the app (2026-12-17)

Demo `pb5_sales_demo`, saved and run from the app (run 934746816010358): Sales Amount (tolerance 0.01%) and Order Count by Month × Region, with orders left out of the Databricks side in two cells.

| Cell | Databricks (source) | Model (target) | Difference |
|---|---|---|---|
| EAST 2025-03, orders | 53,989 | 59,939 | +5,950 (+11.02%) |
| EAST 2025-03, sales | 269,343,041.90 | 299,018,607.95 | +29,675,566.05 (+11.02%) |
| WEST 2024-11, orders | 59,351 | 59,969 | +618 (+1.04%) |
| WEST 2024-11, sales | 297,009,365.56 | 300,108,456.05 | +3,099,090.49 (+1.04%) |

- **Failed**, 2 of 165 cells per measure; the other 163 equal. SQL on `orders_target` version 5 gives the same counts and sums for both cells.
- Hotspots: month 2025-03-01 and 2024-11-01, region EAST and WEST, two cells each, ranked by summed |difference|.
- The run page, the differences CSV (with `difference`, `difference_pct`) and the evidence CSV were read through the app's API; the new components were rendered server-side with the live run's JSON (the browser tool wasn't available).
- Differences are computed in decimal: in float, 299,383,941.14 − 293,318,331.85 printed as 6,065,609.289999962.
- Found: the PB3 definitions in the app (`pb3_*`) show no runs. The PB3 runs were started from config files and don't link to those definitions. Runs started from the app link as expected.

## PB6 — hardening (2026-12-17)

- **On a SQL warehouse, `http_request` doesn't raise on a non-2xx answer.** It returns a row with `status_code` `400` and `text` = `[REMOTE_FUNCTION_HTTP_FAILED_ERROR] … failed with code 400, and error message 'HTTP request failed with status: {…}' SQLSTATE: 57012`, with the JSON body's quotes escaped as `\'`. In serverless jobs the same failure raises (PB2). The app read the text as the answer, so a DAX error in the wizard surfaced as a JSON parse error. Fixed: both transports go through one `response_from(status, text)` that extracts and unescapes the body.
- **DAX errors are now readable:** `executeQueries` puts the message in `error["pbi.error"].details[].detail.value` and wraps names in `<oii>…</oii>`. The connector now shows e.g. "The value for 'No Such Measure' cannot be determined…".
- **Contract test:** `tests/integration/record_powerbi_responses.py` records real answers through the warehouse (groups, datasets, refreshes, a 165-row grid, its count, `INFO.VIEW.*`, an unknown-measure error) into `tests/fixtures/powerbi/`. E-mail addresses and `configuredBy` are redacted. `tests/test_powerbi_contract.py` replays them through the real parser, pickers and metadata code, so a change in the response shape fails the build. Re-record when Power BI changes its API.
- **Audit:** `connection.use` (the wizard's workspace, model and metadata reads), `run.differences` (each page of differences or hotspots opened), and the `connections` a run or schedule uses. Checked in Lakebase on the live app.
- **Throttling budget:** saving a schedule estimates the Power BI requests of the checks that share its connection and start in the same minute (from the last run's evidence, else 4 per model side) and warns above 120 a minute. Tested live on a paused schedule (no warning, as expected); the over-budget case is unit-tested only.
- **Docs:** `docs/POWERBI_ADMIN.md` for the client's Power BI admin (tenant settings, workspace role, capacity, what is supported); RUNBOOK §6a Power BI rotation and §7 audit actions.
- **Browser walk-through:** done by the user on 2026-12-18 (measure wizard, run page, hotspots, evidence, both CSVs); no problems found. Phase 2a is complete.

## DataComPy as the default engine, and the SQL Server date-time limit (2026-12-21)

Trial runs of the new code on dev, from a separate folder and results schema (removed afterwards); the app was not deployed.

**Existing automatic checks that move from Lakebridge to DataComPy** (same seeded 10M-row tables, no data change):

| Check | Lakebridge, before | DataComPy, trial |
|---|---|---|
| `orders_ui_demo` | Failed; 40,000 rows differ; counts per column from a sample; 124 s | Failed; 50,000 rows differ; exact counts; 96 s |
| `orders_wizard_demo` | Failed; 40,000; 115 s | Failed; 50,000; 122 s |
| `orders_within_limits` | **Passed with limits**; 40,000; 109 s | **Passed**; 50,000 (within its 1% threshold); 107 s with the final code |

- The extra 10,000 rows are the seeded trailing-space differences in `customer_name`, which Lakebridge never reports.
- **A verdict can change without a data change.** On a 3-row table whose only difference is one trailing space: Lakebridge "Passed with limits", DataComPy "Failed". `ignore_spaces` on the check brings the pass back.

**DataComPy 1.3.0 compares some column types wrongly** (found in its source, then confirmed on dev):

| Pair | DataComPy alone | Now (`src/recon_engine/align.py`) |
|---|---|---|
| `BIGINT` 9007199254740993 vs …992 | **Reported equal** (whole numbers are cast to double) | Differs |
| Unreadable text vs a NULL date | Equal (`TRY_CAST` gives NULL; from the source, not run before the fix) | Differs |
| Whole number, decimal or boolean vs the same value as text | Every row differs | Equal |
| Identical structs | Every row differs | Equal |
| Identical maps | Every row differs, then the run stops with an error | Equal |

- The `BIGINT` case also applied to earlier DataComPy runs, SQL Server ones included: only values above 2^53 (about 9 × 10^15) in columns that aren't join keys. The seeded data has none.
- Lakebridge on the same table: right on `BIGINT`, but every filled date-against-timestamp value differs, and it stops with an error on a struct column.
- Not covered: `BIGINT` against `DOUBLE` stays a floating-point comparison. A tolerance isn't applied when one side holds text; the run shows a warning.

**SQL Server date-times:** the runner reads `DATETIME_PRECISION` from `INFORMATION_SCHEMA.COLUMNS` with `remote_query`, because the foreign catalog shows only `timestamp`. A matching `spike_orders` check ended "Passed with limits: differences below a microsecond not compared (created_at)". If the precision can't be read, every date-time column is treated as affected, with a warning (unit tests only cover the column choice).

## Go/no-go status (Databricks → Databricks scope)
**Go, provisionally.** Both engines are correct on the seeded differences, runtime is acceptable, and the Lakebridge support position is manageable with the conditions above. SQL Server source: S2, S3 source side and S6 ✅ on a Fabric SQL stand-in (DataComPy only, see above); a check on a real SQL Server (SQL logins, other collations, `datetime` rounding) is still to do. S8 is done (see above).

## Pending
- A check on a real SQL Server (on-premises or Azure SQL, SQL logins, other collations); a lasting SQL Server is still pending from the team.
