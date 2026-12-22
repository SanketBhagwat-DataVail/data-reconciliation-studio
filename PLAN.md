# Data Reconciliation Studio — Final Plan

*A Databricks Apps accelerator for migration and ongoing data validation. Updated 2026-12-17 with Phase 0 spike results ([spike/FINDINGS.md](spike/FINDINGS.md)) and MVP progress ([EXECUTION_PLAN.md](EXECUTION_PLAN.md)).*

## At a glance

**What:** a no-code app on Databricks that proves two copies of data agree. It reports what differs, where, and by how much, then tracks each difference until it is fixed or accepted.

**For whom:** migration QA teams, business analysts and client stakeholders. No notebooks, SQL, CLI or JSON.

**How it works, in five steps:**
1. **Pick two sides**: any source and any target (database, lakehouse table, file, or a Power BI model).
2. **Pick what to check**: row counts, columns, values, totals, or business measures.
3. **Run**: now or on a schedule. Data is compared **where it lives**; nothing is copied just to compare.
4. **Read the verdict**: each check says Passed, Failed, Couldn't compare, or Passed with limits, in plain words.
5. **Investigate and export**: open the differences, search by key, download them, and hand over the evidence for sign-off.

**Under the hood:** two proven open-source engines (Lakebridge, DataComPy), chosen automatically per check. We build the operations layer around them, not a new engine.

**Done:** the Databricks-to-Databricks MVP (M1–M7) with the four verdicts; a SQL Server connection from serverless (S2, on a Fabric stand-in); the Power BI connector's first three slices (PB0–PB2); the Connections spike, type registry, admin screen, connection test, access and the first SQL Server comparison through the app (C0–C5, with spikes S3 source side and S6).
**Now:** Phase 1d, the migration view for the CEO presentation: merged to `main` (pull request #8) and deployed to dev (2026-12-21), waiting for the user's walk-through. **Next:** nothing else is scheduled. Phase 2b stays on hold (user, 2026-12-21) except for its report and trend, which Phase 1d includes. The UI polish is done (Phase 1c, UI0–UI4 ✅, approved by the user 2026-12-21), and so is Phase 2a, Power BI measure checks (PB0–PB6 ✅, 2026-12-18). Further Power BI work should finish before the Fabric trial ends (about 2027-02-12), unless the `MySQL-Team` Azure subscription is approved for a paid capacity first (§1).

## 1. Status

| Area | Status |
|---|---|
| Phase 0 spike, Databricks → Databricks | **Go (provisional).** Both engines correct against the seeded differences at 10M rows |
| Connections screen (Phase 1b, C0–C5) | **Done (2026-12-17).** C0 ✅ (everything runs as the signed-in admin; the connection holds the secret), C1 ✅ (connection type registry for SQL Server and Power BI), C2 ✅ (the screen: add, edit/rotate, archive, as the signed-in admin), C3 ✅ (test connection, with the failing layer named), C4 ✅ (who can compare, granted from the app; the wizard picks SQL Server tables through their connection), C5 ✅ (a SQL Server comparison set up and run entirely through the app; SQL Server sources always use DataComPy) |
| Phase 0 spike, SQL Server source (S2, S3 source side, S6) | **S2 ✅ (2026-12-15)** against a stand-in: a **Fabric SQL database** (`recon_test` in `recon-pb0`, Azure SQL engine, collation `SQL_Latin1_General_CP1_CI_AS`) read from serverless through a UC SQL Server connection signed in as the service principal `recon-studio-pbi`. **S3 source side and S6 ✅ (2026-12-17)**: Lakebridge reads SQL Server through the connection but gives false failures (every `datetime2` differs; NULL rows lost under `lower(trim())`), DataComPy is right, so SQL Server sources always use DataComPy (§8 #15). The stand-in lives on the Fabric trial (ends about 2027-02-12) |
| Cost (S8) | ✅ About 1 DBU (under $0.55 at list price) per 10M-row comparison with either engine; a gate stop about 0.34 DBU (`spike/FINDINGS.md` S8) |
| MVP M1–M7 | ✅ Built and verified in dev, **merged to `main`** with the four verdicts, Phase 1b (C0–C5), Phase 1c (UI0–UI4) and Phase 2a (PB0–PB6) (pull requests up to #6) and the DataComPy default with the SQL Server date-time limit (#7, 2026-12-21). `prod` target validated, not deployed. The 403 page for users without results access is unit-tested only |
| Power BI connector (Phase 2a, PB0–PB6) | **PB0–PB2 ✅** (spike, config contract v2, connector over a UC HTTP connection; grid query equals Spark SQL with 0 differences). **PB3 ✅ (2026-12-17, `222aa84`)**: Gold vs model Passed with 0 differences on 165 cells; seeded differences all found; `Sales YTD` vs base failed as expected; a table newer than the model refresh gave "Couldn't compare". **PB4 ✅ (2026-12-17)**: a measure check is set up, validated, saved and run through the app with no DAX or SQL typed (Passed, 0 differences). **PB5 ✅ (2026-12-17)**: the pilot-style demo (Sales Amount by Month × Region, seeded differences) runs from the app and shows exactly the seeded cells, their differences, hotspots by dimension and the evidence, labelled consumption layer. **PB6 ✅ (2026-12-18, `e97c57d`)**: contract test on recorded Power BI answers, audit of connection use and difference reads, a throttling warning on schedules, the admin guide and rotation runbook; it also fixed DAX errors from the warehouse being misread. The user clicked through the PB4–PB5 screens in a browser on 2026-12-18. Models **without RLS** only for now; RLS needs XMLA from serverless, unproven and set aside (§8 #16) |
| Migration view (Phase 1d) | **Built, deployed to dev and merged to `main` (pull request #8, 2026-12-21).** The plan was approved by the user; the finished result was not reviewed yet. 304 unit tests pass; the demo loop (find missing rows, fix, run again, progress goes up) was run live on dev, and the row counts of all 8 demo tables match an independent SQL comparison. Not tested: a second user with less access, and `prod`. New: two Lakebase tables (`recon.migration`, `recon.migration_item`) and their API; engines, verdict rules, runner job and config format unchanged |
| Azure subscription | **`MySQL-Team`** (0d278517-3a04-476c-b264-a46e353f903d), DatavailDEV directory, Active, "Azure Plan". The user is **Contributor**; no budgets; `Microsoft.Sql` and `Microsoft.Fabric` registered (2026-12-15). Same directory as everything built so far. Nothing created on it. **Owner agreed to the spending, per the user (2026-12-21); the budget alert is still missing, so create nothing yet.** **Proposed (not decided):** an F2 capacity (pausable) for Power BI after the trial, and an Azure SQL database as the lasting SQL Server instance (§8 #1). Until then the Fabric trial (about 2027-02-12) is the deadline |

## 2. Positioning (unchanged, now confirmed by the spike)

We do **not** build a comparison engine. Lakebridge Reconcile and DataComPy are both correct and fast enough. Our product is the **reconciliation operations layer** around them: no-code configuration, validation, versioning, runs and schedules, investigation, exceptions, and client-ready reports. The one comparison we write ourselves is the small keyed join for **measure grids** (§4), because its rules are BI-specific; row-level data always goes through the engines.

Target users: migration QA teams, business analysts and client stakeholders who will not use notebooks, the CLI or JSON files.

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

Today the engines read only Oracle, SQL Server/Synapse, Snowflake, Redshift, Teradata, BigQuery and Databricks, and Lakebridge needs Databricks as the target. Everything else, **on either side**, is read in place by an intake connector at run time; nothing is copied just to compare (§5).

**Semantic models are the consumption layer, not source data (decided).** A semantic model is built from the lakehouse or warehouse and adds business logic (measures, relationships, calendars). It holds aggregated business numbers, not rows, so it is never treated as a system of record. We still include it as a comparison point, because client sign-off happens on report numbers, and model logic is where errors hide when the data underneath is correct.

| Role of the semantic model | When |
|---|---|
| **Target** (most common) | Gold → Power BI model: "the model reports what the lakehouse holds" |
| **Source (reference)** | Only in BI-to-BI migrations, where the old model is the agreed reference, e.g. QlikView (old) → Power BI (new) |
| **Not used** | Engagements that only move data (database → lakehouse) |

Rules:
- **Measure checks complement row checks; they never replace them.** A matching aggregate does not prove every row is right. Full end-to-end validation needs both: row checks from source to Gold, then measure checks from Gold to the model.
- **Label it as what it is.** The wizard, results and client reports call these "Measure check (consumption layer)", never "source data" or "target data", so a matching measure is not read as proof that the data is correct.

### How a user runs a check (the user journey)
1. **New reconciliation**: choose the source and the target. The wizard lists only what the user can read.
2. **Columns and keys**: matched automatically by name and type; the user confirms the key and any tolerances.
3. **What to check**: plain choices only. The engine and storage are decided automatically:

   | The user sees | What it decides internally |
   |---|---|
   | Row counts / Columns / Values row by row / Totals by group / Business measures | Which checks run |
   | "Ignore differences in upper/lower case and spaces?" | `ignore_case` / `ignore_spaces`; routes to DataComPy when needed |
   | "Do you need the full list of differences?" | DataComPy (complete) rather than a sampled list |
   | "Store the values of differences?" (default: yes, masked) | No = keys only |
   | "Keep evidence for sign-off?" | Fingerprints (§5) |
   | Fail if more than …% differ | Pass/fail thresholds |

   Full snapshots are not a wizard option; an admin enables them (§5).
4. **Validate and save**: problems are shown in plain words before anything runs. Saving creates a new version.
5. **Run now or schedule**: live status; email when a scheduled check fails.
6. **Read the verdict**: one line per check, in one of four states:

   | Verdict | Meaning |
   |---|---|
   | **Passed** | Compared fully; within the thresholds |
   | **Failed** | Differences above the thresholds; counts and examples shown |
   | **Couldn't compare** | Stopped, with the reason (e.g. "12 duplicate keys in the source", "column missing in the target") |
   | **Passed with limits** | Within the thresholds, but the comparison had a stated limit, e.g. "detail is a sample", "trailing spaces not compared", "differences below a microsecond not compared" (SQL Server date-times with 7 digits) |

   Each check also shows **what was compared**, for example "orders, 10,010,000 vs 9,995,000 rows, key `order_id`, read 09:14 / 09:14 UTC, Delta version 42".
7. **Investigate and export**: biggest differences first (column hotspots), search by key, download a CSV. Later: assign, resolve, and the client sign-off report.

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
| External sources | UC connection; hashing pushed down to the source | Lakehouse Federation (reads the compared columns into memory, nothing stored) or an existing copy |
| Thresholds | Rows within the threshold pass; rows that breach it move to `threshold_mismatch` | Per-column `abs_tol` / `rel_tol` |
| Support / licence | Databricks Labs: **no SLA**, custom Databricks License (liability capped at $1,000), a release about every 24 days, config and output changes within the last year | Open source library (Apache-2.0, to be confirmed) |

**Conclusion:** both engines stay in the product, and **the user never chooses between them**. **After S6 (2026-12-17), DataComPy is the engine for SQL Server sources and for rows a connector reads**, and measure grids are compared in memory (§4). **Since 2026-12-21 (user decision, §8 #17) DataComPy is the default for every check with join keys, Databricks → Databricks included.** Lakebridge stays for keyless row-hash checks once they are built, for checks that name it and, only after a per-system test like S6, for very large external tables where pushing the hashing down matters. DataComPy is also the engine for fidelity (case and spaces) and complete exception files. It is also the exit path if Lakebridge changes or stalls.

**Lakebridge's limits are never hidden from the user.** Any check that ran on Lakebridge ends at best as "Passed with limits: trailing spaces not compared". If the list of differences is sampled, the verdict says "detail is a sample", and counts per column show as "at least N"; the total mismatch count is exact and is the headline number.

## 4. Design decisions the spike forced

These are now built into the runner (`jobs/recon_runner.py`), so neither engine's quirks reach the user.

1. **Our own column-set diff runs first, in both directions.** Lakebridge's `schema` report misses target-only columns. The runner compares on the **common column set** only and reports extra columns as schema findings.
2. **Duplicate-key gate before any engine.** Neither engine reports duplicates correctly, so the runner counts duplicate keys first. **If any are found, the row-by-row check ends as "Couldn't compare: N duplicate keys in the source/target"** and lists them; it never compares rows by key, because the counts would be wrong. Row counts, columns and totals by group still run.
3. **Aggregates run in our own Spark SQL,** so they work the same way with either engine.
4. **Routing rule:** when space fidelity matters, use DataComPy, because Lakebridge always trims.
5. **The adapter is mandatory.** The UI and results never read Lakebridge tables. Each engine's adapter writes the same normalized rows (verified: identical output for the same difference). Lakebridge's `threshold_mismatch` and `mismatch` rows are added together to give the failing rows. `max_diff` is treated as numeric only.
6. **Idempotent runs:** results are keyed by `run_id`, and serverless auto-retry is disabled (`disable_auto_optimization: true`). Without that, one failed run was written twice and one threshold failure ran the comparison a second time.
7. **The config travels inline, compact and zlib-compressed.** The Jobs API rejects job parameters over 10,000 characters in total; this limit is undocumented. A 60-column config with transformations stays under 5,000 characters.
8. **The Lakebridge version is pinned (`==0.17.0`).** Every upgrade reruns the spike jobs as regression tests against the seed manifest, and an output-schema contract test fails the build on drift.

### Engine routing rule (final)

Applied automatically from the user's answers in the wizard; the engine is never a user choice.

| Situation | Engine |
|---|---|
| Other external databases (Oracle, Snowflake, …; not tested yet) | DataComPy; Lakebridge only for very large tables and only after a test like S6 on that system (§8 #17). Lakebridge's verdict is at best "Passed with limits: trailing spaces not compared" |
| **SQL Server source** | **Decided by spike S6 (2026-12-17): always DataComPy** through the connection's foreign catalog, join keys required. Lakebridge reads `datetime2` as 7-digit text (every timestamp differs) and its `lower(trim())` workaround loses NULL rows. Case and trailing-space options stay off by default; the user turns them on per check |
| Case- or space-sensitive fidelity matters | DataComPy |
| Full exception file required | DataComPy |
| Databricks → Databricks with join keys | **DataComPy** (user decision, 2026-12-21) |
| Keyless row-hash check | Lakebridge, once these checks are built (§7: not started) |
| A check that names Lakebridge | Lakebridge (kept; no screen offers this) |
| Aggregates, schema diff, duplicate gate | Runner (engine-independent) |
| Large tables | Aggregates by partition first, then row-level checks only on the failing partitions |
| Either side read by a row connector (file, app) | DataComPy (it compares in-memory DataFrames; Lakebridge needs tables) |
| Measure check (semantic model on either side) | **In-memory grid compare** (`measure_grid`, user decision 2026-12-17): a keyed join on the dimensions with a tolerance per measure. DataComPy cannot match keys across types (Power BI month = midnight timestamp, Databricks = date), read a blank as zero, or report the model-only "(Blank)" member. Grids are capped at 2M rows, then "use a coarser grain" |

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

### Any source, any target: compare in place (decided)
**Principle: we compare data where it lives and store results, not data.** No copy of the source or target is written just to run a comparison.

Each side, source **or** target, comes in through an **intake connector**. The connector reads the system at run time and hands the engine an in-memory Spark DataFrame, not a staged table. Adding a new system means adding a connector, not changing the engine.

| System kind | How it is read (nothing persisted) | Examples |
|---|---|---|
| Database | Directly. **DataComPy path** (SQL Server, and the default): the connection's foreign catalog reads the compared columns into memory (more source load, nothing stored; one JDBC connection per read, so large-table speed is not yet measured). **Lakebridge path** (not used for SQL Server, §4): row hashing is pushed down to the source through its Unity Catalog connection (`remote_query`), so only hashes and keys travel. Totals by group are pushed down where the federation connector supports it | Oracle, SQL Server, Snowflake, Teradata, BigQuery, Redshift, Databricks |
| File in cloud storage | Read **where the file already is**, through a Unity Catalog volume or external location (S3, ADLS, GCS), with `spark.read` / `read_files` | CSV, Parquet, JSON; Excel and QlikView QVD parsed in memory (open-source Python readers) |
| File in SharePoint / OneDrive | Unity Catalog cannot read these in place. Read through the Microsoft Graph API at run time, or uploaded by the user. **An uploaded file is the source itself** and follows the run's retention period | Finance Excel files, exports |
| Application / API | **Small and medium data:** queried through its API at run time, page by page, into memory. **Large objects** (e.g. millions of Salesforce rows): not read live; use step 2 below and compare against the copy Lakeflow Connect has already ingested | Salesforce, ServiceNow |
| **Semantic model / BI** | The **measure grid** (measures by dimensions) queried through the API at run time; grids are small (≤100k rows per page) and stay in memory | Power BI / Fabric semantic model (DAX through `executeQueries` or XMLA), Qlik Sense (Engine API hypercube), QlikView (QVD or export), Tableau (published data source API), Databricks metric views |

**What is stored per run:**
- **Always:** the run summary, counts per check, pass/fail, and **evidence instead of data**: the queries that were run (SQL/DAX), read timestamps, Delta table versions, the model's last refresh time, row counts and the identity used. The Databricks side stays reproducible through Delta time travel, without a copy.
- **Mismatch records** (the exceptions themselves): keys, column names and differences, **masked**, capped and deleted after a retention period. A **"keys only"** option stores no values at all; investigation then fetches the current values from both sides on demand, with a clear note that they may have changed since the run.
- **Lakebridge's own working data** (its metadata schema and volume) is cleaned up after the adapter reads it.

**Storage escalation order (decided).** When comparing in place is not enough, go down this list and stop at the first step that works:

| Step | What is stored | When |
|---|---|---|
| **1. Compare in place** (default) | Results and evidence only. The Databricks side is reproducible through Delta time travel | Always tried first |
| **2. Reuse an existing copy** | Nothing new. Compare against a copy that already exists, usually the **Bronze** layer of the migration | The source is too large or fragile to read again, and the lakehouse already holds it |
| **3. Fingerprints** | A **salted hash per row with its key**, plus counts and aggregates. **No business values** | Sign-off evidence ("exactly this was compared and it matched"); spotting drift after sign-off by re-hashing the source; lighter repeat runs on large sources (only hashes come back) |
| **4. Full snapshot** (last resort) | A copy of the data | Only when steps 1–3 cannot meet the need: the client contract or regulator requires the actual data as evidence, or a source cannot be read the same way twice (an API with no point-in-time view) and value-level investigation is needed |

**Guardrails for a full snapshot:**
- switched on per definition, with a written reason;
- approved by an admin role;
- deleted automatically after a fixed period: **default 30 days** (user decision); a longer period needs the same admin approval and a reason;
- masked columns stay masked;
- stored in a restricted schema;
- every access audited.

The run evidence records which step was used.

**Fingerprint rules:**
- The salt is per definition, kept in the secret scope and created and read only by the runner job (C0 showed the app cannot write secret scopes), so hashes cannot be matched across clients or guessed from known values.
- Fingerprints follow the same retention and access rules as mismatch records.

Data that exists only inside a BI app (for example a `.qvw` with no QVD output) still needs that tool's export or API, and the export is the source.

**Trade-offs of comparing in place:**
- **The live source is read every run.** Mitigated by push-down (hashes, aggregates), aggregates first, reads split by key range or partition, and off-peak schedules.
- **Both sides are read at slightly different moments.** Mitigated by recording read timestamps and versions as evidence, and filtering both sides to the same business cutoff.
- **Re-investigating an old run sees today's values for non-Delta sources.** That is acceptable for the "keys only" option, which says so. Fingerprints (step 3) show whether a row has changed since the run; a full snapshot (step 4) covers the rare cases where the old values themselves are required.

### Connections: credentials set up in the app (decided 2026-12-15)
**Principle: a new source or target of a supported type needs no code.** An admin adds it in the app, tests it, and grants access; users then pick it in the wizard like any other table.

| Step | What happens |
|---|---|
| 1. Pick the system type | From the connector types we support (SQL Server first, then Power BI, then the rest) |
| 2. Fill in a form | Each connector type declares its fields (host, port, database, login method, secret fields); the form is generated from that declaration |
| 3. Store the credentials | **Databases:** a Unity Catalog connection with a foreign catalog (Lakehouse Federation), which both engines read through; UC holds the password. **APIs** (Power BI, SharePoint, Salesforce): a UC HTTP connection. **The connection itself holds the secret** (user decision after C0, 2026-12-15): the app sends it to the UC REST API as the signed-in admin, never in SQL text; UC stores it, redacts it and checks it at creation. No secret scope, and the app's service principal never holds a connection secret. Secrets are write-only in the app; nothing is kept in code or Lakebase |
| 4. Test connection | A small probe per type (list schemas and read one row, never a full count; a token plus an API ping), reported in plain words: connected, wrong credentials, host not found, network blocked, no permission |
| 5. Grant access | One level, **"can compare"** (user decision, 2026-12-16), given to users or groups from the app: `USE CONNECTION`, plus `USE CATALOG`, `USE SCHEMA` and `SELECT` on the connection's foreign catalog, so its tables browse like any UC table. In prod the runner's service principal also needs "can compare" on each connection |

**Still needs code, once per new system type:** a connector type we have never supported (e.g. Tableau). After that, every instance of it is set up in the app.

**Outside the app:** network access (firewall, IP allow-list, private link) is IT's job; the connection test detects and names it. Creating connections needs UC admin rights (`CREATE CONNECTION`, `CREATE CATALOG`), so the Connections screen is admin-only and acts **as the signed-in user**; regular users only pick connections granted to them.

**Preferred login methods:** service principals or OAuth; personal passwords only when the system offers nothing else. **One service principal per system, read-only** (e.g. `db_datareader`); dev reuses `recon-studio-pbi` for both Power BI and the SQL stand-in, which is not done for clients. Rotating a credential is an edit plus a re-test in the app.

### What can be compared at each layer
Semantic models hold **business numbers** (measures sliced by dimensions), not raw rows, so they are compared at measure level only (§2, consumption layer). The comparison level depends on the pair:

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

The runner queries both sides at that grain at run time (DAX on the model, SQL on Databricks) into memory; nothing is staged. The two grids are compared in memory with the dimensions as the key and a tolerance per measure (§4; not DataComPy, user decision 2026-12-17). A Databricks-side dimension may be a row expression such as `trunc(order_date, 'MM')`, validated like a transform.

**Correctness rules for measure checks:**
- **Same moment on both sides.** An Import-mode model shows the data as of its **last refresh**. The Databricks side is therefore read **with the rows it had at that refresh time** (time travel), not at "now". Without this rule, every load since the last refresh shows up as a false difference. For DirectQuery models, both sides are read at run time.
  - **Pinning (user decision, 2026-12-17):** find the last commit at or before the refresh end (`DESCRIBE HISTORY`), then read the **newest version with the same rows**: later commits that only tidy files (OPTIMIZE, VACUUM, property or constraint changes) are skipped. This matters because Delta refuses time travel past its file retention (7 days) and predictive optimization VACUUMs on its own. If data changed after the refresh, the read stays at the refresh version, and the check ends "Couldn't compare" if that version is past retention.
  - Evidence records the refresh time, the version at the refresh, the version read and the commits skipped.
- **Blank members are findings, not noise.** Facts that don't join to a dimension appear in the model as a "(Blank)" member. It is compared explicitly and labelled "unmatched in model", because it usually means a broken relationship or a missing dimension row.

**Rule: compare unfiltered data (decided).** A measure check compares the source and target data as they are. It does not test filters or row-level security in the semantic model.
- The DAX or Qlik query contains no filters other than those configured identically on both sides.
- The query runs as the connector's **service principal** with a workspace role above Viewer, so RLS does not restrict what it sees. In Power BI, RLS applies only to the Viewer role. But `executeQueries` refuses a service principal on any model that has RLS defined, so for now only models **without RLS** are supported (§8 #16).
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
| The app's own Power BI calls (pickers, model metadata, validation previews, the visibility check) run `http_request` through **the signed-in user's** warehouse session, so Unity Catalog enforces `USE CONNECTION` per user. The ban above covers user-written expressions only | ✅ (PB4) |
| Masking at write; masked columns hashed in the CSV export; guard against formula injection | ✅ (M2/M6) |
| Audit: config versions, runs, cancellations, refused runs and schedules, schedule changes, exports (reads: UC audit, as the user) | ✅ (M7 review) |
| Power BI runs: the grant check at submission also checks the user can use each model side's connection (fail closed); the runner needs `USE CONNECTION` too | ✅ (PB4) |
| Power BI audit: connection use in the wizard, differences and hotspots opened, the connections of each run and schedule | ✅ (PB6) |
| Power BI response shape pinned by a contract test on recorded answers; throttling budget checked when a schedule is saved | ✅ (PB6) |
| **`sandbox.recon_lakebridge` holds raw, unmasked values.** Restricted to the runner identity: `recon-setup` revokes every other direct grant. The catalog owner and catalog-wide grants still reach it; `strict_catalog_check` makes setup fail on them (on in prod) | ✅ (M7) |
| Results readable by the account group `recon-studio-users`; stored values in `recon_mismatch` behind a column mask (`recon-studio-investigators` only, others see `[hidden]`); keys stay visible | ✅ (M7) |
| Credentials only in Unity Catalog connections (the connection holds the secret); write-only in the app, never in code, Lakebase, logs or audit payloads. Connections are created and granted as the signed-in admin; connection create, edit, test and grant are audited | ✅ (Phase 1b, C0–C5) |
| No free-form custom SQL in v1; the AI layer only sees counts, column names and masked samples | Policy |

## 7. Phases

### Phase 0 — Spike
- ✅ S1 seed data (10M rows, 8 kinds of difference plus duplicate keys and an extra target column)
- ✅ S3/S4/S5 Lakebridge from a job, with its outputs mapped
- ✅ S7 DataComPy on serverless
- ✅ S9 support position
- ✅ S2: UC SQL Server connection (OAuth M2M, service principal) to a Fabric SQL database stand-in; `count(*)` from serverless works
- ✅ S3 source side / S6: SQL Server source and collation cases (2026-12-17): DataComPy for SQL Server sources; `datetime2(7)` arrives cut to microseconds, and a pushed-down `=` filter matches case-insensitively
- ✅ S8: about 1 DBU (under $0.55 list) per 10M-row comparison, either engine
- **S10 final go/no-go:** **Go (provisional)** for Databricks → Databricks and for SQL Server on the Fabric stand-in (DataComPy). Final after a check on a real SQL Server (SQL logins, other collations; §8 #1)

### Phase 1 — MVP
| Slice | Status |
|---|---|
| M1 Foundations: repo, DAB, CI, `ReconConfig` contract, DDL | ✅ |
| M2 Runner job, both engines, normalized results | ✅ (Databricks sources) |
| M3 App skeleton, read path, Lakebase, access rule | ✅ |
| M4 Configuration wizard with validation as the user | ✅ |
| M5 Run now, live status, cancel, schedules, failure email | ✅ (receipt of the email not yet verified) |
| M6 Investigation (hotspots, key search, sampled vs complete labels), CSV export up to 100k rows | ✅ |
| M7 Hardening: lock down the Lakebridge schema, column masks, results grants, UI error states, `prod` target, runbook | ✅ (dev; `prod` validated, not deployed) |
| SQL Server source end to end | ✅ through the app in C5 (2026-12-17), DataComPy |
| Keyless row-hash checks (Lakebridge `row`) | Not started |
| Archive a definition from the app | Not started |

### Phase 1b — Connections (decided 2026-12-15; ✅ done 2026-12-17)
- Connector type registry: each type declares its form fields, how its credentials are stored, and its test probe. First types: SQL Server and Power BI.
- Admin Connections screen: add, edit and rotate credentials, test, grant "can compare", create the foreign catalog for databases.
- Wizard lists only the connections the user can compare with.
- ✅ C0 spike: connections, foreign catalogs, grants and tests all run as the signed-in admin; the connection holds the secret.
- ✅ C1 connection type registry (SQL Server, Power BI).
- ✅ C2 admin Connections screen: add, edit and rotate (Unity Catalog requires the secret again on every edit), archive and restore, as the signed-in admin.
- ✅ C3 test connection: runs on save and on demand; a SQL Server failure is narrowed to host name, port or database sign-in.
- ✅ C4 access and the wizard: "can compare" granted and removed from the app; the wizard offers the connections the user can use.
- ✅ C5 SQL Server end to end: set up, validated and run through the app (DataComPy); rotation runbook in docs/RUNBOOK.md §6a.
- **Done when** a SQL Server instance is connected, tested and compared entirely through the app (S2 is already proven by CLI; C5 repeats it through the app and runs S3/S6).
- Slices C0–C5 in EXECUTION_PLAN §3a.

### Phase 1c — UI polish (decided 2026-12-18; UI0–UI4 ✅ 2026-12-21)
- **Goal:** the app should look finished enough to show a client. Today it is usable but looks unpolished.
- **User decisions (2026-12-18):**
  - Scope: the overall look, the reconciliation list, the new-check wizard and the run results page. The Connections, schedule and investigate screens get the same look.
  - Plain CSS with our own design tokens and shared components; no component library and no new dependencies.
  - A Databricks-native look: it should sit naturally next to the workspace UI. It uses a similar visual language only, with no Databricks logo or trademarks.
  - Each slice is done when the user has clicked through it on the deployed app and approved it.
- **Look only:** no API, engine or behaviour changes. Verdict words, "consumption layer" labels and the hidden engine choice stay as they are.
- Slices UI0–UI4 in EXECUTION_PLAN §3b.

### Phase 1d — Migration view (approved 2026-12-21; merged in pull request #8, waiting for the user's walk-through)
- **Goal:** present the app to the CEO as a finished product for a migration project: source against target, how far validation has got, and what still needs work.
- **A migration** groups the tables that move from one system to another, by business area. It adds structure around the checks; the engines and verdicts are unchanged.
- **Screens:** Overview (home, with a full-screen mode), Migrations (Tables, Issues, Report), Reconciliations, Runs, Connections (with the planned systems marked "Planned"). A run has three tabs: Summary, Differences, Evidence and downloads.
- **Add a whole schema:** tables with the same name are paired, a key of one or two columns is suggested, and all the checks are created at once.
- **Report:** printed or saved as a PDF from the browser. It repeats the latest result of each table with its evidence. It is not a sign-off.
- **Honest numbers:** "validated" means Passed or Passed with limits, with the settings the check has now. Tables the user can't read are left out of every count, and the page says so. History comes only from real runs.
- **Left out:** Genie and AI, assigning issues, formal sign-off.
- Build log in EXECUTION_PLAN §3c; demo script in docs/RUNBOOK.md §9.

### Phase 2a — Power BI measure checks (decided; PB0–PB6 ✅)
- Intake-connector framework: one connector contract for the source and target sides, returning in-memory DataFrames and evidence (no staging); Lakebridge working-data clean-up.
- **Measure checks** plus the first semantic-model connector: **Power BI / Fabric**, through a service principal (`executeQueries`). Models with RLS are out of scope until XMLA is proven (§8 #16); the wizard says so plainly.
- ✅ The four verdicts (Passed / Failed / Couldn't compare / Passed with limits) and "what was compared", applied to the existing MVP checks (built 2026-12-14; measure checks get them when they arrive).

### Phase 2b — Operations and sign-off (on hold, user 2026-12-21; order set by the discovery answers)
- Exception assignment and resolution.
- ~~Client validation report~~: a first version is in Phase 1d.
- Storage escalation (§5): "keys only" storage, comparing against an existing copy (Bronze), **fingerprints** for sign-off evidence and drift, and full snapshots behind their guardrails.
- File sources (CSV, Excel, Parquet, JSON, QVD, SharePoint via Graph) *(placement proposed, not yet confirmed)*.
- ~~Trends~~ (Phase 1d); comparison of one run with another; Teams notifications.
- Genie space over the results, then an AI narrative that keeps verified facts separate from hypotheses.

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
| Should non-database sources be supported? | **Yes** (user decision): read in place by an intake connector (§5) |
| Do we copy source or target data to compare it? | **No** (user decision): compare in place, store results and evidence, not data. Mismatch records are masked, capped and retained for a limited time, with a "keys only" option. When that is not enough, escalate in order: reuse an existing copy (Bronze), then fingerprints (salted row hashes, no values), then a full snapshot only as a governed last resort (§5) |
| Are snapshots allowed? | **Only as step 4 of the escalation order** (user decision): written reason, admin approval, 30-day auto-delete, masked columns, restricted schema, audited access (§5) |
| Which semantic-model tool comes first? | **Power BI** (user decision) |
| How does the connector get access in client tenants? | **We provide it** (user decision): a service principal, the API enabled by the tenant admin, and Premium/Fabric capacity |
| Do measure checks test semantic-model filters or RLS? | **No** (user decision). Compare unfiltered source and target data. The service principal runs above Viewer, so RLS does not apply (§5) |
| How are measures with built-in logic (time intelligence, currency) compared? | **At the base measure** (user decision). Exceptions are decided per measure in the pilot (§5) |
| Is a semantic model source data? | **No** (user decision). It is the consumption layer: usually a target, a reference source only in BI-to-BI migrations, compared at measure level, and always alongside row checks, never instead of them (§2) |
| What is the scope: databases only, or end to end? | **Any source to any target, end to end** (user decision): databases, files, lakehouse layers and BI semantic models (Qlik, Power BI, Tableau) on either side (§2, §5) |
| How do we open the conversation? | Three discovery questions first, then a pitch tailored to the answers (Go-to-market) |
| What happens when keys are duplicated? | The row-by-row check ends as "Couldn't compare" and lists the duplicates; other checks still run (§4) |
| Can a Lakebridge check say "Passed"? | Only "Passed with limits", because it never compares trailing spaces (§3) |
| Which moment does a measure check compare? | The model's last refresh. The Databricks side is read with the rows it had then: the newest Delta version with the same rows, skipping commits that only tidy files (user decision, 2026-12-17; §5) |
| How are measure grids compared? | **In memory, not with DataComPy** (user decision, 2026-12-17): a keyed join with per-measure tolerances that matches keys across types, reads blanks as zero and reports "(Blank)" as unmatched in model (§4) |
| Grants model for the results schema? | **One account group** (user decision): `recon-studio-users` reads results; `recon-studio-investigators` also sees stored values (column mask). Applied by the `recon-setup` job (M7) |
| How are credentials for a new source handled? | **In the app, no code** (user decision, 2026-12-15): an admin Connections screen stores them in UC connections (the connection holds the secret), tests them and grants access (§5, Phase 1b) |
| How do users get access to a Power BI connection? | **Unity Catalog HTTP connection** (user decision, 2026-12-15): it holds the service principal's credentials, and a `USE CONNECTION` grant decides who may use it. Verified in PB0 |
| Can the app set up connections as the signed-in admin, and where do their secrets live? | **Yes, all as the admin** (C0, 2026-12-15): connections, foreign catalogs, grants and tests through SQL and the UC REST API. **The connection holds the secret** (user decision): sent through the REST API, never in SQL text, so no secret scope and no service-principal access to secrets |
| Who may compare with a connection? | **"Can compare"** (user decision, 2026-12-16): `USE CONNECTION` plus `USE CATALOG`, `USE SCHEMA` and `SELECT` on its foreign catalog, granted all or nothing from the app (§5) |
| Which engine for SQL Server sources? | **Always DataComPy** (user decision after S6, 2026-12-17); ignore-case and ignore-spaces off by default (§4) |
| What does a comparison cost? | About 1 DBU (under $0.55 at list price) per 10M-row comparison, with either engine; a run stopped at the duplicate-key gate about 0.34 DBU (S8) |

### Open
| # | Question | Owner | Blocks |
|---|---|---|---|
| 1 | Which SQL Server instance for the spike: an existing one or a new Azure SQL DB? Requested from the team (database `recon_test`). **Interim (2026-12-15):** a Fabric SQL database on the trial capacity serves S2/S3/S6 until about 2027-02-12. Still open: a lasting instance after the trial (proposed: an Azure SQL database on the `MySQL-Team` subscription; its owner agreed, per the user, 2026-12-21, but nothing is created before a budget alert exists), and whether results on Fabric (Azure SQL engine, Entra sign-in only) are enough for the go/no-go or a real SQL Server (SQL logins, other collations) is also needed | Team | Final go/no-go, SQL Server in the MVP |
| 3 | Legal review of the Databricks License (AS-IS, $1,000 liability cap) | Legal | First client engagement |
| 4 | Confirm DataComPy's licence (Apache-2.0) | Us | First client engagement |
| 5 | Which client or engagement for the pilot? | Leadership | Phase 2b order |
| 6 | Client data-residency rules for stored mismatch values | Client | Masking defaults, retention |
| 7 | Which LLM endpoint is approved for the AI layer? | Leadership / client | Phase 2b AI |
| 8 | Should DataComPy's `sensitive_columns` handling replace or supplement our masking? | Us | Masking design for connector sides (Phase 2a) |
| 9 | Verify receipt of the failure email from a scheduled run | Us | Closing M5 |
| 10 | Ask the three discovery questions; their answers set the Phase 2b order | Us, with the team or client | Pitch, Phase 2b order |
| 11 | Confirm the pitch line | Sanket | Pitch |
| 12 | Confirm file sources in Phase 2b and app/API sources in Phase 3 | Sanket | Roadmap |
| 13 | Data that exists only inside a BI app (a `.qvw` with no QVD output) needs the tool's export or API; no solution yet | Us | BI-tool sources |
| 14 | ~~Power BI query limits~~: measured in PB0 (2026-12-15): 100k rows, floor(1M / columns) rows, 15 MB; over a limit the answer is HTTP 200 with partial rows and a table error; 120 requests a minute | Us | — (closed) |
| 15 | ~~Default engine for SQL Server sources~~ **Answered 2026-12-17 (S6): always DataComPy** through the foreign catalog; ignore options off by default | Us, from spike S6 | SQL Server in the MVP |
| 16 | Do models with RLS work through XMLA as the service principal from serverless? | Us, a separate spike before the first client model with RLS (set aside in PB0) | Power BI models with RLS |
| 17 | ~~Keep Lakebridge as a second engine?~~ **Answered 2026-12-21 (user): DataComPy is the default** whenever there are join keys. Lakebridge stays for keyless checks once built, for checks that name it, and for very large external tables after a per-system test like S6 (§4) | Sanket | — (closed) |
| 18 | ~~Pin a measure check by the last data-changing commit?~~ **Answered 2026-12-17 (user): yes**, the newest version with the same rows (§5) | Sanket | — (closed) |
| 19 | ~~Compare measure grids in memory instead of with DataComPy?~~ **Answered 2026-12-17 (user): yes**, engine `measure_grid` (§4) | Sanket | — (closed) |
## 9. Risks

| Risk | Mitigation |
|---|---|
| Lakebridge changes its config or output between releases | Pinned version, adapter, contract test, spike jobs as regression tests |
| Lakebridge stalls or loses support | DataComPy is already a full second engine |
| Raw values copied into Lakebridge metadata | Restrict `sandbox.recon_lakebridge` to the runner (M7) |
| Sampled results mistaken for complete ones | Verdict "Passed with limits: detail is a sample"; each group labelled "All stored" or "Sample"; per-column counts shown as "at least N"; the exact total mismatch count is the headline |
| A false "Passed" (a difference the engine cannot see) | Every known blind spot is stated in the verdict (trailing spaces on Lakebridge, the 7th digit of SQL Server date-times); column types are aligned before DataComPy, which alone reports large `BIGINT` values that differ as equal (2026-12-21); duplicate keys stop the key comparison; measure checks compare the same moment on both sides |
| Load on the source from live comparisons | Push-down of hashes and aggregates, aggregates first, reads split by key range or partition, off-peak schedules; then an existing Bronze copy or fingerprints; a full snapshot only as a governed last resort |
| Full snapshots become a habit, so data is copied after all | Escalation order enforced in the wizard (steps 2–3 offered first), admin approval, auto-delete, and the step used recorded on every run |
| SQL Server limits found in S6 (2026-12-17): `datetime2(7)` arrives truncated to microseconds, so a 7th-digit difference cannot be seen; filters follow the source's collation; reads go over one JDBC connection, so large-table speed is unmeasured; tested only on a Fabric stand-in | DataComPy for all SQL Server sources (§4); the microsecond limit is stated in the verdict ("Passed with limits", user decision 2026-12-21); measure a large table and check a real SQL Server (SQL logins, other collations) before the final go/no-go |
| Overlap with what Lakebridge already ships | Differentiate on operations, exceptions and reporting |
| BI APIs differ per tool and change over time | One connector contract; each connector is isolated and tested against a fixed sample model |
| Measure differences caused by model logic, not data | Unfiltered queries as a service principal not subject to RLS; base measures by default, exceptions agreed per measure in the pilot; query and identity recorded with each run |
| The service principal sees all the data in the model | Least-privilege workspace role, the secret held in the UC connection (`USE CONNECTION` grants), grids stay in memory; only masked mismatch records are stored |
| The Fabric trial ends about 2027-02-12, and the SQL Server stand-in and the Power BI test capacity go with it (PB0–PB6 are done) | The owner of the `MySQL-Team` subscription agreed to the spending (per the user, 2026-12-21; §1). Set up the budget alert first, then decide on the replacements. An F2 capacity and an Azure SQL database (proposed) can replace the trial items before it ends; move the model and test data across before about 2027-02-12 |
| Scope creep from "any source" | Add connectors in order of client demand; the core engine and UI stay unchanged |

## Go-to-market

**Pitch line (proposed, not yet confirmed):** "Proof your migrated data is right, from first check to client sign-off, without writing code."

**Discovery before the pitch (decided).** We ask the team or client three open questions first, then pitch only the parts that match their answers:
1. "What's the biggest pain when validating data in a migration?"
2. "When source and target don't match, how do teams usually track those mismatches until they're fixed or accepted?"
3. "What proof do clients usually need before they sign off on go-live?"

| If the answers stress… | Lead with… |
|---|---|
| Effort and slowness of validation | No-code wizard, scheduling, automatic engine choice |
| Tracking mismatches | Investigation, exception workflow (Phase 2b) |
| Client sign-off | Verdicts with "what was compared", fingerprints, validation report (Phase 2b–3) |
| Non-database sources or BI | Any-source intake, Power BI measure checks (Phase 2a) |

## Sources
- Spike evidence: [spike/FINDINGS.md](spike/FINDINGS.md). Build log: [EXECUTION_PLAN.md §6](EXECUTION_PLAN.md)
- [Lakebridge Reconcile Guide](https://databrickslabs.github.io/lakebridge/docs/reconcile/)
- [Lakebridge Reconcile Configuration](https://databrickslabs.github.io/lakebridge/docs/reconcile/configuration/)
- [Lakebridge Running Reconcile](https://databrickslabs.github.io/lakebridge/docs/reconcile/running/)
- [DataComPy docs](https://capitalone.github.io/datacompy/)
- [DataComPy Spark usage](https://capitalone.github.io/datacompy/spark_usage.html)
