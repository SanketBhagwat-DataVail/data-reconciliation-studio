# Data Reconciliation Studio — Execution Plan

*Turns [PLAN.md](PLAN.md) into buildable steps. Created 2026-12-09.*

Each step ends with something that runs and is checked. We do Phase 0 (spike) first; MVP work starts only after the go/no-go.

## 0. Prerequisites (blocking, before any step)

| # | Item | Current state | Action |
|---|---|---|---|
| P1 | Databricks CLI auth | ✅ `target` profile re-authenticated (2026-12-09) | — |
| P2 | Python 3.11+ | ✅ Python 3.12.10 + uv 0.13 (winget). PyPI is very slow on this network | Use `UV_SYSTEM_CERTS=1`, long timeouts |
| P3 | Workspace features | ✅ Unity Catalog (metastore, default catalog `sandbox`), Databricks Apps (19 apps deployed), Lakebase autoscaling projects (`databricks postgres`, 12 projects), SQL warehouses incl. `Serverless Starter Warehouse` | Serverless jobs assumed; confirmed in S4 |
| P4 | SQL Server source | ✅ (interim, 2026-12-15) Fabric SQL database `recon_test` on the trial capacity, reachable from serverless through UC connection `recon_fabric_sqltest` (made by CLI for S2) | The app's own connection is still created **through the app** (Phase 1b, §3a). A lasting instance is needed before the trial ends (about 2027-02-12) |
| P5 | Unity Catalog location | Others create schemas in `sandbox` | Use `sandbox.recon_test` (seed data) and `sandbox.recon_results` (normalized results); confirm CREATE SCHEMA works |
| P6 | Git repo | ✅ `git init` (branch `main`), no remote yet | Add remote |

## 1. Repository layout

```
data-reconciliation-studio/
├─ databricks.yml                 # DAB: jobs, app, schemas, (Lakebase) per target dev/prod
├─ resources/                     # job + app resource YAML
├─ src/recon_engine/              # Python package
│  ├─ models.py                   # ReconConfig (pydantic) = the versioned config contract
│  ├─ validate.py                 # pre-run validation (access, types, key uniqueness, expr check)
│  ├─ runners/lakebridge.py       # ReconConfig -> Lakebridge config -> TriggerReconService
│  ├─ runners/datacompy.py        # ReconConfig -> SparkSQLCompare -> ReportData
│  ├─ adapters/                   # engine output -> normalized Delta schema
│  ├─ connectors/                 # intake connectors (Phase 2): base contract, powerbi.py, files
│  ├─ routing.py                  # engine routing rule
│  └─ type_map.py                 # SQL Server -> Databricks type/collation rules
├─ jobs/recon_runner.py           # Job entry point: (config_version_id) -> run -> write results
├─ app/
│  ├─ backend/  (FastAPI)         # API, OBO auth, Lakebase access, SQL warehouse queries
│  └─ frontend/ (React + Vite)
├─ sql/                           # DDL: Delta results tables, Lakebase schema
├─ spike/                         # Phase 0 notebooks + seed data generators
└─ tests/                         # unit (local Spark/pandas) + integration (workspace)
```

## 2. Phase 0 — Validation spike (2 weeks)

Goal: answer the go/no-go questions in PLAN.md §7 with evidence. All outputs go in `spike/FINDINGS.md`.

| Step | Work | Done when |
|---|---|---|
| S1 | **Seed dataset.** Generate ~10M `orders` + `customers` (Spark + Faker). Write to Databricks (`target`) and load to SQL Server (`source`). Inject a known differences manifest: missing rows both sides, value changes, decimal-scale drift, datetime precision, case/trailing-space variants, duplicate keys, nulls. | Manifest table lists every seeded difference with expected counts |
| S2 | **UC connection to SQL Server** + federation check (`remote_query` preview on). | `SELECT count(*)` from source works from serverless |
| S3 | **Lakebridge manual baseline:** install, hand-write config, run `all` + aggregates via CLI. | Results compared against manifest; record misses |
| S4 | **Lakebridge from a Job with generated config:** Python builds the config and calls `TriggerReconService.trigger_recon`; job on serverless. | No manual CLI steps; `recon_id` captured |
| S5 | **Map Lakebridge output tables:** inspect `lakebridge.reconcile` schemas; draft the adapter mapping. Pin the version. | Mapping doc + a draft adapter that fills the normalized schema |
| S6 | **Collation cases:** test `lower(trim())` transformations vs routing to DataComPy. | Decision recorded per case |
| S7 | **DataComPy on serverless:** `SparkSQLCompare` (`cache_intermediates=False`), per-column tolerances, `ignore_case/ignore_spaces`, `build_report_data().to_dict()`. | Matches manifest; `to_dict()` mapped to normalized schema |
| S8 | **Runtime and cost** at 10M rows for both engines (DBU from `system.billing.usage`). | Numbers in FINDINGS vs agreed budget |
| S9 | **Lakebridge support position** (Labs project, release cadence, issue response). | Written conclusion |
| S10 | **Go/no-go review.** | Decision: Lakebridge primary, or DataComPy primary + federation/staging |

## 3. Phase 1 — MVP (6–8 weeks), slices in build order

Each slice runs end to end (config → run → result visible) before the next one starts.

### M1. Foundations (week 1)
- Repo, DAB with `dev` target, CI (lint, unit tests, `databricks bundle validate`).
- `ReconConfig` pydantic model: source/target, keys, column map, checks, tolerances, thresholds, masking flags, engine override. **This is the central contract.**
- Delta DDL: `recon_run_summary`, `recon_check_result`, `recon_mismatch`, `recon_snapshot`.
- Lakebase schema: `configs`, `config_versions` (immutable JSON), `runs`, `audit_log`.
- **Done:** bundle deploys; tables exist; config round-trips JSON ↔ model with tests.

### M2. Engine runner job (weeks 1–2)
- `jobs/recon_runner.py`: load config version → duplicate-key gate → route → run → adapter → write normalized results + snapshot versions → update run status in Lakebase.
- Checks: row count, schema, aggregates, key-based column compare, tolerances, pass/fail thresholds.
- Stored mismatch cap on the Lakebridge path; full counts always recorded. Masking at write.
- **Done:** one CLI-triggered job run per engine on the spike dataset produces correct normalized rows (integration test against the manifest).

### M3. App skeleton + read path (weeks 2–3)
- FastAPI + React Databricks App, OBO user auth, Lakebase + SQL warehouse resources.
- Screens: Definitions list (latest status) → Run history → Run results (checks, pass/fail).
- **Done:** deployed app shows the M2 runs; a user without table access sees nothing for that table.

### M4. Configuration wizard + validation (weeks 3–5)
- UC browser (catalog/schema/table) as the user; key suggestion (uniqueness profile) and column auto-mapping by name/type.
- Check selection, tolerances, thresholds; filter/transform expressions validated as single read-only expressions (parse + `EXPLAIN` as the user).
- Pre-run validation: access, type compatibility (type_map), key uniqueness.
- Save creates a new immutable config version; audit entry.
- **Done:** a non-technical user creates a check from scratch and runs it without editing JSON.

### M5. Run now, monitoring, scheduling (weeks 5–6)
- "Run now" submits job with `config_version_id`; status polling; retries.
- Schedules as Job schedules per definition; email notification on failure / threshold breach.
- Grant check at submission (runner identity vs requesting user).
- **Done:** scheduled run fires, fails a threshold, sends email, run shows in history.

### M6. Investigation + export (weeks 6–7)
- Mismatch drill-down: filter by column/type, key search, column hotspots; clear "sampled vs complete" labelling per engine.
- CSV export (masked).
- **Done:** a user can find the top mismatching column and its rows for a run and download them.

### M7. Hardening (week 8)
- Audit coverage review, column masks on `recon_mismatch`, error states in UI, `prod` DAB target, runbook.
- **Done:** security checklist (PLAN.md §6) passes item by item.

## 3a. Phase 1b — Connections screen (about 2–3 weeks), slices in build order

**Goal:** a new source or target of a supported type is added, tested and granted entirely in the app (PLAN.md §5, "Connections"). SQL Server is the first real one.

#### C0. Spike (2 days), go/no-go for the design — ✅ 2026-12-15 (046f7e9)
**Result:** connections, foreign catalogs, grants and tests all run as the signed-in admin. Writing to a secret scope does not (no app scope covers secrets), so the **connection holds the secret** (user decision), sent through the UC REST API. The steps below are kept as the record of what was tested.
- Create a SQL Server-type UC connection, a foreign catalog and an HTTP connection with `secret(...)` from the app, **as the signed-in user** (on-behalf-of-user token). Find the scopes the app needs.
- Write a secret to the `recon-studio` scope from the app; confirm the value can never be read back through the app.
- Confirm a non-admin gets a clear refusal, not a partial object.
- **Done when:** a findings section in `spike/FINDINGS.md` records which steps run as the user and which, if any, must run as the app's service principal (PLAN.md §8 question 17).

#### C1. Connector type registry (days 3–5) — ✅ 2026-12-15 (e24dac0)
- One declaration per type: system type, form fields with validation, credential fields (stored in the UC connection's options through the REST API as the admin; C0 decision), test probe, and how it appears in the wizard.
- Types: `sqlserver` (UC connection + foreign catalog) and `powerbi` (UC HTTP connection, reusing the PB0 setup).
- Unit tests: the form schema per type, and that secret fields never appear in any API response.

#### C2. Connections screen (week 2) — ✅ 2026-12-15 (4931411)
- Admin-only page: list connections (from UC, with type, owner, last test result), add, edit, rotate credentials, archive.
- Forms generated from the registry; secret inputs are write-only ("set" / "replace", never shown).
- Created and changed as the signed-in user; missing `CREATE CONNECTION` / `CREATE CATALOG` is shown in plain words.

#### C3. Test connection (week 2) — ✅ 2026-12-15 (e289d27)
- Probe per type, from the app: database = list schemas through the foreign catalog plus a read of **one row** (never `count(*)`, so a test never scans a client's large table); API = token request plus a ping endpoint.
- The Databricks error is the same for a bad host, a blocked port and a wrong database, so the app checks DNS and TCP from its own network to name the failing layer (the app's network is not the warehouse's; the result says so).
- Errors mapped to plain words: wrong credentials, host not found, network blocked or timed out, no permission, feature not enabled (`remote_query`).
- Last test time and result stored in Lakebase; every test audited (no secrets in the payload).

#### C4. Access and the wizard (week 3) — ✅ 2026-12-17 (1cc0429)
- One access level, **"can compare"** (user decision, 2026-12-16), granted and removed as a whole from a "Who can compare with it" panel: `USE CONNECTION` on the connection plus `USE CATALOG`, `USE SCHEMA` and `SELECT` on the whole foreign catalog (`USE CATALOG` alone reads no table).
- Grants run in SQL as the signed-in admin (`SHOW GRANTS` / `GRANT` / `REVOKE`, `sql` scope): the UC permissions REST API needs a `unity-catalog` scope that apps cannot request.
- The wizard lists only connections the user can compare with; foreign catalogs are picked through their connection, and SQL Server system schemas are hidden.
- The runner's grant check (M5) includes the connection. **In prod the runner runs as the deployment service principal, which needs "can compare" on each connection** (docs/RUNBOOK.md §6a).

#### C5. End to end with SQL Server — ✅ 2026-12-17 (ffdc119)
- Connect, test, grant and run a comparison against `recon_test` with no code change. S2 is already proven by CLI against the Fabric SQL stand-in (§6, 2026-12-15); C5 repeats it through the app.
- SQL Server sign-in: the form asks for tenant, client ID and client secret (service principal) or user and password (SQL login), plus trust server certificate; the app maps them to the UC options (`client_id`, `client_secret`, `token_endpoint`, `oauth_scope`, or `user`/`password`). Secrets go through the UC REST API (C0 decision), never as SQL text.
- S3 source side and S6 run here (2026-12-17): settled PLAN.md §8 #15, **SQL Server sources always use DataComPy** (details in spike/FINDINGS.md).
- Rotation runbook for connection credentials.

## 3b. Phase 1c — UI polish (decided 2026-12-18), slices in build order

**Goal:** make the app look finished enough to show a client (PLAN.md §7, Phase 1c).

**Rules for every slice:**
- Look only: no API, backend, engine or config changes, and no new npm dependencies.
- Keep the wording rules: the four verdicts, "what was compared", the "consumption layer" labels, and the engine never shown as a choice.
- Use the Databricks-native visual language: neutral greys, one blue accent, compact but readable density, clear tables. No Databricks logo or trademarks.
- Build on plain CSS: tokens in `styles.css`, shared components in `ui.tsx`. Colours come only from tokens, in light and dark mode.
- Accessibility: WCAG AA contrast, visible focus rings, everything usable by keyboard. Status is never shown by colour alone: verdicts carry a word and an icon.
- Every page has loading, empty and error states.
- **Done when (every slice):** `npm run build` passes, the existing tests pass, the slice is deployed to dev, and the user has clicked through it and approved it in light mode, dark mode and a narrow window (about 1024 px).

**Before UI0:** PB6 is closed ✅. The user clicked through the PB4–PB5 screens on 2026-12-18, before the restyle, and found no problems.

#### UI0. Design tokens and app shell (overall look)
- Tokens in `styles.css`:
  - colours: surfaces, text, lines, an accent, and the verdict colours Passed, Failed, Couldn't compare and Passed with limits;
  - a type scale, a spacing scale, radius, elevation and focus;
  - light and dark sets for all of them.
- Shared components in `ui.tsx`:
  - Button (primary, secondary, danger, quiet);
  - VerdictBadge (word plus icon, one per verdict);
  - Card, PageHeader (title, description, actions, breadcrumbs), Table (sticky header, sortable columns, row hover);
  - Field (label, help, inline error), Select and searchable picker;
  - Notice (info, warning, error), EmptyState, Skeleton/Spinner, Tabs.
- App shell: one top bar with the app name and the signed-in user, navigation between Reconciliations and Connections, and the same page header pattern on every page.
- **Done when:** every page renders inside the shell; no colour is hard-coded outside the tokens (checked with grep); plus the common done-when above.

- **Status: ✅ (2026-12-21).** Deployed to dev and approved by the user. Side navigation (an icon rail below about 1180 px), light/dark/system switch, all pages on the shared `PageHeader`. Text and background token pairs checked for WCAG AA in both modes. The favicon's colour is the one exception to the tokens (it can't read CSS).

#### UI1. Reconciliation list
- A table, one row per reconciliation:
  - name;
  - kind: "Row check", or "Measure check · consumption layer";
  - source → target;
  - latest verdict (VerdictBadge) and when it ran;
  - schedule;
  - a Run button.
- Search by name, and filters by verdict and kind.
- An empty state that points to "New reconciliation", plus loading and error states.
- **Done when:** a user can tell at a glance which checks failed most recently and run one, plus the common done-when.

- **Status: ✅ (2026-12-21).** Deployed to dev and approved by the user (`app/frontend/src/list.tsx`). Newest runs first; result filters with counts; Run per row, with a refusal shown under the row. No API change.

#### UI2. New-check wizard (row checks and measure checks)
- A stepper at the top shows every step, the current one and what's done; the first choice is "Rows of two tables" or "Measure check (consumption layer)".
- The same field layout on every step. Validation messages appear next to the field they're about, not only at the end.
- Pickers can be searched: connection → catalog/schema/table, and workspace → model → columns/measures.
- The review step is a summary card the user can read before saving: sides, keys or grain, measures, tolerances, and the "measure checks complement row checks" note where it applies.
- Back, Next and Save stay visible at the bottom.
- **Done when:** the user creates a row check and a measure check without help; the form still turns every saved config back into the same JSON (the existing round trip); plus the common done-when.

- **Status: ✅ (2026-12-21).** Deployed to dev and approved by the user (`steps.tsx`, `wizard.tsx`, `measure.tsx`). All 15 saved configs open and save with the same settings; five older measure checks also get their workspace and model names filled in (labels only). Fixed on the way: excluding a column that exists on one side only was lost when a check was edited, which could fail its schema check. No API change.

#### UI3. Run results page
- A verdict banner at the top: a large VerdictBadge, the one-line "what was compared", and any limits text ("Passed with limits: …", "Couldn't compare: …").
- Summary tiles: checks, differences and rows compared. Then the checks list, one row per check, each with its verdict.
- Differences table: sticky header, paging, a column filter, and search by key.
- Measure runs:
  - the "consumption layer" notice;
  - the grid view filtered by measure, with differences and %;
  - hotspots by dimension value.
- Evidence in a collapsible panel. The downloads (differences CSV, evidence.csv) sit together in one place.
- **Done when:** the user approves the page on four runs: a `pb5_sales_demo` run (Failed), a Passed run, a "Couldn't compare" run and a "Passed with limits" run; plus the common done-when.

- **Status: ✅ (2026-12-21).** Deployed to dev and approved by the user on four runs, one per verdict (`results.tsx`, `investigate.tsx`, `measure_results.tsx`). Row checks and measure checks now share one page and one differences view. The demo check `orders_within_limits` was added on dev for the "Passed with limits" run. No API change.

#### UI4. Remaining screens and final consistency pass
- Connections (list, add/edit form, test result, "can compare" grants), schedule and investigate: moved onto the shared components.
- One pass over every page for spacing, alignment, wording, and empty and error states.
- **Done when:** no page still uses the old styling; the user approves a full walk-through of the app, from the reconciliation list to a run, then the differences, a download and Connections; plus the common done-when.

- **Status: ✅ (2026-12-21).** Deployed to dev and approved by the user (`connections.tsx`, `schedule.tsx`, `pages.tsx`, `ui.tsx`); the old styles are removed. Connections the app doesn't manage are folded away below its own, removing access asks first, and the engine shows only in a run's evidence. Fixed on the way: the run history counted checks that couldn't be compared as passed; it now says how many failed. No API change.

## 3c. Phase 1d — Migration view (approved 2026-12-21; merged in pull request #8)

| Step | What | Status |
|---|---|---|
| 1 | Demo data: `scripts/demo_data.py` copies 8 `samples.tpch` tables to `sandbox.recon_demo` and plants errors | ✅ |
| 2 | Migrations in Lakebase (`recon.migration`, `recon.migration_item`), rules in `app/backend/migrations.py`, API in `main.py` | ✅ |
| 3 | Overview and menu (`overview.tsx`, `progress.tsx`, `main.tsx`) | ✅ |
| 4 | Migration pages, Run all, Add a whole schema (`migrations.tsx`, `add_tables.tsx`) | ✅ |
| 5 | Run tabs, Runs, Report (`results.tsx`, `activity.tsx`, `report.tsx`, `wording.ts`) | ✅ |
| 6 | Rehearsal on dev | See the notes below |

- **Access:** a migration item is visible only to people who can read both of its tables, like the check itself. A migration with hidden tables can't be removed by someone who can't see them.
- **One place per check:** a reconciliation belongs to at most one migration.
- **Changed settings:** results from an older version of a check no longer count; the table goes back to "Not checked yet".
- **Hiding a check** is reversible (Reconciliations, "Show hidden") and refused while its schedule is on. The 17 checks from earlier phases are hidden on dev, not deleted.
- **Trend:** one point per hour in the first days, then per day. It needs runs in two different hours before it draws.
- **Finding a key for a large table takes time:** 8 tables, the largest 30M rows, took 103 s on the dev warehouse. Rows fill in as they are ready.
- No new npm packages.
- **CSV downloads (user, 2026-12-22):** "Download CSV" on a migration's Tables tab and Issues tab, and on Runs. Each file holds the rows the page shows after its filters. Made in the browser (`csv.ts`), with no server change. The files open in Excel (UTF-8 mark, CRLF lines), formula-like text is defused, and numbers are written raw. Match percentages are rounded down like the page. Each row links back to its run. The PDF stays the report's "Print or save as PDF".
- **Colours (user, 2026-12-22):** Light and Dark only (no "Match system"). Indigo accent and indigo-navy menu; states are deep green (passed), lighter green (passed with limits), amber (couldn't compare), coral (failed) and grey (not checked). Chart colours pass the colour-blindness check in both themes; text meets WCAG AA. The run page falls back to the app's own record for "started by" on older runs.
- **Not done:** the user's walk-through; a second user with less access, in the browser.

## 4. Phase 2 and 3

Planned after the MVP, using the PLAN.md §7 lists: exception workflow, client report, Genie + AI narrative, Teams, trends (Phase 2); sign-off, rule library, ServiceNow/Jira, templates (Phase 3).

**Any-source intake (PLAN.md §5):**
- Phase 2a: the intake-connector framework and the **Power BI connector with measure checks** (§4a).
- Phase 2b: file sources (CSV, Excel, Parquet, JSON, QVD, SharePoint via Graph), placement proposed.
- Phase 3: application sources (Lakeflow Connect), Qlik Sense, QlikView and Tableau. These reuse the same connector contract.

## 4a. Phase 2a — Power BI connector and measure checks

**Goal:** reconcile a business measure between a Power BI / Fabric semantic model and Databricks, or between two Power BI models, at an agreed grain. For example: Revenue by Month × Region, Power BI against Databricks Gold.

**Decided rules (PLAN.md §5, §8):**
- Power BI is the first BI tool.
- We provide the service principal, the tenant settings and the Premium/Fabric capacity.
- Queries run **unfiltered**, as the service principal with a workspace role above Viewer, so RLS does not apply.
- Measures with built-in logic are compared at their **base measure**; exceptions are decided per measure in the pilot.

**Approach (compare in place, PLAN.md §5):** at run time the connector queries the measure grid from each side into an **in-memory DataFrame**; nothing is staged or copied. The runner then compares the two grids in memory, using the dimension columns as the key and a tolerance per measure (not DataComPy; user decision 2026-12-17, PB3). Only results and evidence are stored.

### Prerequisites (we provide them)
| # | Item | Notes |
|---|---|---|
| PB-P1 | Entra ID app registration (service principal) with a client secret or certificate | Secret held in the UC HTTP connection, entered through the Connections screen (decided after C0). The dev scope `recon-studio` was spike-only |
| PB-P2 | Tenant settings: service principals allowed to use Power BI/Fabric APIs; "Dataset Execute Queries REST API" enabled; XMLA read enabled (fallback path) | Tenant admin, scoped to a security group containing the service principal |
| PB-P3 | Test workspace on **Premium/Fabric capacity**, service principal added as **Contributor** | Contributor is the lowest role that bypasses RLS (RLS applies to Viewers only) |
| PB-P4 | Sample semantic model `recon_orders_demo` built on `sandbox.recon_test.orders_target`, with base measures (`Sales Amount`, `Order Count`) and one time-intelligence measure (`Sales YTD`) | Seeded differences come from the existing manifest |
| PB-P5 | Outbound network from serverless and the app to `login.microsoftonline.com` and `api.powerbi.com` | Check serverless egress or network policies |

### Slices (about 4–5 weeks), in build order

#### PB0. Connector spike (week 1), go/no-go for the design
- From a serverless job: get a token (client credentials), list workspaces, models, tables, columns and measures, and run `SUMMARIZECOLUMNS` queries through the **`executeQueries` REST API**.
- Measure and confirm the facts we have not verified yet:
  - limits per query (rows, values, response size) and throttling (429 responses);
  - response shape: `Table[Column]` names, types, BLANK as null;
  - behaviour on Import and DirectQuery models;
  - whether `INFO.*` DAX functions work for metadata;
  - whether a UC HTTP connection can hold the OAuth M2M credentials. If it can, `USE CONNECTION` grants can gate users.
- XMLA: confirm whether it is needed at all. From Linux/Python there is no ADOMD client, so it is a fallback only if `executeQueries` limits block real grids.
- Check that RLS does not apply to the Contributor service principal: compare totals against a Viewer test identity on a model with one RLS role.
- **Done when:** a findings section in `spike/FINDINGS.md` records the limits, the response mapping, the access model chosen (UC connection or secret scope plus an app allow-list), and a go/no-go for `executeQueries` as the primary path.

#### PB1. Config contract (week 1–2)
- `ReconConfig` **schema version 2**: each side becomes a discriminated union.
  - `TableSide`: the current `TableRef`.
  - `PowerBIModelSide`: `connection`, `workspace_id`, `dataset_id`, plus the measures and dimensions to query.
- A new top-level **`measure_check`** block:
  - `dimensions`: pairs of {source column, target column, alias}; the aliases become the join key;
  - `measures`: pairs of {source measure or SQL aggregate, target measure or SQL aggregate, alias, `abs_tol`, `rel_tol`};
  - `blank_equals_zero` (default true).
- The Databricks side of a measure check is a table plus SQL aggregate expressions, validated like transforms. It can also be a metric view.
- v1 configs keep loading unchanged; `config_version` rows are never rewritten.
- **Done when:** unit tests cover parsing, validation, the v1 → v2 round trip and `content_hash()` stability for v1 configs.

#### PB2. Power BI connector (weeks 2–3)
- `src/recon_engine/connectors/base.py`: the contract `read(side, grain) -> (Spark DataFrame, evidence)`, shared by all future connectors. The DataFrame is built in memory (`spark.createDataFrame` from the paged API results) and is never written to a table.
- `src/recon_engine/connectors/powerbi.py`:
  - token handling and the REST client, with retries and backoff on 429;
  - DAX generation: `EVALUATE SUMMARIZECOLUMNS(<dims>, "<alias>", [<measure>], …)`, with **no filters**. Names are checked against the model metadata and escaped (`]` → `]]`, `'` → `''`). A free-form DAX string is never accepted;
  - **paging:** split the query by the values of the first dimension when a grid exceeds the PB0 limit; fail with a clear "use a coarser grain" error if a single slice still exceeds it;
  - type normalisation: dates, decimals, BLANK. Because `SUMMARIZECOLUMNS` drops rows where every measure is blank, `blank_equals_zero` decides how a missing row is read.
- Evidence recorded per side: DAX text, service principal id, workspace and model ids, **the model's last refresh time** (from the refresh history API), query time and row count.
- **Done when:** unit tests cover DAX generation and escaping, response parsing and paging (recorded API responses), and an integration test reads `recon_orders_demo` into a DataFrame with no table written.

#### PB3. Runner: read in place and measure compare (week 3) — ✅ 2026-12-17 (222aa84)
**Result:** Gold vs `recon_orders_demo` Passed (165 cells, 0 differences); the model against itself Passed; a seeded run found 165/165 differing cells, exactly as SQL ground truth; `Sales YTD` vs the monthly sum Failed as expected (base-measure rule confirmed); a table created after the model refresh gave "Couldn't compare". Details in spike/FINDINGS.md (PB3).
- **As built, beyond the spec:** a table-side dimension may be a row expression (e.g. `trunc(order_date, 'MM')`), validated like transforms (PB1 had column names only). Evidence is a JSON column `recon_run_summary.evidence` (job identity, the model's service principal, DAX and SQL, model refresh, Delta versions, rows, times). Mismatch kinds: `measure_mismatch`, `missing_in_source` / `missing_in_target`, `unmatched_in_model`. The difference and percentage are not stored; PB5 computes them from the two values. Concurrent runs adding a results column now retry instead of failing.
- **Two changes accepted by the user (2026-12-17, PLAN.md §8 #18, #19)** are written into the spec below: pinning to the newest version with the same rows, and comparing the grids in memory rather than with DataComPy.

Spec (as built):
- Runner step `read`: for each non-table side, call the connector and keep the DataFrame in memory. **No staging tables.**
- Databricks side of a measure check: run the generated `SELECT <dims>, <aggregates> … GROUP BY <dims>` as a DataFrame, **pinned to the rows at the model's last refresh** for Import-mode models, or to the current version for DirectQuery models (PLAN.md §5, same moment on both sides). The pin is the last commit at or before the refresh end, from `DESCRIBE HISTORY` (`TIMESTAMP AS OF` fails when the refresh is newer than the last commit). The runner then reads the newest version with the same rows, skipping commits that only tidy files (OPTIMIZE, VACUUM, property and constraint changes), because Delta refuses time travel past its 7-day file retention and predictive optimization VACUUMs on its own. Evidence records the refresh time, the version at the refresh, the version read and the commits skipped. If data changed after the refresh and that version is past retention, the check ends "Couldn't compare: model refresh older than the table's history".
- Blank members: the "(Blank)" dimension member from the model is compared explicitly and reported as "unmatched in model".
- Measure checks are compared **in memory** (engine `measure_grid`, not DataComPy): key = dimension aliases, matched across types (a Power BI month timestamp against a Databricks date), `blank_equals_zero`, tolerance per measure, cap 2M rows then "use a coarser grain". The runner writes the normal `recon_check_result` and `recon_mismatch` rows: kind `measure_mismatch` (column = measure alias), the key and both values; the difference and percentage are computed in the app (PB5). Grid rows missing on either side are reported as missing-in-source / missing-in-target.
- The run summary stores the evidence from both sides (queries, timestamps, Delta version, model refresh time, row counts, identity). Only the mismatch records are stored, masked and capped, or keys only when the definition asks for it.
- **Done when:** an integration test against `recon_orders_demo` matches SQL ground truth, for both Databricks ↔ Power BI and Power BI ↔ Power BI (the model compared with itself gives 0 differences). `Sales YTD` compared as a base measure confirms the rule.

#### PB4. Wizard: Power BI side and measure check (weeks 3–4) — built 2026-12-17; screens still to be clicked through in a browser
**Result:** through the app's API, as the signed-in user: the pickers list `recon_pbi` → `recon-pb0` → `recon_orders_demo` and its tables, columns and measures; the PB3 configs validate (165 rows at Month × Region; `Sales YTD` against `sum(amount)` warns "year to date"); a misspelt column and a misspelt measure are both named; `pb4_gold_vs_model` was saved through the app and run from it: **Passed**, 0 differences. Saving it again unchanged gives "no changes". The wizard's form turns every PB3 config back into the same JSON. Details in spike/FINDINGS.md (PB4).
- **As built:** "New reconciliation" first asks what to compare: "Rows of two tables" or "Measure check (consumption layer)". The measure wizard has four steps: what to compare (a Databricks table or another model, against a model), grain (pick model columns; the table column is filled in by name, a date column gets a day/month/quarter/year grain from the column's name, e.g. Month → `trunc(order_date, 'MM')`), measures (model measures; the table side is a picked function and column, e.g. "Sum of amount"; tolerance ± absolute + %), review and save. Nobody types DAX or SQL; an expression the wizard can't show as picks is kept as saved.
- Power BI calls from the app go through the user's own warehouse session (`http_request` on the connection), so Unity Catalog checks `USE CONNECTION` for that user; no app-side allow-list.
- Validation of a measure check: each Databricks table is readable and its grid query runs (`LIMIT 1`); each model is reached through its connection, its columns and measures exist, a one-row `TOPN` preview runs, and its rows at the grain are counted: a note under one query's limit, a warning with the page count above it, an error above 2M rows.
- Time intelligence is spotted from the DAX when the model shows it, else from the name: the service principal gets `Expression` = null from `INFO.VIEW.MEASURES()`, so names (YTD, MTD, QTD, PY, LY…) carry the hint.
- Who sees a measure check: its Databricks tables must be readable **and** each model side's connection usable (one `GET /groups` through it, cached like table probes). A model-only definition is therefore hidden from users without the connection (fail closed). PB5 keeps this rule for results.
- The config's model side may carry `workspace_name` and `dataset_name`, for display only; the ids decide what is read.
- A new side type, "Power BI semantic model": pick the connection, then the workspace, then the model. Workspaces and models are listed through the service principal and only shown to users allowed by the PB0 access model.
- The semantic model is the consumption layer (PLAN.md §2):
  - it is offered as the **target** by default; as the **source** only for BI-to-BI migrations, where the old model is the reference;
  - the check is labelled "Measure check (consumption layer)";
  - when no row check covers the same data, the wizard shows a note: "measure checks complement row checks".
- A measure-check step:
  - pick the measures on each side (Power BI measures from the metadata; SQL aggregates on Databricks);
  - map the dimensions (auto-match by name or similar name);
  - choose the grain;
  - set a tolerance per measure.
  
  Measures that look like time intelligence (names such as YTD/MTD/PY, or `DATESYTD`/`SAMEPERIODLASTYEAR` in their definition when it can be read) show a hint to use the base measure.
- Validation: names exist in the model; a test query runs with a 1-row preview on each side; a grid-size estimate warns before the paging limit.
- **Done when:** a non-technical user creates and saves a Power BI ↔ Databricks measure check without writing DAX or SQL.

#### PB5. Results and evidence in the app (week 4) — built 2026-12-17; screens checked by a server-side render, not yet in a browser
**Result:** the pilot-style demo `pb5_sales_demo` (Sales Amount and Order Count by Month × Region; orders left out of the Databricks side in EAST 2025-03 and WEST 2024-11) was saved and run from the app: **Failed** with exactly those 2 cells per measure. SQL ground truth matches (EAST 2025-03: 53,989 vs 59,939 orders, −11.0%; WEST 2024-11: 59,351 vs 59,969). Hotspots by dimension point to 2025-03 / EAST and 2024-11 / WEST. Details in spike/FINDINGS.md (PB5).
- **As built:** a measure run's page opens with a "consumption layer" notice ("matching measures don't prove that every row is correct; row checks do that"). Its checks are titled "Measure checks (consumption layer)" and named in their own words (e.g. "sales: sum(amount) vs Sales Amount"). The grid view filters by measure, ranks dimension values by differing cells (ties broken by summed |difference|), and lists cells with each dimension as a column, both values, the difference (target − source, computed in decimal by the app) and its % of the source. The list of reconciliations labels measure checks "Measure check · consumption layer".
- The "what was compared" line for measure runs names both sides (the model by name), grid rows, the grain, the measures, the Delta version read (and the version at the model refresh), the model's refresh and the read time.
- Evidence panel: per side, the connection and service principal, or the table and Delta version (with the commits skipped since the refresh), rows, read times, and the DAX or SQL. The job's identity is shown too.
- **Deviation:** the evidence is its own CSV download (`evidence.csv`: side, item, value), next to the differences CSV. Putting it into the differences file would break its one-row-per-difference shape. The differences CSV of a measure run gains `difference` and `difference_pct`.
- Verdicts: measure cells follow the same rules as row-level checks (a stored sample makes "Passed with limits: detail is a sample").
- The access rule was built in PB4 (each model side's connection must be usable, fail closed); runs follow their definition.
- Editing a definition saved outside the wizard fills in the workspace and model names, so later runs show the model by name.
- The run page shows a measure-grid view: differences by dimension value and measure, hotspots by dimension, and filter by measure.
- An evidence panel shows the DAX and SQL queries, the identity, the model's last refresh time, the Delta version and the query times. It is also included in the CSV export.
- Results and reports label measure checks "consumption layer" and keep them separate from row-level results, so a matching measure is never presented as proof that the data is correct.
- **The four verdicts** (Passed / Failed / Couldn't compare / Passed with limits) and the one-line "what was compared", on measure checks **and on the existing MVP checks**:
  - Lakebridge checks: at best "Passed with limits: trailing spaces not compared";
  - sampled detail: "detail is a sample", with per-column counts shown as "at least N";
  - duplicate keys: "Couldn't compare: N duplicate keys" for the row-by-row check (PLAN.md §3–§4).
- The wizard keeps the engine and storage choices internal and shows the plain questions from PLAN.md "How a user runs a check".
- Access rule: a run is visible only if the user can read the Databricks side, **and** has access to the Power BI connection under the PB0 access model. Fail closed.
- **Done when:** the pilot-style demo (Sales Amount by Month × Region, seeded differences) can be shown end to end on the live app.

#### PB6. Hardening (week 5)
- Rotation runbook for the service-principal secret; audit events for connection use and mismatch access.
- Contract test on recorded `executeQueries` responses, so the build fails if the response shape drifts.
- Throttling budget for scheduled runs; documentation for the client's admin (tenant settings, workspace role, capacity).
- **Open from PB4–PB5:** the measure wizard and the measure results page have not been clicked through in a browser yet (the browser tool was unavailable; they were checked through the API and a server-side render). Walk through both: create `pb5_sales_demo`-style check in the wizard, then open its run.
- **Done when:** the PLAN.md §6 security checklist passes for Power BI runs, and the PB4–PB5 screens have been clicked through in a browser.
- **Status: ✅ (2026-12-18).** Built, deployed and checked live (2026-12-17, `e97c57d`); the user clicked through the PB4–PB5 screens in a browser on 2026-12-18 and found no problems.
  - Rotation: RUNBOOK §6a (Power BI part); admin guide `docs/POWERBI_ADMIN.md`.
  - Audit: `connection.use` and `run.differences` events, `connections` on `run.submit` and `schedule.*`; seen in Lakebase.
  - Contract test: `tests/test_powerbi_contract.py` on fixtures recorded with `tests/integration/record_powerbi_responses.py`.
  - Throttling: saving a schedule warns when checks on the same connection starting in the same minute could exceed 120 requests a minute.
  - Found and fixed: on a SQL warehouse `http_request` returns a failed call as a row instead of raising, so wizard DAX errors were misread (`spike/FINDINGS.md` PB6).
  - PLAN.md §6 Power BI rows ✅. Browser walk-through done by the user (the build session's browser tool couldn't connect).

**Docs check, 2026-12-14 (details in `spike/FINDINGS.md`):**
- **`executeQueries` does not accept a service principal on models with RLS or SSO,** even though RLS would not filter it. PB0 must test the alternatives on an RLS model: XMLA as the service principal, or a dedicated Contributor user account.
- The docs say INFO functions and DMVs are not available through `executeQueries`. **Tested otherwise (PB0/PB4):** `INFO.VIEW.*` functions work as the service principal, but a measure's `Expression` comes back null, so time intelligence is recognised by measure name only. The Fabric item-definition API (`getDefinition`) also returns the model, and XMLA is not needed for metadata.
- The documented limits are 100k rows / 1M values / 15 MB per query and 120 requests a minute. These are now built into the connector code.

### Feasibility check before implementation (2026-12-14)

Every step of §4a, checked against the Microsoft docs and against the DatavailDEV tenant and the dev Databricks workspace.

**Already in place:**
| Item | State |
|---|---|
| Fabric + Power BI trial | Active on the user's DatavailDEV account. 59 days left (ends about 2027-02-12). Capacity `Trial-20261214T081735Z…`, Central India |
| Workspace | `recon-pb0` (id `e7e5a1da-8c2a-4301-96f4-94342b269294`) on the trial capacity. Service principal `recon-studio-pbi` added as **Contributor** on 2026-12-14 (REST `POST /groups/{id}/users`, `principalType: App`, object id `0aa6438d-bf43-4c02-8162-d0de6e970465`) |
| App registration | `recon-studio-pbi`, client ID `6b6cfe72-0234-4437-9ebb-9add4d034683`, single tenant. Client secret valid for 90 days |
| Secrets | Databricks scope `recon-studio`: `pbi-tenant-id`, `pbi-client-id`, `pbi-client-secret` (cleaned; values checked without being printed) |
| Probe job | `recon-spike-powerbi` (`spike/powerbi_spike.py`, `resources/powerbi_spike_job.yml`), deployed to dev |
| Connector code | `src/recon_engine/connectors/powerbi.py`, plus 14 unit tests (DAX generation, parsing, paging, limits, HTTP client) |

**Feasibility per step:**
| Step | Feasible? | Evidence | Remaining risk |
|---|---|---|---|
| PB-P1 Service principal | ✅ Verified | Users can register apps; a token was issued for the Power BI API | The secret expires in 90 days; rotation is in PB6 |
| PB-P2 Tenant settings | ✅ Mostly verified | The service principal called the Power BI REST API (`GET /groups`) and the Fabric API (`GET /workspaces`) from serverless: both returned HTTP 200, so service-principal API access is allowed **without an admin change** | The "Dataset Execute Queries REST API" setting is not visible to us; the first grid query confirms it. If it is off, we need the tenant admin |
| PB-P3 Capacity and workspace | ✅ Verified (trial) | The workspace was created on the trial capacity | The trial is **for evaluation only and lasts 60 days**. An F SKU needs an Azure subscription: `MySQL-Team` in DatavailDEV (2026-12-15); F2 proposed; owner agreed, per the user, 2026-12-21; budget alert still missing |
| PB-P3 Service principal as Contributor | ✅ Done 2026-12-14 | The "Add people" dialog accepts names or emails; the docs don't explicitly cover adding a service principal | Low. If the people picker cannot find the app, use the REST call `POST /groups/{id}/users` with `principalType: App` |
| PB-P4 Sample model | ✅ Done 2026-12-14: `recon_orders_demo` published by the service principal through the Fabric item-definition API (no Desktop), job `recon-powerbi-sample-model` | Power BI Desktop is installed. The Databricks connector works with a workspace on AWS; Import mode needs no gateway | Desktop signs in to two tenants: Databricks as datavail.com, Power BI as DatavailDEV. That's fine, but scheduled refresh in the service would need stored Databricks credentials (not needed for the spike) |
| PB-P5 Network | ✅ Verified | Serverless reached `login.microsoftonline.com`, `api.powerbi.com` and `api.fabric.microsoft.com` | — |
| PB0 Grid query (`executeQueries`) | ✅ **Verified 2026-12-14** on `recon_orders_demo`: the service principal's Month × Region grid (165 rows) equals Spark SQL on the same Delta version, 0 differences; so the Execute Queries tenant setting is on | Limits measured 2026-12-15: 100k rows, floor(1M / columns) rows, 15,728,640 bytes; over a limit the answer is **HTTP 200 with partial rows** and a table error (`DaxRowCountNotSupported`, `DaxByteCountNotSupported`). 120 requests a minute, then 429 with `Retry-After: 60` | The connector must treat a table error as a failure (done, with a contract test) and page by values, not rows |
| PB0 Models **with RLS** | ❌ **Not with `executeQueries`** | Docs: service principals "aren't supported for datasets with RLS … or SSO" | **The main design risk.** The alternatives: (a) XMLA as the service principal. Python on Linux has no ADOMD client, so it needs .NET ADOMD (the .NET Core package) through pythonnet on serverless, or a small .NET service; neither is proven yet. (b) A real Contributor user account. Password sign-in is deprecated and blocked by MFA, so it is not recommended. **Decision for the spike: prove (a). If it fails, the MVP supports models without RLS only and documents the limit** |
| PB0 Model metadata | ✅ Verified 2026-12-15 | `INFO.VIEW.MEASURES()` works through `executeQueries` as the service principal, despite the docs. Fabric `getDefinition` returns TMDL or TMSL | No XMLA needed for metadata |
| PB0 UC HTTP connection for credentials | ✅ Verified 2026-12-15 | A `TYPE HTTP` connection with OAuth M2M and `secret(...)` for the client secret; `http_request` reached both `GET /groups` and `executeQueries` (200) | Access to a Power BI connection can be a `USE CONNECTION` grant. The calls run in SQL and return text, so the runner goes through Spark SQL |
| PB1 Config v2 | ✅ Feasible | A code change only; `ReconConfig` is pydantic with a version field | Keep the `content_hash()` of v1 configs stable (tested) |
| PB2 Connector (DAX, paging, evidence) | ✅ Feasible | The pure parts are built and tested; the refresh-history API exists | `SUMMARIZECOLUMNS` drops all-blank rows, which `blank_equals_zero` handles |
| PB3 Runner, in-memory read + DataComPy (as built: in-memory grid compare, see PB3) | ✅ Feasible | The runner and DataComPy are proven (M2, S7). DataComPy compares any Spark DataFrame, and measure grids are small (≤100k rows per page), so `createDataFrame` in memory is fine on serverless | Lakebridge cannot take in-memory DataFrames, so connector sides always route to DataComPy (already the rule) |
| PB4 Wizard | ✅ Feasible | The app's wizard pattern exists (M4) | Listing workspaces and models goes through the UC HTTP connection, so only users with `USE CONNECTION` can list them (PB0 decision); no separate allow-list |
| PB5 Results and evidence | ✅ Feasible | The investigation screens exist (M6) | — |
| Four verdicts on existing checks | ✅ Feasible | The runner already records pass/fail per check, whether the detail is complete or sampled, the engine and the duplicate-gate stop (M2/M6) | A results-schema change (a verdict state plus a limits text) and the UI labels; existing runs map as: failed → Failed; gate stop → Couldn't compare; passed on Lakebridge or sampled → Passed with limits |
| Measure check pinned to the model refresh time | ✅ Feasible | The refresh-history API returns the refresh end time; Delta `TIMESTAMP AS OF` reads that moment | Fails clearly if VACUUM has removed that history (covered by "Couldn't compare"). As built: pinned through `DESCRIBE HISTORY` and the newest version with the same rows (PB3) |
| PB6 Hardening | ✅ Feasible | — | Throttling: the service principal counts as one "user" for the 120 requests a minute, shared by all scheduled runs |

**Blockers outside this plan:**
1. **Azure subscription `MySQL-Team`** (0d278517-3a04-476c-b264-a46e353f903d, DatavailDEV, Active; user's screenshots 2026-12-15). Same directory as everything built so far. Confirmed 2026-12-15: plan "Azure Plan", the user is Contributor on the whole subscription, no budgets, `Microsoft.Sql` and `Microsoft.Fabric` registered by the user (2026-12-15). Owner agreed, per the user, 2026-12-21. Still needed: a budget alert. Create nothing until it exists and the user says so. Proposed, not decided: an F2 capacity for Power BI after the trial, and an Azure SQL database as the lasting SQL Server instance for C5/S3/S6 (PLAN.md §8 #1).
2. **The trial ends about 2027-02-12.** It stops being a hard stop once the F2 capacity and Azure SQL are in place on `MySQL-Team` (owner agreed, per the user, 2026-12-21; budget alert still missing): move `recon_orders_demo` and the SQL test data across before then. PB0–PB6, C5, S3 and S6 were all finished on the trial; without the replacements, later Power BI and SQL Server tests have nowhere to run once it ends.
3. ~~Execute Queries tenant setting~~: on, proven by the first grid query (2026-12-14).

**Verdict:** the Power BI plan can be implemented as written for **models without RLS**. RLS models depend on proving XMLA from serverless, set aside in PB0 for a separate spike before the first client model with RLS (PLAN.md §8 #16). Everything else is either verified or a normal build step.

### Open items to close in PB0
- The access path for models with RLS (see above): set aside; a separate XMLA spike before the first client model with RLS.
- ~~Add the service principal to `recon-pb0` as Contributor~~: done 2026-12-14. The probe job (run 556901297433614) as the service principal lists `recon-pb0` on capacity through both the Power BI and Fabric APIs; no datasets yet.
- ~~`executeQueries` limits and throttling (PLAN.md §8, item 15)~~: measured 2026-12-15 (spike/FINDINGS.md, PB0).
- ~~Model metadata~~: INFO functions and Fabric `getDefinition` both work as the service principal.
- ~~The access model~~: **UC HTTP connection** (user decision, 2026-12-15). Access to a Power BI connection is a `USE CONNECTION` grant; the app makes its Power BI calls as the user, so a user without the grant is refused.
- Whether XMLA is needed at all: only for RLS models now (set aside).

## 5. Decisions needed now

1. **Dev workspace:** ✅ `target` profile, https://dbc-96494b8f-6b86.cloud.databricks.com (workspace 7474645607548631, AWS).
2. **SQL Server for the spike:** an existing instance, or a new Azure SQL DB? **Interim ✅ (user decision, 2026-12-15):** a Fabric SQL database on the trial capacity; a free SQL Server was the fallback if the connection had failed. A lasting instance is still open (PLAN.md §8, question 1).
3. **Lakebase availability:** ✅ project `recon-studio` created (production branch, 0.5–1 CU, scales to zero after 5 minutes).
4. **Frontend stack:** ✅ FastAPI + React (Vite, TypeScript), built into `app/static` and served by FastAPI.
5. **First BI connector:** ✅ Power BI / Fabric. We provide the service principal, tenant settings and Premium/Fabric capacity (PB-P1 to PB-P3). Measure checks run unfiltered (RLS does not apply to the Contributor service principal; models with RLS defined are not supported until XMLA is proven, PLAN.md §8 #16) and compare base measures; exceptions are decided per measure in the pilot.
6. **Connections screen before the SQL Server spike:** ✅ (user decision, 2026-12-15). New sources of a supported type are set up in the app, with no code (§3a).
7. **"Can compare" access level:** ✅ (user decision, 2026-12-16). `USE CONNECTION` plus `USE CATALOG`, `USE SCHEMA` and `SELECT` on the foreign catalog, all or nothing (C4).
8. **SQL Server sources always use DataComPy:** ✅ (user decision after S6, 2026-12-17). Join keys required; ignore-case and ignore-spaces off by default (PLAN.md §8 #15).

## 6. Progress log

**2026-12-09**
- M1 (partial): repo, `pyproject.toml`, `ReconConfig` contract (`src/recon_engine/models.py`), routing rule (`routing.py`), unit tests, DAB `databricks.yml` (target `dev`) — validates.
- S1 (Databricks → Databricks part): `spike/seed_orders.py` job deployed (`recon-seed-orders`, serverless). 100k-row run verified by an independent SQL check: each of the 8 seeded difference types appears exactly 100 times, no overlap; `status` differs 0 times case-insensitively, `customer_name` 0 times after rtrim.
- Tables: `sandbox.recon_test.orders_source`, `orders_target`, `seed_manifest`.
- SQL Server instance requested from the team (database `recon_test`); S2/S3-source/S6 wait on it.
- S1 at 10M rows verified (timestamp generator fixed so every truncation is a real difference).
- **S7 ✅**: DataComPy 1.3.0 on serverless, 16/16 checks match the manifest at 10M rows; per-column `abs_tol` dict, `ignore_case/ignore_spaces`, complete `all_mismatch()` confirmed. Duplicate keys inflate `df1_unique`, which confirms the duplicate gate. Details in `spike/FINDINGS.md`.
- **S3/S4/S5 ✅ (Databricks → Databricks)**: Lakebridge 0.17.0 runs from a job with a config built in code; aggregates and thresholds are correct. Gaps: trailing spaces never detected, duplicate keys silent, target-only columns are not reported by `schema` and crash the `data` report. Output table shapes are mapped for the adapter. Details in `spike/FINDINGS.md`.
- **S9 ✅**: Lakebridge has no SLA, ships under a custom Databricks License (liability capped at $1,000) and releases about every 24 days, with config/output changes in the last year. Acceptable if we pin the version, keep the adapter layer with a contract test, treat DataComPy as the exit path, and get a legal review.
- **S8 ⏳**: run durations recorded (about 1–1.5 min of serverless compute per 10M-row comparison, either engine); DBU numbers wait on billing lag (`spike/s8_cost.sql`).
- Phase 0 status, Databricks → Databricks: **provisional Go**.
- **M2 ✅ (Databricks sources)**: `recon-runner` job (`jobs/recon_runner.py`) runs config → our schema diff → Delta versions → row counts → duplicate-key gate → aggregates → route → engine → thresholds → normalized results in `sandbox.recon_results` (`recon_run_summary`, `recon_check_result`, `recon_mismatch`), idempotent per run_id. Both engine adapters (`src/recon_engine/runners/`) produce identical rows for the same difference; masking verified. 3 integration configs (`configs/`) match SQL ground truth (`tests/integration/README.md`); 37 unit tests.
  - Deviations from plan: run status lives in the Delta `recon_run_summary` until Lakebase arrives in M3; `recon_snapshot` is folded into the summary (source/target Delta version); aggregates run in our own Spark SQL, not Lakebridge, so they work for either engine.
  - Not yet: external (SQL Server) sources, keyless row-hash checks. (Per-run grant check: done in M5.)
  - Security note: Lakebridge's own metadata schema (`sandbox.recon_lakebridge`) stores **raw, unmasked** values. It must be restricted to the runner identity (M7).
- Local dev: `uv sync` works (slow network), unit tests pass, ruff clean.
- Note for configs: use `abs_tol` slightly above 0.01 (e.g. 0.011) for `amount`, to avoid float edge cases on the "within tolerance" bucket.

**2026-12-10**
- **M3 ✅**: app `recon-studio` deployed from the bundle (`resources/app.yml`, `app/`). https://recon-studio-7474645607548631.aws.databricksapps.com
  - FastAPI backend reads results with the user's token (user authorization, scope `sql`) through the Statement Execution API; React screens: reconciliations → run history → run results (checks, stored differences, routing, config).
  - Lakebase schema `recon` (owned by the app's service principal): `definition`, `config_version` (append-only, enforced by trigger), `audit_event` (append-only). Example configs are imported on startup; a changed file becomes a new version.
  - Access: a definition and its runs are shown only if the user can `SELECT` both tables (zero-row probe as the user, cached 60 s; fails closed). A run on an unreadable table returns 404, the same as a missing run.
  - Verified against the deployed app: the 3 definitions list with their M2 runs; run 605982543182670 shows the same checks and counts as `tests/integration/README.md`.
  - Fix found while linking: the runner hashes the canonical config (`ReconConfig.content_hash()`), not the file bytes. The app now uses the same function. The first seed (wrong hashes) stays as v1 of each definition; v2 is current.
  - Access verified on the live app with a temporary service principal that had `SELECT` on `sandbox.recon_results` (it could read all 5 run summaries directly): no table access → empty list, run and definition 404; `SELECT` on the target only → still empty; on both tables → all 3 definitions and the run (200). The principal, its grants and its app permission were removed afterwards.
  - Results tables (`sandbox.recon_results`) need `SELECT` for app users; today only workspace users who already have it can see runs.
- **M4 ✅ (saving; running from the app is M5)**: configuration wizard in the app (`#/new`, and "Edit configuration" on a reconciliation).
  - Steps: tables (catalog → schema → table, listed as the user) → columns and keys (matched by name or similar name, type check, tolerance, mask, optional transforms; key candidates with uniqueness: top 3 counted exactly, others estimated) → checks (row count, schema, row-by-row with case/space options, totals by group, filters, fail thresholds, advanced engine and sample size) → review and save.
  - Validation as the user (`/api/wizard/validate`): config model errors per field, table access, column plan, type compatibility (incompatible kinds are errors unless transformed), every filter and transform planned with `EXPLAIN` against its table, engine routing, and on request exact key duplicates/NULLs on both sides with the filters.
  - Expressions can no longer reach beyond the row: `select`, `read_files`, `secret`, `http_request`, `remote_query`, `ai_*` and reflection functions are rejected (they would run as the runner's identity).
  - Save creates the next immutable version (no-op if unchanged), with an audit event; names are unique and can't change. Definition page lists versions.
  - Verified on the live app: API flow (valid, invalid expression, subquery, taken name, duplicate key, save, unchanged re-save, edit → v2, rename refused) and the UI in a browser (create `orders_ui_demo` through all four steps; edit and re-save gives "no changes", so the form round-trips the config exactly).
  - Demo definitions left in Lakebase: `orders_wizard_demo` (v1, v2) and `orders_ui_demo` (v1). Definitions can't be archived from the app yet.
- **M5 ✅**: Run now, live run status, cancel, schedules with failure email.
  - Run now (`POST /api/definitions/{id}/runs`): re-validates the version as the user (the grant check: both tables readable, config still valid), then the app's service principal starts `recon-runner` (app resource `job`, `CAN_MANAGE_RUN`) with the config inline. A request key per click makes double submits start one run. "Run again" on a failed run reruns that run's version. Audit: `run.submit`, `run.cancel`.
  - Monitoring: the app lists the runner job's recent and active runs (as the app, cached 5 s) and merges them with the results rows: Queued / Starting / Running / Cancelled, runs that died before writing results, who started each run (user or schedule). Pages poll every 5 s while a run is active.
  - Schedules: one job per definition, owned by the app, whose Run Job task starts `recon-runner` with the latest version and `fail_on_breach=true`; the job emails on failure. Stored in Lakebase `recon.schedule`; a new version moves the schedule to it. Presets (hourly, daily, weekdays, weekly) or Quartz cron, any time zone, pause/resume/remove.
  - Runner: `--config-b64` (inline config) and `--fail-on-breach` (fail the job after writing results when a check fails). A run only links to a config version by id if its config hash matches that version.
  - Found in the live test: (1) the Jobs API rejects job parameters over 10,000 characters in total (not documented), so the config travels compact and zlib-compressed (608 characters for `orders_ui_demo`; a 60-column config with transforms stays under 5,000); (2) the Jobs API accepts out-of-range cron fields (minute 99) and the job never fires, so the app checks ranges; (3) DAB drops `max_retries: 0`, and serverless then retried a failed threshold run automatically (a second full comparison); fixed with `disable_auto_optimization: true`.
  - Verified on the live app: Run now → Starting → Running → Failed (10 of 12 checks, same as the data); same request key returns the same run; cancel (Cancelled, and 409 on a finished run, 404 on an unknown one); schedule fired at 13:48 UTC, the runner failed on the thresholds, the schedule job failed (which sends the failure email), and the run shows in history as started by the schedule. After the retry fix, a scheduled run makes exactly one attempt. UI checked in a browser (Run now, live status, cancel, schedule form and panel, list page schedule column).
  - Not verified here: receipt of the failure email (sent by Databricks Jobs to the address on the schedule).
  - `orders_ui_demo` keeps a paused daily schedule as a demo (job `[recon-studio] schedule: orders_ui_demo`).
- **M6 ✅**: investigation and export on the run page.
  - Groups: each (kind, column) of stored differences with its full count from the run's checks, rows stored, and "All stored" / "Sample". A run without the completeness flag (e.g. stopped at the duplicate-key gate) takes it from its groups. Column hotspots, ranked by full count. The engine-specific note explains sampling (Lakebridge: per-column counts on a sampled run are lower bounds).
  - Rows: `GET /api/runs/{id}/differences` (kind, column, exact key value on any key column; parameterized SQL; 50 per page, max 200). Access is the same as the run page: 404 unless the user can read both tables.
  - Export: `GET /api/runs/{id}/differences.csv` with the same filters, streamed in pages of 10,000, at most 100,000 rows; values as stored (masked columns hashed); formula-injection guard; audit `run.export`.
  - Verified on the live app: run 605982543182670 (Lakebridge, complete): `amount` key 1000002 found, CSV of `amount` = 10,000 rows, full export 54,995 rows (9.6 MB, 9 s) with `customer_name` hashed in missing-row payloads; run 264527875943920 (Lakebridge, sampled): `amount` ≥ 10,000 and the other columns marked Sample; gate run 461171619649868 reports complete. UI in a browser: hotspot click → rows, key search `1004` → 1 row and a matching CSV link, Clear, paging (51–100 of 34,894).

**2026-12-14**
- **M7 ✅ (dev)**: hardening.
  - Grants model (user decision): account groups `recon-studio-users` (USE CATALOG, and USE SCHEMA/SELECT/EXECUTE on the results schema) and `recon-studio-investigators`. `recon_mismatch.source_value`/`target_value` carry a column mask (`mismatch_value_mask`): investigators see stored values, everyone else `[hidden]`, NULL stays NULL. Keys stay visible.
  - New job `recon-setup` (`jobs/recon_setup.py`, rules in `src/recon_engine/governance.py`): creates the results tables, applies the grants and mask, revokes every direct grant on the Lakebridge schema and its tables except the owner's, and reports catalog-wide read grants (fails on them when `strict_catalog_check` is true, the prod default). Idempotent; run after each deploy.
  - Found: groups created with the workspace SCIM API are workspace-local and Unity Catalog rejects them (`PRINCIPAL_DOES_NOT_EXIST`). Account groups can be created by a workspace admin through the workspace's account SCIM proxy (`/api/2.0/account/scim/v2/Groups`). A new membership took over 10 minutes to show in `is_account_group_member`.
  - App: a missing results grant returns 403 naming the group, instead of a 502 warehouse error; error titles per status; an error boundary per page; `[hidden]` values shown as a badge with a note. Audit review: added `run.refused` and `schedule.refused` (validation as the user refused); the full list is in `docs/RUNBOOK.md` §7.
  - Bundle: the app's runtime config moved from `app/app.yaml` into `resources/app.yml` (`config`), so it follows the target's variables. New `prod` target (`mode: production`, catalog `recon`): deployed as the deployment service principal itself, because bundles with an app cannot use `run_as`. `bundle validate -t prod` passes; not deployed (no prod workspace yet). The runner now gets `--lakebridge-schema` from the bundle.
  - Runbook: `docs/RUNBOOK.md` (deployment, access requests, incidents, security operations, audit, engine upgrades).
  - Verified in dev: `recon-setup` applied the grants and the mask (Lakebridge schema: no extra grants to revoke; catalog owner is `_workspace_admins_sandbox`, reported). A non-investigator sees `[hidden]` (and NULL where a side is missing); after joining `recon-studio-investigators`, the same rows show values, with `customer_name` still hashed. A new run (497901971971788, Lakebridge) wrote its results to the masked table without errors (delete + append).
  - Not verified live: the 403 page for a user without results access (unit-tested; creating a temporary principal for it was not done). Dev group membership: `sanket.bhagwat@datavail.com` is in `recon-studio-investigators`; `recon-studio-users` has no members yet (dev access comes from owning the schema).
- **S8 ✅**: DBU cost read from `system.billing.usage` (`spike/s8_cost.sql`, now including `recon-runner`). One 10M-row comparison is about 1 DBU, under $0.55 at list price ($0.45/DBU), with either engine: Lakebridge 0.79–1.08 DBU (8 runs), DataComPy 0.86–1.20 (2 runs). A run stopped at the duplicate-key gate costs 0.34 DBU; the run serverless retried automatically (before the M5 fix) cost 1.71. Details in `spike/FINDINGS.md` S8.
- **Four verdicts ✅ (Phase 2a item, applied to the MVP checks)**: `src/recon_engine/verdicts.py`.
  - Per check: Passed / Failed / Couldn't compare / Passed with limits, with a note. Row-level checks on Lakebridge are at best "Passed with limits: trailing spaces not compared"; sampled detail adds "detail is a sample", and per-column counts from a sample read "count is at least N"; the key comparison stopped by duplicates reads "Couldn't compare: N duplicate keys in the source".
  - Per run: the worst check verdict becomes the run's status (`PASSED_WITH_LIMITS`, `NOT_COMPARED` are new values; `--fail-on-breach` still fails only on `FAILED`).
  - Stored by the runner in `recon_check_result.verdict` / `verdict_note` (new columns, added to existing tables by `ResultStore.ensure`, which `recon-setup` runs). Runs written before this get the same verdicts derived in the app; the run list maps an old `PASSED` on Lakebridge or with sampled detail to "Passed with limits".
  - Run page: a verdict badge per check, the notes, and a "What was compared" line (tables, row counts, key, filters, Delta versions, read time, engine).
  - Verified in dev: the gate run 461171619649868 shows "Couldn't compare: 10,000 duplicate keys in the source"; Lakebridge run 497901971971788 shows the limits on every row-level check; a new DataComPy run (413939090876071) stored its verdicts. Not checked in a browser (the API answers and the TypeScript build are checked). No live run passed, so "Passed with limits" on a whole run is covered by unit tests only.
- **PB0 started**: service principal `recon-studio-pbi` added to workspace `recon-pb0` as Contributor (REST, `principalType: App`). Sample model `recon_orders_demo` built and published by the service principal through the Fabric item-definition API, no Desktop (job `recon-powerbi-sample-model`); refresh about 2 s; the Month × Region grid from `executeQueries` equals Spark SQL on the same Delta version (165 rows, 0 differences), and `Sales YTD` at year end equals the year total.

**2026-12-15**
- **PB0 ✅ except RLS** (job `recon-powerbi-pb0-checks`, details in `spike/FINDINGS.md` PB0):
  - Limits: 100k rows, floor(1M / columns) rows, 15,728,640 bytes. Over a limit the answer is HTTP 200 with partial rows and a table error (`DaxRowCountNotSupported` / `DaxByteCountNotSupported`); the connector fails on it (contract test on the recorded shape). Throttling: 120 requests a minute per service principal, then 429 with `Retry-After: 60`.
  - Metadata: `INFO.VIEW.MEASURES()` works through `executeQueries`; Fabric `getDefinition` returns TMDL or TMSL. No XMLA needed except for RLS models.
  - Credentials: a UC HTTP connection (OAuth M2M, `secret(...)`) reaches both the Power BI REST API and `executeQueries` through `http_request`.
  - Not tested: DirectQuery models (the sample is Import), RLS models (set aside by the user).
  - **Access model decided (user): UC HTTP connection**, gated by `USE CONNECTION` grants, instead of a secret scope plus an app allow-list.
- **PB1 ✅**: config contract version 2 (`src/recon_engine/models.py`).
  - A side is a table (unchanged shape, no `kind` field) or a Power BI model (`kind: powerbi_model`, the UC `connection`, `workspace_id`, `dataset_id`).
  - `measure_check`: `dimensions` (alias, plus a column on each side; a model side also names its table), `measures` (alias, a measure name on a model side or a SQL aggregate on a table side, `abs_tol`, `rel_tol`), `blank_equals_zero` (default true).
  - Rules: a model side needs a measure check; a measure check runs no row checks (they default to off), uses no join keys or column mappings, runs on DataComPy, and queries a model side unfiltered; SQL aggregates pass the same read-only expression gate as filters.
  - Version 1 is untouched: a config without v2 features stays `schema_version` 1 even when the field is omitted, and its JSON and `content_hash()` are byte-identical (the hashes of the three example configs are pinned in `tests/test_models_v2.py`).
  - Until PB3/PB4, the runner refused a measure check and the app's validation reported "can't be set up in the app yet". Both now take them (PB3 runner, PB4 wizard).
- **PB2 ✅**: Power BI connector (`src/recon_engine/connectors/`).
  - `base.py`: the connector contract, `read(spark, side, grain) -> SideRead(df, evidence)`, and `grain_for(config, side)` from a measure check. The DataFrame is built in memory; nothing is written.
  - `powerbi.py`: requests go through the UC HTTP connection (`UCConnectionTransport`, `http_request`), or direct OAuth for spikes. Retries on 429/503 (60 s when the transport gives no `Retry-After`) and paces each client under 100 requests a minute.
  - Paging: a count query first; when the grid is larger than one query may return (min(100k, floor(1M / columns)) rows), the rows per value of the first dimension are counted and packed into pages queried with `TREATAS`. A page over the byte limit is split in half. A single value over the limit fails with "use a coarser grain". **The pages must add up to the counted rows, or the read fails**, so a silently cut page can never reach the comparison.
  - Types: dimensions follow their values (dates and times as `timestamp_ntz`, text when mixed); measures are doubles (the API sends JSON numbers).
  - Evidence: connection, workspace and model ids, every DAX query, pages, rows, requests, start and end, and the model's last completed refresh (with a flag when a later refresh failed). The refresh is read before and after; if it changed during the read, the read fails.
  - Found in the live test: `http_request` URL-encodes a `?` in the path, so query strings go in `params`; and a non-2xx answer raises `REMOTE_FUNCTION_HTTP_FAILED_ERROR` instead of returning the status, so the transport reads the status and the service's body from the error.
  - Verified (job `recon-powerbi-read-test`, run 546143608640622): the Month × Region grid with `Sales Amount` and `Order Count` read through the connection equals Spark SQL on Delta version 3 (165 rows, 0 differences); forced paging (5 pages, 9 requests) gives the same grid; the connection carried an 11 MB answer (90,000 rows) in 7.5 s.
  - Dev connection `recon_pbi` created by the test job (owned by the deployer, client secret referenced with `secret('recon-studio', 'pbi-client-secret')`). Grants to users come with PB4/PB5.
- **Azure check**: the first check found no Azure subscription and only one directory (DatavailDEV). Later the same day subscription `MySQL-Team` became visible once the user was given access: Contributor, Azure Plan, no budgets; the user registered `Microsoft.Sql` and `Microsoft.Fabric` (details in PLAN.md §1). The `recon-studio-pbi` client secret expires 2027-03-14; the trial has 59 days left.
- **S2 ✅ on a Fabric SQL stand-in** (no SQL Server instance yet; user decision to try Fabric first, with a free SQL Server as the fallback):
  - Fabric SQL database `recon_test` in `recon-pb0` (item `e9558ec4-1db5-4713-8d79-4d6e7819bd68`; database name `recon_test-e9558ec4-…`; host `…database.fabric.microsoft.com`, port 1433). Collation `SQL_Latin1_General_CP1_CI_AS`. Test table `dbo.spike_orders`, 4 rows (mixed case, a trailing space, `datetime2(7)` values, NULLs). Database user for `recon-studio-pbi` with `db_datareader`.
  - UC connection `recon_fabric_sqltest` (type SQL Server, `OAUTH_M2M`, the service principal's client credentials, scope `https://database.windows.net/.default`) and foreign catalog `recon_fabric_sqltest`. Made by CLI, not the app. The secret was copied from the `recon-studio` scope as a value.
  - Verified on the Serverless Starter Warehouse: `count(*)` = 4; all rows read; the trailing space kept.
  - First S6 signals: `datetime2(7)` arrives cut to 6 fractional digits (`.1234567` → `.123456`); `WHERE customer = 'customer 1'` matched `Customer 1`, so pushed-down filters follow the source's case-insensitive collation.
  - Found: Databricks does not list Fabric SQL database as a federation source, but the SQL Server connector works against it. The docs show the service-principal options only as screen fields; the API names come from its errors (C5 note). The "Azure SQL Database" API permission the docs mention was not needed.
  - Not yet: S3 source side (Lakebridge over JDBC) and S6. The stand-in ends with the trial (about 2027-02-12).
- **C0 ✅** (Phase 1b spike, details in `spike/FINDINGS.md` C0): connections, foreign catalogs, `secret(...)` references (SQL Server and HTTP), grants and tests all run as the signed-in admin through SQL with the existing `sql` scope. The UC REST API works as the user with the new `catalog.connections` scope. Writing a secret can't run as the user (no app scope covers secrets). A principal without `CREATE CONNECTION` gets a clear refusal. UC checks OAuth credentials at creation. The temporary spike endpoint is removed; the app keeps the scopes `catalog.connections` and `catalog.catalogs`.
- **Decision (user): the connection holds the secret.** C1 sends secrets to the UC REST API as the signed-in admin (`catalog.connections` scope), never in SQL text; no secret scope is written by the app.
- **Wizard:** the "Comparison engine" choice is removed from the advanced options (user decision; PLAN.md §2: the engine is never a user choice). A pinned engine in an existing config is kept when it is edited.
- **C1 ✅**: connection type registry (`app/backend/connection_types.py`).
  - One declaration per type: form fields (kind, validation, default, shown only for a sign-in method), the UC connection type and option mapping, the foreign catalog, the test probe (C3) and how it appears in the wizard (C4).
  - `sqlserver`: host, port, database, sign-in method (service principal: tenant, client ID, client secret → `client_id`/`client_secret`/`token_endpoint`/`oauth_scope`, the S2 option names; or SQL login: `user`/`password`), trust server certificate; plus a foreign catalog on the database. Wizard: browse its tables.
  - `powerbi`: tenant, client ID, client secret → a UC HTTP connection to the Power BI REST API (the PB0/PB2 setup). Wizard: a Power BI model side.
  - Builds the request bodies for the UC REST API (connection, foreign catalog), sent as the signed-in admin in C2. An edit without a secret keeps the stored one.
  - **Secrets never come back:** the app shows a connection only through an allow-list of non-secret options. Checked on the workspace's real connections: `recon_fabric_sqltest` and `recon_pbi` are recognised; the system MCP connections are listed as not managed. UC itself returns no secret options.
  - `GET /api/connection-types` serves the form schemas (no values); verified on the live app. 29 unit tests.
- **C2 ✅**: Connections screen (`#/connections`; `app/backend/connections.py`, routes in `main.py`, `app/frontend/src/connections.tsx`).
  - For workspace admins and members of `RECON_CONNECTION_ADMINS_GROUP` (default `admins`); others don't see the link, and the API answers 403.
  - List: every UC connection the admin can see, with type, owner, last test (C3) and archive state; connections the app doesn't manage (e.g. the system MCP connections) are listed but not editable.
  - Add: a form generated from the C1 registry; the connection is created through the UC REST API as the signed-in admin, then for SQL Server its foreign catalog. If the catalog fails, the connection is removed again, so nothing is half-made.
  - Edit and rotate are one action: **Unity Catalog refuses an update without the secret** ("must include the following option(s): client_secret", checked 2026-12-15), so the form always asks for the secret again. Secret inputs are write-only and cleared after each save.
  - Archive and restore: recorded in Lakebase (`recon.connection_meta`); the UC connection and its grants stay, so existing checks keep running. Archived connections are hidden unless asked for, and will leave the wizard's list (C4).
  - UC errors in plain words, with secret values scrubbed: wrong client secret, unknown client or tenant, missing `CREATE CONNECTION` / `CREATE CATALOG`, someone else's connection, name taken. Every create, update, archive, restore and refusal is audited without secrets.
  - Verified on the live app: list and detail (`recon_fabric_sqltest` with its catalog and database, `recon_pbi`), no secret in any answer; create with a wrong secret → "Microsoft Entra rejected the client secret", nothing created; bad form → the field named; editing a connection the app doesn't manage → refused; edit with a wrong secret or without one → refused, and the connection still works (`http_request` 200); archive → hidden from the default list, shown with "archived", restored. Not checked here: a successful create with a real secret through the app (it needs the secret typed in; the same REST call was proven in C0), and the screen in a browser (the TypeScript build passes).
  - Found while testing: the Lakebase pool returns rows as dicts; fixed before sign-off.
- **C3 ✅**: Test connection (`app/backend/connection_test.py`, `POST /api/connections/{name}/test`, a button on the connection page).
  - Runs as the signed-in admin through their warehouse, after every save and on demand. The latest result is kept in `recon.connection_meta` and shown in the list; every test is audited (result and steps, no secrets).
  - SQL Server: list the schemas of the foreign catalog (system schemas such as `sys` and `db_*` skipped), then read **one row** of the first table, `dbo` first. Changed from the planned `count(*)`: a test must not scan a client's large table.
  - **Databricks hides why a SQL Server connection failed**: a wrong host, a blocked port and a wrong database all give the same `FAILED_JDBC.CONNECTION … Failed to connect to the database` (checked 2026-12-15). On that error the app checks from its own network whether the host name resolves and the port answers, and names the layer: host not found; no answer on the port (firewall, IP allow-list, private link); or server reached but the database refused (database name, database user, password). Caveat: the app's network is not the warehouse's, so a server open to one and not the other can be named wrongly; the message then still points at the firewall or the sign-in.
  - Power BI: `GET /groups` through the HTTP connection. Lists the workspaces the service principal can see; none → "add it to the workspaces"; 401/403 → the Fabric tenant setting for service principals. Wrong secret, unknown client or tenant, missing `USE CONNECTION` / `USE CATALOG` and features not enabled are in plain words for both types.
  - Verified on the live app: `recon_fabric_sqltest` → "Connected. Read dbo.spike_orders." (11 s, warehouse start included); `recon_pbi` → "Connected. Workspaces: recon-pb0." (2 s). Throwaway SQL-login connections created through the app, then removed: bad host → "can't be found"; real host, port 1499 → "didn't answer on port 1499"; real host, wrong password → "the server answered, but refused the connection to the database". The list shows the stored results. 13 unit tests (203 in all). Not checked here: the button in a browser (the TypeScript build passes).
- **C4 ✅**: Access and the wizard (`app/backend/connection_access.py`, routes in `main.py`, "Who can compare with it" on the connection page, the source picker in the wizard).
  - **"Can compare" is one access level**, granted and removed as a whole by the signed-in admin: USE CONNECTION on the connection, and for a database connection USE CATALOG, **USE SCHEMA and SELECT** on its foreign catalog. Wider than the C4 line above (USE CATALOG only): USE CATALOG alone lists the catalog but reads no table. The connection signs in as one read-only service principal per system, so this is read on what that sign-in sees. The page lists who holds it, flags partial grants ("missing USE SCHEMA, SELECT") with a button to complete them. A failed grant is taken back, so it is all or nothing. Every grant, removal and refusal is audited.
  - **Grants run in SQL** (`SHOW GRANTS`, `GRANT`, `REVOKE`; `sql` scope). The Unity Catalog permissions REST API answers "does not have required scopes: unity-catalog", a scope apps can't request (checked 2026-12-16). `SHOW GRANTS` names its columns `Principal`, `ActionType`, `ObjectType`. A principal is quoted as an identifier, never pasted raw.
  - **The wizard** offers "From: Databricks" or each connection the user can use: foreign catalogs Unity Catalog lists for them (`include_browse=false`) of a type the wizard browses, not archived. Picking one fixes the catalog; schemas and tables browse like any UC table, with SQL Server's own schemas (`sys`, `db_*`, `guest`, `information_schema`) hidden. The Databricks catalog list leaves foreign catalogs out. The catalogs are read from the REST answer as is: the SDK drops `securable_kind`.
  - **Validation (the grant check, M5)**: a SQL Server source must be read through its own connection's foreign catalog, which the user must be able to use, and is then described as the user like any table. A foreign catalog picked as a Databricks table, or a catalog that isn't the named connection's, is an error. Running or scheduling a SQL Server definition is refused ("can be set up, but not run from the app yet") until the runner reads it in C5.
  - Verified on the live app: `recon-studio-users` given "can compare" on `recon_fabric_sqltest` → USE CONNECTION on the connection and USE CATALOG, USE SCHEMA, SELECT on the catalog in Unity Catalog, listed as complete; an unknown group → "There's no user, group or service principal named …", nothing granted; removed → no grants left. The wizard lists `recon_fabric_sqltest (SQL Server)` and only `dbo`. Validation: the SQL Server source passes the catalog check and reaches column matching; the foreign catalog as a Databricks table and a mismatched connection are refused. Found while testing: the `SHOW GRANTS` column names; fixed before sign-off. 13 unit tests (216 in all). Not checked here: the screens in a browser (the TypeScript build passes); the run refusal live (it needs a saved SQL Server definition).
- **C5 ✅**: SQL Server end to end, with spikes S3 (source side) and S6 (`jobs/recon_runner.py`, `lakebridge_spec.py`, `routing.py`; results in spike/FINDINGS.md).
  - The runner reads a SQL Server source through the connection's foreign catalog (Lakehouse Federation); its database name comes from the catalog, after checking the catalog belongs to the connection the config names. No Delta version is recorded for it. Lakebridge can read it too (`remote_query`, `dialect: tsql`, `uc_connection_name`), proven in S6.
  - **S6 decided PLAN §8 #15: SQL Server sources always use DataComPy.** Lakebridge reads `datetime2` as 7-digit text, so every timestamp differs, and its `lower(trim())` workaround reports NULL rows missing on both sides. DataComPy was right strict and case/space-insensitive. Join keys are required and a pinned `lakebridge` engine is refused for SQL Server. Ignore options stay off by default (user's decision, 2026-12-17).
  - The app's refusal to run SQL Server definitions (C4) is gone.
  - Rotation runbook and the runner identity's access: docs/RUNBOOK.md §6a. In prod the runner runs as the deployment service principal, which needs "can compare" on each connection.
  - Verified: the four S6 runs on `recon-runner` (table above, in FINDINGS); then through the app, as the signed-in user: validate → DataComPy ("sqlserver source: compared with datacompy"), save (`c5_sqlserver_orders`), Run now → the run page shows `customer` differing on orders 1 (case) and 2 (trailing space), order 5 missing in the source, `datetime2` values equal; row count 4 vs 5. 220 unit tests. Not checked here: the screens in a browser; a large table (the federated read is one JDBC connection); a real SQL Server (SQL logins, other collations).

- **Open decisions settled (user, 2026-12-21)**, built on branch `engine-default-and-limits` (`9e0a23a`), deployed to dev and merged to `main` (pull request #7):
  - **DataComPy is the default for every check with join keys** (`routing.py`, PLAN §8 #17). Lakebridge stays for checks that name it, for keyless checks once built, and for very large external tables after a per-system test. Three existing dev checks change engine; `orders_within_limits` goes from "Passed with limits" to "Passed" without a data change (spike/FINDINGS.md).
  - **Type alignment before DataComPy** (`align.py`): large `BIGINT` values compare exactly (DataComPy alone reported a false match), and the same value held as text, struct or map no longer fails.
  - **SQL Server date-times with 7 digits** end at best as "Passed with limits: differences below a microsecond not compared" (`precision.py`): the column, the rows check, totals and join keys that use them.
  - **Production:** wait for a workspace. Readiness checklist in docs/RUNBOOK.md §2. The bundle still includes the spike and seed jobs in `prod`; leave them out before the first deployment.
  - **Azure:** owner agreed, per the user, 2026-12-21; budget alert still missing; create nothing yet.
  - 296 unit tests; trial runs on dev for the three checks, a table of mixed types and a SQL Server check.

- **Phase 1d, migration view (2026-12-21)**, built by the UI/UX session on top of `4ec627f`; deployed to dev and merged to `main` in pull request #8 (`fda931e`, merge `3cdb6ac`):
  - Done: the screens, API and demo data in §3c; 304 unit tests, ruff and tsc pass; main screens checked live in light and dark mode, at 1024 px and in full screen, plus the PDF report.
  - Demo loop on dev: orders fixed, rerun Passed in 74 s, progress 75% to 87%. Latest results: 6 Passed, 1 Passed with limits (Order lines), 1 Failed (Products, planted error left open).
  - Also changed: column names ending in "key" count as key candidates, and a two-column key can be suggested. Order lines gets `l_orderkey, l_linenumber`, checked live on dev (2026-12-22).
  - Checked 2026-12-22: the app's missing, extra, changed and matching row counts equal a plain-SQL full outer join on all 8 demo tables (43.3M rows); the browser's "leave site?" warning holds the page while "Run all" starts the checks. The demo is reset to its starting state (orders broken: 75%, Orders and Products Failed).
  - Open: the user's walk-through; a second user with less access, before any client data is shown; a daily schedule for the demo checks (user to decide); removing the hidden throwaway migration "Schema import test" and its 2 checks from dev.

## 7. First execution session (proposed)

1. P1–P2: re-auth the CLI, install Python + uv.
2. P6 + M1 skeleton: `git init`, repo layout, `databricks.yml`, `ReconConfig` model with tests.
3. S1: seed data generator for the target side.
