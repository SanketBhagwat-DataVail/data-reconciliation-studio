# Data Reconciliation Studio

[![CI](https://github.com/SanketBhagwat-DataVail/data-reconciliation-studio/actions/workflows/ci.yml/badge.svg)](https://github.com/SanketBhagwat-DataVail/data-reconciliation-studio/actions/workflows/ci.yml)

Data Reconciliation Studio is an accelerator for validating data during migrations, and on an ongoing basis, on Databricks.

It does not include a new comparison engine. It wraps two existing ones, **Databricks Labs Lakebridge Reconcile** and **DataComPy**, behind a single config contract. You describe a reconciliation once and the runner chooses the engine. The results land in one normalized set of Delta tables, whichever engine ran. A Databricks App sits on top of this so analysts can configure, run, investigate and report without touching notebooks or JSON. Today the app lists reconciliations, their run history and each run's checks, has a wizard to create or edit a reconciliation, and runs them on demand or on a schedule.

**Status:** Phase 0 (the validation spike) has a provisional **Go** for Databricks → Databricks. Milestone M2 (the engine runner job) works for Databricks sources. M3 (the app skeleton and read path), M4 (the configuration wizard) and M5 (run now, monitoring, schedules) are deployed. SQL Server sources and the mismatch drill-down are not built yet. See [EXECUTION_PLAN.md](EXECUTION_PLAN.md#6-progress-log) for progress.

## How it works

```
ReconConfig (JSON) ─► recon-runner job
   load + validate config
   schema diff (ours) ─► snapshot Delta versions ─► row counts
   duplicate-key gate  (stops the column comparison if keys are not unique)
   aggregates          (our own Spark SQL, so they work with either engine)
   route ─► Lakebridge or DataComPy ─► engine adapter
   threshold evaluation
   ─► sandbox.recon_results.{recon_run_summary, recon_check_result, recon_mismatch}
```

- A `FAILED` status is a data finding, and the job still succeeds. An `ERROR` (an exception) is recorded in the run summary and then fails the job.
- Results are idempotent per `run_id`, so a retried task overwrites its own rows.
- Values in columns listed in `masked_columns` are stored as SHA-256 hashes.

### Engine routing ([routing.py](src/recon_engine/routing.py))

With `engine: "auto"` (the default):

| Situation | Engine |
|---|---|
| A SQL Server source (always; join keys required) | DataComPy, through the connection's foreign catalog |
| Join keys are set | DataComPy |
| No join keys | Lakebridge (keyless row-hash checks, not in the runner yet); `ignore_case` / `ignore_spaces` are ignored, with a warning |

A config that names `"engine": "lakebridge"` keeps it (Databricks sources only).

DataComPy covers the two main Lakebridge gaps: it supports case- and space-insensitive comparison, and it returns complete mismatch output where Lakebridge returns samples. That is why it is the default. Lakebridge is kept for keyless row-hash checks, and for very large external tables once it has been tested on that system. For SQL Server sources it gave false failures in spike S6 (every `datetime2` value differed; NULL rows were lost by case-insensitive transformations), so they always use DataComPy. Details are in [PLAN.md](PLAN.md#2-verified-baseline-docs-checked-december-2026) and [spike/FINDINGS.md](spike/FINDINGS.md).

## The app

The `recon-studio` Databricks App ([app/](app/)) shows reconciliations with their latest result, a reconciliation's run history and versions, and one run's checks. A four-step wizard (tables, columns and keys, checks, review) creates a reconciliation or saves a new version of one, validating everything as the user first: table access, column types, every filter and transform (planned with `EXPLAIN`), and optionally key uniqueness on the data.

**Run now** starts the runner job for the latest version (or, from a run, "Run again" with that run's version). The run history shows queued and running runs live, who or what started each one, and lets you cancel an active run. A **schedule** (one per reconciliation: hourly, daily, weekdays, weekly or a Quartz cron, in any time zone) runs the latest version and emails chosen addresses when a run fails a check or stops with an error.

**Verdicts.** Each check ends Passed, Failed, Couldn't compare (with the reason, e.g. duplicate keys) or Passed with limits (e.g. "trailing spaces not compared" on Lakebridge, "differences below a microsecond not compared" on SQL Server date-times with 7 digits, "detail is a sample"), and the run takes its worst check's verdict. The run page also says in one line what was compared: tables, row counts, key, filters, Delta versions, read time and engine.

**Investigating a run.** A run's page lists the columns with the most differences and every kind of difference (value differs, missing on either side, duplicate key) with its full count from the checks and the rows stored. Clicking one shows its rows, filterable by kind, column and an exact key value, 50 to a page. **Download CSV** exports the rows matching the filters (up to 100,000). Each run and each group says whether its stored rows are complete or a sample: Lakebridge stores up to the sample cap per kind of difference, so its per-column counts on a sampled run are lower bounds (shown as "≥"). DataComPy stores up to the cap per column, or everything with `full_detail`.

- **Who sees results.** Reading results needs membership of the account group `recon-studio-users` (`SELECT` on the results schema). Stored difference values are behind a column mask: only `recon-studio-investigators` see them, everyone else sees `[hidden]`. Keys, columns and counts stay visible. The `recon-setup` job applies these grants, and the app explains a missing grant instead of failing. Operations are covered in [docs/RUNBOOK.md](docs/RUNBOOK.md).
- **Identity.** Every read of results runs as the signed-in user (Databricks Apps user authorization, scope `sql`), so Unity Catalog grants apply. A reconciliation, and its runs, appear only if the user can `SELECT` both compared tables. The app tests this with a zero-row query as the user and caches the answer for 60 seconds.
- **Running.** Every run is a run of the `recon-runner` job, under that job's own identity. The app's service principal can start and cancel its runs (`CAN_MANAGE_RUN`, an app resource). Before starting a run or saving a schedule, the app checks again, as the user, that they can read both tables and that the config is still valid against them. Nobody can use the runner's access to compare tables they can't read themselves.
- **Schedules** are one small job per reconciliation (`[recon-studio] schedule: <name>`), owned by the app's service principal and shared read-only with whoever set it. Its only task is a Run Job task that starts `recon-runner` with the reconciliation's latest config, with `fail_on_breach=true` so that a failed check fails the job and its failure email goes out. Saving a new version moves the schedule to it. Change schedules in the app; edits made in Jobs are overwritten.
- **Config transport.** The app passes the config to the job inline, compacted and zlib-compressed (`config_b64`). The Jobs API rejects job parameters over 10,000 characters in total, which leaves room for configs of roughly 30 kB of JSON; larger ones are refused with a message.
- **App state** lives in Lakebase (project `recon-studio`, schema `recon`): definitions, immutable config versions, schedules and an audit log (including run submissions, cancellations and schedule changes). The app's service principal creates and owns the schema on startup.
- **Linking runs.** A run belongs to a config version through `config_version_id` or, for runs started from a file, through `config_hash` (the SHA-256 of the canonical config JSON, `ReconConfig.content_hash()`).
- The configs in [configs/](configs/) are imported as examples on startup. A changed file becomes a new version.

Build and deploy:

```bash
python scripts/build_app.py          # frontend -> app/static, engine + example configs -> app/
databricks bundle deploy --profile target
databricks bundle run recon_setup --profile target    # grants, value mask, Lakebridge lock-down
databricks bundle run recon_studio --profile target
```

## Repository layout

| Path | Contents |
|---|---|
| [src/recon_engine/](src/recon_engine/) | Python package: `models.py` (the `ReconConfig` contract), `plan.py`, `checks.py`, `routing.py`, `results.py` (Delta results store), `spark_ops.py`, `lakebridge_spec.py`, `runners/` (engine adapters) |
| [jobs/recon_runner.py](jobs/recon_runner.py) | Entry point for the `recon-runner` job |
| [app/](app/) | Databricks App: FastAPI backend (`app/backend/`) and React frontend (`app/frontend/`) |
| [scripts/build_app.py](scripts/build_app.py) | Builds the app bundle (frontend, engine package, example configs) before deploy |
| [configs/](configs/) | Example `ReconConfig` files, used as integration test cases |
| [resources/](resources/) | Bundle resources: runner, seed data and spike jobs, and the app |
| [databricks.yml](databricks.yml) | Databricks Asset Bundle, target `dev` |
| [spike/](spike/) | Phase 0 spike scripts, a 10M-row seed data generator, cost SQL and [FINDINGS.md](spike/FINDINGS.md) |
| [tests/](tests/) | Unit tests (local), plus the [integration test procedure](tests/integration/README.md) (workspace) |
| [PLAN.md](PLAN.md) / [EXECUTION_PLAN.md](EXECUTION_PLAN.md) | Product strategy and the build plan |

## Config example

```json
{
  "name": "orders_gate",
  "source": {"catalog": "sandbox", "schema": "recon_test", "table": "orders_source"},
  "target": {"catalog": "sandbox", "schema": "recon_test", "table": "orders_target"},
  "join_keys": ["order_id"],
  "checks": {"aggregates": [
    {"function": "sum", "columns": ["amount"], "group_by": ["region"]},
    {"function": "count", "columns": ["order_id"]}
  ]},
  "tolerances": [{"column": "amount", "abs_tol": 0.011}]
}
```

Other fields include `column_mapping`, `exclude_columns`, `source_filter` / `target_filter`, `options` (`ignore_case`, `ignore_spaces`), `thresholds` (maximum mismatch, missing-row and row-count-difference percentages), `masked_columns`, `engine`, `mismatch_sample_cap` and `full_detail`. The full contract is in [models.py](src/recon_engine/models.py).

## Getting started

Requirements: Python 3.11+, [uv](https://docs.astral.sh/uv/), and the Databricks CLI authenticated to a workspace with Unity Catalog and serverless jobs.

```bash
# Local: install and run unit tests (the engines are not needed locally)
uv sync
uv run pytest
uv run ruff check .

# Workspace: deploy the bundle
databricks bundle validate
databricks bundle deploy

# Seed the 10M-row test tables (sandbox.recon_test)
databricks bundle run recon_seed_orders

# Run a reconciliation
databricks bundle run recon_runner \
  --params "config_path=<bundle files path>/configs/orders_datacompy.json"
```

Before you deploy elsewhere, change `workspace.host` in [databricks.yml](databricks.yml) to point at your workspace. The bundle variables `catalog`, `schema`, `results_schema` and `seed_rows` default to `sandbox` / `recon_test` / `recon_results` / 10M. To check the results of a run, compare them against the expected values in [tests/integration/README.md](tests/integration/README.md).

Engine versions are pinned in the runner job environment: `datacompy==1.3.0` and `databricks-labs-lakebridge==0.17.0`, on serverless environment v4. The pins are on purpose: Lakebridge changes its config and output formats between releases, and the type rules in `align.py` were written for DataComPy 1.3.0.

## Known limits and security notes

- Lakebridge does not detect trailing-space differences, and it ignores duplicate join keys without any warning. The duplicate-key gate and DataComPy routing exist because of these gaps.
- Lakebridge stores **raw, unmasked values** in its own metadata schema (`sandbox.recon_lakebridge`). `recon-setup` revokes every grant on it except the owner's (the runner identity). The catalog's owner and catalog-wide grants still reach it; in prod, `recon-setup` fails if such grants exist.
- The runner job has automatic retries off (`disable_auto_optimization: true`): serverless otherwise retries a failed task, and a failed threshold would rerun the whole comparison. Use "Run again" for a transient error.
- A schedule is checked against the user's grants when it is saved, not at each scheduled run. If that user later loses access, the schedule keeps running until someone changes or removes it.
- Schedule jobs belong to the app's service principal. Deleting the app leaves them behind; remove them in Jobs.
- Masked columns are hashed (SHA-256, unsalted) when the runner writes them, so the app and its CSV export never hold the raw value. An unsalted hash of a low-variety value (a status, a short code) can be reversed by guessing; the column mask on `recon_mismatch` (investigators only) is the protection for those.
- CSV export: cells that start with `=`, `+`, `-`, `@`, tab or carriage return get a leading `'` so spreadsheets don't run them as formulas; plain numbers such as `-5` are left as they are. Each export is recorded in the audit log (`run.export`, with its filters and row count).
- Join keys are never masked: everyone in `recon-studio-users` can read `key_json`.
- Not built yet: SQL Server sources and keyless row-hash checks in the runner.
