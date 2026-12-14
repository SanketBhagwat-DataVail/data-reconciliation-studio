# Data Reconciliation Studio — Final Plan

*A Databricks Apps accelerator for migration and ongoing data validation. Updated 2026-12-14 with Phase 0 spike results ([spike/FINDINGS.md](spike/FINDINGS.md)) and MVP progress ([EXECUTION_PLAN.md](EXECUTION_PLAN.md)).*

## 1. Status at a glance

| Area | Status |
|---|---|
| Phase 0 spike, Databricks → Databricks | **Go (provisional).** Both engines correct against the seeded differences at 10M rows |
| Phase 0 spike, SQL Server source (S2, S3 source side, S6) | ⏳ Blocked: waiting for a SQL Server instance from the team |
| Cost (S8) | ⏳ Runtimes measured (about 1–1.5 min of serverless compute per 10M-row comparison); DBU figures still pending |
| MVP M1–M6 | ✅ Built and verified on the live app (`recon-studio`) |
| MVP M7 hardening | ✅ Built and verified in dev (results grants by account group, value mask, Lakebridge lock-down, error states, `prod` target, runbook). The 403 page for users without results access is unit-tested only |
| Power BI connector (Phase 2, PB0–PB6) | **Feasibility checked** (EXECUTION_PLAN §4a): can be implemented for models without RLS. Models with RLS depend on proving XMLA from serverless. The trial capacity, app registration, secrets and serverless egress are verified |
| Azure subscription | **None on the DatavailDEV account.** Blocks an F SKU after the trial ends (about 2027-02-12) and Azure SQL for S2/S6 |

## 2. Positioning (unchanged, now confirmed by the spike)

We do **not** build a comparison engine. Lakebridge Reconcile and DataComPy are both correct and fast enough. Our product is the **reconciliation operations layer** around them: no-code configuration, validation, versioning, runs and schedules, investigation, exceptions, and client-ready reports.

Target users: migration QA teams, business analysts and client stakeholders who will not use notebooks, the CLI or JSON files.

**Pitch line (proposed, not yet confirmed):** "Proof your migrated data is right, from first check to client sign-off, without writing code."

**Any source to any target, end to end (decided).** The goal is to compare data between **any two points** in the data path: databases, files, lakehouse layers, and BI semantic models such as Qlik, Power BI or Tableau. One solution covers the whole chain:

```
Source DB / file / app  →  Lakehouse (Bronze → Silver → Gold)  →  Semantic model  →  Report
        └──────────── any pair can be reconciled ────────────┘
```

Examples:
- SQL Server → Databricks Silver
- Databricks Gold → Power BI semantic model
- Legacy QlikView app → new Power BI model
- An Excel file of finance totals → Databricks Gold

Today the engines read only Oracle, SQL Server/Synapse, Snowflake, Redshift, Teradata, BigQuery and Databricks, and Lakebridge needs Databricks as the target. Everything else reaches the engines by being landed in Delta first, **on either side** (§5).

### Discovery before the pitch (decided)
We ask the team or client three open questions first, then pitch only the parts that match their answers:
1. "What's the biggest pain when validating data in a migration?"
2. "When source and target don't match, how do teams usually track those mismatches until they're fixed or accepted?"
3. "What proof do clients usually need before they sign off on go-live?"

| If the answers stress… | Lead with… |
|---|---|
| Effort and slowness of validation | No-code wizard, scheduling, both engines |
| Tracking mismatches | Investigation, exception workflow (Phase 2) |
| Client sign-off | Validation report and sign-off (Phases 2–3) |
| Non-database sources | Any-source intake (§5) |

## 3. Engines: what we tested, not just what the docs say

Tested on 10M rows on serverless, with every seeded difference listed in a manifest.

| | Lakebridge 0.17.0 | DataComPy 1.3.0 |
|---|---|---|
| Accuracy against the manifest | Correct except for the gaps below | 16 of 16 checks |
| Wall-clock time per comparison | ~60 s | ~60–100 s |
| Case-insensitive comparison | ❌ | ✅ `ignore_case` |
| Trailing spaces | **Always ignored**, not configurable, not documented | Configurable (`ignore_spaces`) |
| Duplicate keys | **Silent** | Inflate the unique-row counts; only a `has_duplicates` flag |
| Column only in the target | `schema` report misses it; `data` report **crashes** | Ignored in the compare, listed in the summary |
| Mismatch detail | Sampled (up to 50k for Databricks sources, up to 400 for external sources) | Complete (`all_mismatch()`) |
| Aggregates | Built in | None (we use our own SQL) |
| External sources | UC connection | Needs federation or staging |
| Thresholds | Rows within the threshold pass; rows that breach it move to `threshold_mismatch` | Per-column `abs_tol` / `rel_tol` |
| Support / licence | Databricks Labs: **no SLA**, custom Databricks License (liability capped at $1,000), a release about every 24 days, config and output changes within the last year | Open source library (Apache-2.0, to be confirmed) |

**Conclusion:** both engines stay in the product. Lakebridge is the default for external sources and quick sampled checks. DataComPy is the engine for fidelity (case and spaces) and for complete exception files, and it is the exit path if Lakebridge changes or stalls.

## 4. Design decisions the spike forced

These are now built into the runner (`jobs/recon_runner.py`), so neither engine's quirks reach the user.

1. **Our own column-set diff runs first, in both directions.** Lakebridge's `schema` report misses target-only columns. The runner compares on the **common column set** only and reports extra columns as schema findings.
2. **Duplicate-key gate before any engine.** Neither engine reports duplicates correctly, so the runner counts duplicates and stops or flags the run before comparing.
3. **Aggregates run in our own Spark SQL,** so they work the same way with either engine.
4. **Routing rule:** when space fidelity matters, use DataComPy, because Lakebridge always trims.
5. **The adapter is mandatory.** The UI and results never read Lakebridge tables. Each engine's adapter writes the same normalized rows (verified: identical output for the same difference). Lakebridge's `threshold_mismatch` and `mismatch` rows are added together to give the failing rows. `max_diff` is treated as numeric only.
6. **Idempotent runs:** results are keyed by `run_id`, and serverless auto-retry is disabled (`disable_auto_optimization: true`). Without that, one failed run was written twice and one threshold failure ran the comparison a second time.
7. **The config travels inline, compact and zlib-compressed.** The Jobs API rejects job parameters over 10,000 characters in total; this limit is undocumented. A 60-column config with transformations stays under 5,000 characters.
8. **The Lakebridge version is pinned (`==0.17.0`).** Every upgrade reruns the spike jobs as regression tests against the seed manifest, and an output-schema contract test fails the build on drift.

### Engine routing rule (final)

| Situation | Engine |
|---|---|
| External database source, sampled detail is enough | Lakebridge |
| Case- or space-sensitive fidelity matters | DataComPy |
| Full exception file required | DataComPy |
| Databricks → Databricks | Either (DataComPy for full detail) |
| Aggregates, schema diff, duplicate gate | Runner (engine-independent) |
| Large tables | Aggregates by partition first, then row-level checks only on the failing partitions |
| Either side staged (file, app, semantic model) | DataComPy, or Lakebridge Databricks → Databricks |
| Measure check (semantic model on either side) | DataComPy on the two staged measure grids, with the dimensions as the key |

## 5. Architecture (as built)

```
Databricks App "recon-studio" (FastAPI + React/Vite, served by FastAPI)
   │  user authorization (scope: sql) → Statement Execution API as the user
   │  access rule: show a definition/run only if the user can SELECT both tables (fails closed)
   ▼
Lakebase project "recon-studio", schema "recon"
   definition · config_version (append-only, trigger-enforced) · schedule · audit_event (append-only)
   │
   ▼  Run now / schedule → job "recon-runner" (serverless) with the config inline
Runner: config → column-set diff → Delta versions → row counts → duplicate gate
        → aggregates → route → Lakebridge | DataComPy → adapter → thresholds
   ▼
Delta sandbox.recon_results: recon_run_summary · recon_check_result · recon_mismatch (masked)
   (Lakebridge's own metadata: sandbox.recon_lakebridge, raw values, runner-only)
```

### Any source, any target: land, then compare
Each side of a comparison, source **or** target, comes in through an **intake connector**. A connector either reads the system directly or lands a snapshot in Delta. The engines then always compare two tables Databricks can read, so the comparison logic never changes. Adding a new system means adding a connector, not changing the engine.

| System kind | Intake path | Examples |
|---|---|---|
| Database | Direct (Lakebridge JDBC / Lakehouse Federation), or a staged snapshot for large or volatile tables | Oracle, SQL Server, Snowflake, Teradata, BigQuery, Redshift, Databricks |
| File | Upload or Unity Catalog volume → parse → staged Delta | CSV, Excel, Parquet, JSON, QlikView QVD (open-source Python reader) |
| Application / API | Lakeflow Connect or a custom extractor → staged Delta | Salesforce, ServiceNow |
| **Semantic model / BI** | Query the model's **measures by dimensions** through its API → staged Delta | Power BI / Fabric semantic model (DAX through the `executeQueries` REST API or the XMLA endpoint), Qlik Sense (Engine API hypercube), QlikView (QVD or export), Tableau (published data source API), Databricks metric views |

Staged tables record the file name, extract time or query time as their snapshot, so reports stay reproducible. Data that exists only inside a BI app (for example a `.qvw` with no QVD output) needs that tool's export or API.

### What can be compared at each layer
Semantic models hold **business numbers** (measures sliced by dimensions), not raw rows. The comparison level depends on the pair:

| Pair | Comparison level | Checks |
|---|---|---|
| Database ↔ lakehouse, lakehouse ↔ lakehouse, file ↔ table | Row level | Row count, schema, keys, values per column, duplicates, aggregates |
| Lakehouse ↔ semantic model | **Measure level** | The same measure (for example Revenue by Month × Region) computed in Databricks SQL and queried from the model; compared with tolerances |
| Semantic model ↔ semantic model (e.g. Qlik → Power BI migration) | **Measure level** | The same measure and dimension grid queried from both models |
| Report ↔ model | Out of scope for now | Visual-level checks would need screenshot or export comparison |

A **measure check** is a new check type in the wizard:
- pick the measure on each side (a DAX measure, a Qlik expression, a SQL aggregate);
- map the dimensions between the two sides;
- set the grain (for example Month × Region);
- set a tolerance.

The intake connector queries both sides at that grain into staged Delta tables. Existing key-based comparison then runs, with the dimension columns as the key. This reuses both engines unchanged.

**Rule: compare unfiltered data (decided).** A measure check compares the source and target data as they are. It does not test filters or row-level security in the semantic model.
- The DAX or Qlik query contains no filters other than those configured identically on both sides.
- The query runs as the connector's **service principal** with a workspace role above Viewer, so RLS does not restrict what it sees. In Power BI, RLS applies only to the Viewer role.
- The query, grain and identity are still recorded with each run as evidence.
- **Measures with built-in logic** (time intelligence, currency conversion, calendar shifts) are compared at their **base measure** by default (decided). For example, compare `Sales Amount` rather than `Sales YTD`. Any exception, where the same logic is written on the Databricks side, is decided measure by measure during the pilot.

**Changes from the original design:**
- Run status lives in `recon_run_summary` (Delta), merged in the app with the live Jobs API state, and not in a Lakebase `runs` table.
- `recon_snapshot` is folded into the summary as the source and target Delta versions.
- Schedules are one job per definition, owned by the app, and they trigger `recon-runner` with `fail_on_breach=true`. The failure email comes from Jobs.

## 6. Security and governance

| Rule | Status |
|---|---|
| Browse, validate and read results **as the user** | ✅ (M3/M4) |
| Grant check at submission: both tables readable by the user, config re-validated | ✅ (M5) |
| Expressions limited to the row: `select`, `read_files`, `secret`, `http_request`, `remote_query`, `ai_*` and reflection functions rejected; each one planned with `EXPLAIN` as the user | ✅ (M4) |
| Masking at write; masked columns hashed in the CSV export; guard against formula injection | ✅ (M2/M6) |
| Audit: config versions, runs, cancellations, refused runs and schedules, schedule changes, exports (reads: UC audit, as the user) | ✅ (M7 review) |
| **`sandbox.recon_lakebridge` holds raw, unmasked values.** Restricted to the runner identity: `recon-setup` revokes every other direct grant. The catalog owner and catalog-wide grants still reach it; `strict_catalog_check` makes setup fail on them (on in prod) | ✅ (M7) |
| Results readable by the account group `recon-studio-users`; stored values in `recon_mismatch` behind a column mask (`recon-studio-investigators` only, others see `[hidden]`); keys stay visible | ✅ (M7) |
| No free-form custom SQL in v1; the AI layer only sees counts, column names and masked samples | Policy |

## 7. Phases

### Phase 0 — Spike
- ✅ S1 seed data (10M rows, 8 kinds of difference plus duplicate keys and an extra target column)
- ✅ S3/S4/S5 Lakebridge from a job, with its outputs mapped
- ✅ S7 DataComPy on serverless
- ✅ S9 support position
- ⏳ S2/S3/S6: SQL Server source and collation cases
- ⏳ S8: DBU cost
- **S10 final go/no-go:** after the SQL Server tests

### Phase 1 — MVP
| Slice | Status |
|---|---|
| M1 Foundations: repo, DAB, CI, `ReconConfig` contract, DDL | ✅ |
| M2 Runner job, both engines, normalized results | ✅ (Databricks sources) |
| M3 App skeleton, read path, Lakebase, access rule | ✅ |
| M4 Configuration wizard with validation as the user | ✅ |
| M5 Run now, live status, cancel, schedules, failure email | ✅ (receipt of the email not yet verified) |
| M6 Investigation (hotspots, key search, sampled vs complete labels), CSV export up to 100k rows | ✅ (not yet committed) |
| M7 Hardening: lock down the Lakebridge schema, column masks, results grants, UI error states, `prod` target, runbook | ✅ (dev; `prod` validated, not deployed) |
| SQL Server source end to end | After S2 |
| Keyless row-hash checks (Lakebridge `row`) | Not started |
| Archive a definition from the app | Not started |

### Phase 2
- Exception assignment and resolution
- Client validation report
- Genie space over the results, then an AI narrative that keeps verified facts separate from hypotheses
- Teams notifications
- Trends and comparison of one run with another
- Intake-connector framework: the same connector contract for the source and target sides, plus a staging step in the runner
- File sources (CSV, Excel, Parquet, JSON, QVD) *(placement proposed, not yet confirmed)*
- **Measure checks** plus the first semantic-model connector: **Power BI / Fabric (decided)**, through a service principal over the XMLA endpoint or `executeQueries`

### Phase 3
- Sign-off and approvals
- Library of business rules
- ServiceNow/Jira
- Multi-client templates
- Application and API sources (Lakeflow Connect) *(placement proposed, not yet confirmed)*
- More semantic-model connectors: Qlik Sense (Engine API), QlikView (QVD or export), Tableau *(proposed)*

## 8. Questions: answered and open

### Answered
| Question | Answer |
|---|---|
| Dev workspace? | `target` profile, AWS workspace 7474645607548631 |
| Is Lakebase available? | Yes. Project `recon-studio` (0.5–1 CU, scales to zero) |
| Frontend stack? | FastAPI + React (Vite, TypeScript) |
| Is Lakebridge acceptable for client delivery? | Yes, under conditions: pinned version, mandatory adapter, DataComPy as a full second engine, first-line support from us, legal review |
| Are the Lakebridge output schemas usable? | Yes. Mapped in S5 (`main`, `metrics`, `details`, `aggregate_*`) |
| Does DataComPy work on serverless? | Yes, version 1.3.0 on environment v4 (Spark Connect) |
| Can the app run Lakebridge without the CLI? | Yes, through `TriggerReconService` from a job, with the config built in code |
| Is the runtime acceptable at 10M rows? | Yes, about 1–1.5 minutes of serverless compute per comparison with either engine |
| Can we compare any source, e.g. QlikView? | Not directly today: the engines read databases only, and QlikView is not one |
| Should non-database sources be supported? | **Yes** (user decision): land them in Delta first (§5) |
| Which semantic-model tool comes first? | **Power BI** (user decision) |
| How does the connector get access in client tenants? | **We provide it** (user decision): a service principal, the API enabled by the tenant admin, and Premium/Fabric capacity for the XMLA endpoint |
| Do measure checks test semantic-model filters or RLS? | **No** (user decision). Compare unfiltered source and target data. The service principal runs above Viewer, so RLS does not apply (§5) |
| How are measures with built-in logic (time intelligence, currency) compared? | **At the base measure** (user decision). Exceptions are decided per measure in the pilot (§5) |
| What is the scope: databases only, or end to end? | **Any source to any target, end to end** (user decision): databases, files, lakehouse layers and BI semantic models (Qlik, Power BI, Tableau) on either side (§2, §5) |
| How do we open the conversation? | Three discovery questions first, then a pitch tailored to the answers (§2) |
| Grants model for the results schema? | **One account group** (user decision): `recon-studio-users` reads results; `recon-studio-investigators` also sees stored values (column mask). Applied by the `recon-setup` job (M7) |

### Open
| # | Question | Owner | Blocks |
|---|---|---|---|
| 1 | Which SQL Server instance for the spike: an existing one or a new Azure SQL DB? Requested from the team (database `recon_test`) | Team | S2, S6, final go/no-go, SQL Server in the MVP |
| 2 | DBU cost per comparison (`spike/s8_cost.sql`) | Us | S8 |
| 3 | Legal review of the Databricks License (AS-IS, $1,000 liability cap) | Legal | First client engagement |
| 4 | Confirm DataComPy's licence (Apache-2.0) | Us | First client engagement |
| 6 | Which client or engagement for the pilot? | Leadership | Phase 2 priorities |
| 7 | Client data-residency rules for stored mismatch values | Client | Masking defaults, retention |
| 8 | Which LLM endpoint is approved for the AI layer? | Leadership / client | Phase 2 AI |
| 9 | Should DataComPy's `sensitive_columns` handling replace or supplement our masking? | Us | M7 |
| 10 | Verify receipt of the failure email from a scheduled run | Us | Closing M5 |
| 11 | Ask the three discovery questions; their answers may reorder priorities | Us, with the team or client | Pitch, Phase 2 order |
| 12 | Confirm the pitch line | Sanket | Pitch |
| 13 | Confirm file sources in Phase 2 and app/API sources in Phase 3 | Sanket | Roadmap |
| 14 | Data that exists only inside a BI app (a `.qvw` with no QVD output) needs the tool's export or API; no solution yet | Us | BI-tool sources |
| 15 | Query limits of the BI APIs (rows or cells per call, throttling). Large measure grids need paging or a coarser grain. To be measured in a connector spike | Us | Measure-check design |

## 9. Risks

| Risk | Mitigation |
|---|---|
| Lakebridge changes its config or output between releases | Pinned version, adapter, contract test, spike jobs as regression tests |
| Lakebridge stalls or loses support | DataComPy is already a full second engine |
| Raw values copied into Lakebridge metadata | Restrict `sandbox.recon_lakebridge` to the runner (M7) |
| Sampled results mistaken for complete ones | The UI labels each group as "All stored" or "Sample"; per-column counts on sampled runs are shown as lower bounds |
| Load on the source from live comparisons | Aggregates first, JDBC partitioning, off-peak schedules, staged snapshots |
| SQL Server behaviour (collation, trailing spaces, datetime precision) still untested | S2/S6 before the final go/no-go |
| Overlap with what Lakebridge already ships | Differentiate on operations, exceptions and reporting |
| BI APIs differ per tool and change over time | One connector contract; each connector is isolated and tested against a fixed sample model |
| Measure differences caused by model logic, not data | Unfiltered queries as a service principal not subject to RLS; base measures by default, exceptions agreed per measure in the pilot; query and identity recorded with each run |
| The service principal sees all the data in the model | Least-privilege workspace role, a secret in a Databricks secret scope, masking on staged grids like any other result |
| Scope creep from "any source" | Add connectors in order of client demand; the core engine and UI stay unchanged |

## Sources
- Spike evidence: [spike/FINDINGS.md](spike/FINDINGS.md). Build log: [EXECUTION_PLAN.md §6](EXECUTION_PLAN.md)
- [Lakebridge Reconcile Guide](https://databrickslabs.github.io/lakebridge/docs/reconcile/)
- [Lakebridge Reconcile Configuration](https://databrickslabs.github.io/lakebridge/docs/reconcile/configuration/)
- [Lakebridge Running Reconcile](https://databrickslabs.github.io/lakebridge/docs/reconcile/running/)
- [DataComPy docs](https://capitalone.github.io/datacompy/)
- [DataComPy Spark usage](https://capitalone.github.io/datacompy/spark_usage.html)
