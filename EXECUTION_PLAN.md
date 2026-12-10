# Data Reconciliation Studio — Execution Plan

*Turns [PLAN.md](PLAN.md) into buildable steps. Created 2026-12-09.*

Each step ends with something that runs and is checked. We do Phase 0 (spike) first; MVP work starts only after the go/no-go.

## 0. Prerequisites (blocking, before any step)

| # | Item | Current state | Action |
|---|---|---|---|
| P1 | Databricks CLI auth | ✅ `target` profile re-authenticated (2026-12-09) | — |
| P2 | Python 3.11+ | ✅ Python 3.12.10 + uv 0.13 (winget). PyPI is very slow on this network | Use `UV_SYSTEM_CERTS=1`, long timeouts |
| P3 | Workspace features | ✅ Unity Catalog (metastore, default catalog `sandbox`), Databricks Apps (19 apps deployed), Lakebase autoscaling projects (`databricks postgres`, 12 projects), SQL warehouses incl. `Serverless Starter Warehouse` | Serverless jobs assumed; confirmed in S4 |
| P4 | SQL Server source | ❌ No SQL Server UC connection exists (only system HTTP/MCP connections) | Provision SQL Server reachable from AWS workspace + create UC connection |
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

## 4. Phase 2 and 3

Planned after the MVP, using the PLAN.md §7 lists: exception workflow, client report, Genie + AI narrative, Teams, trends (Phase 2); sign-off, rule library, ServiceNow/Jira, templates (Phase 3).

## 5. Decisions needed now

1. **Dev workspace:** ✅ `target` profile, https://dbc-96494b8f-6b86.cloud.databricks.com (workspace 7474645607548631, AWS).
2. **SQL Server for the spike:** an existing instance, or a new Azure SQL DB?
3. **Lakebase availability:** ✅ project `recon-studio` created (production branch, 0.5–1 CU, scales to zero after 5 minutes).
4. **Frontend stack:** ✅ FastAPI + React (Vite, TypeScript), built into `app/static` and served by FastAPI.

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

## 7. First execution session (proposed)

1. P1–P2: re-auth the CLI, install Python + uv.
2. P6 + M1 skeleton: `git init`, repo layout, `databricks.yml`, `ReconConfig` model with tests.
3. S1: seed data generator for the target side.
