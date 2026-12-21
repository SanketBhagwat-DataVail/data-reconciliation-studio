# Data Reconciliation Studio: runbook

For the platform team that deploys and runs the app. How the app works is in the [README](../README.md); the security model is in [PLAN.md §6](../PLAN.md).

## 1. What gets deployed

One bundle (`databricks.yml`) holds everything:

| Resource | Name | Runs as |
|---|---|---|
| App | `recon-studio` | Reads data **as the signed-in user**; uses its own service principal for Lakebase and the Jobs API |
| Job | `recon-runner` | The deploying identity. It owns the results and Lakebridge schemas |
| Job | `recon-setup` | The deploying identity. Applies grants and the value mask |
| Jobs | `[recon-studio] schedule: <name>` | Created by the app at run time (not in the bundle), owned by the app's service principal |
| Lakebase | project `recon-studio`, schema `recon` | App state: definitions, config versions, schedules, audit log. Created and owned by the app's service principal |

| Unity Catalog object | Holds | Who can read |
|---|---|---|
| `<catalog>.<results_schema>` (`recon_run_summary`, `recon_check_result`, `recon_mismatch`) | Run results | Group `recon-studio-users` (`SELECT`). Stored values in `recon_mismatch` only for `recon-studio-investigators` (column mask) |
| `<catalog>.<lakebridge_schema>` | Lakebridge's own metadata, with **raw, unmasked values** | The runner identity only (and the catalog's owner; see §6) |

## 2. First deployment (prod)

Prerequisites:
1. A **deployment service principal** with an OAuth M2M CLI profile for the workspace. It deploys the bundle and is the identity both jobs run as. Bundles that contain an app cannot use `run_as`, so the deploying identity matters.
2. A Unity Catalog catalog (default name `recon`). The service principal needs `USE CATALOG` and `CREATE SCHEMA` on it. Its owner should be a small admin group: the owner can read every schema in it.
3. Two **account** groups: `recon-studio-users` and `recon-studio-investigators`. Workspace-local groups do not work in Unity Catalog grants. A workspace admin can create account groups through the workspace's account SCIM API (`POST /api/2.0/account/scim/v2/Groups`), or an account admin can create them in the account console.
4. A SQL warehouse, with `CAN_USE` for `recon-studio-users`.
5. The Lakebase project `recon-studio` (or set `lakebase_project`).
6. Workspace admin settings: Databricks Apps **user authorization** enabled.
7. `SELECT` on the tables to compare: for the deployment service principal (the runner reads them), and for each user who will compare them.

Deploy:
```bash
python scripts/build_app.py
databricks bundle deploy -t prod --profile <prod-sp> --var warehouse_id=<id>
databricks bundle run recon_setup -t prod --profile <prod-sp>
databricks bundle run recon_studio -t prod --profile <prod-sp>
```

`recon_setup` must succeed. In prod it runs with `strict_catalog_check=true` and fails if any catalog-wide grant (`SELECT`, `MODIFY`, `MANAGE`, `ALL PRIVILEGES` on the catalog) would let others read the Lakebridge schema. Remove such grants, or use a catalog that has none.

### Production readiness checklist

Nothing has been deployed to production yet. Tick every line before the first `bundle deploy -t prod`. `<p>` is the deployment service principal's profile.

| ☐ | Needed | Who | How to check |
|---|---|---|---|
| ☐ | A production workspace with Unity Catalog, serverless jobs, Databricks Apps and Lakebase | Account admin | Its address opens; Apps, Lakebase and serverless compute are offered there |
| ☐ | Deployment service principal with an OAuth M2M profile | Account admin | `databricks current-user me --profile <p>` shows the service principal |
| ☐ | It may create apps and jobs in the workspace | Workspace admin | Entitlements of the service principal |
| ☐ | Catalog `recon`, owned by a small admin group, with no catalog-wide read grants | Catalog admin | `databricks grants get catalog recon --profile <p>`: the service principal has `USE CATALOG` and `CREATE SCHEMA`; nobody has `SELECT`, `MODIFY`, `MANAGE` or `ALL PRIVILEGES` |
| ☐ | Account groups `recon-studio-users` and `recon-studio-investigators`, with members | Account admin | Both listed in the account console |
| ☐ | A SQL warehouse with `CAN_USE` for `recon-studio-users` | Workspace admin | Note its ID for `--var warehouse_id=<id>` |
| ☐ | Lakebase project `recon-studio` | Workspace admin | `databricks postgres list-projects --profile <p>` |
| ☐ | Databricks Apps user authorization enabled | Workspace admin | Workspace admin settings |
| ☐ | Read access to the tables to compare, for the service principal and for each user | Data owners | `SELECT` on each table |
| ☐ | SQL Server or Power BI in scope: network path open, sign-ins created | Client's admins | §6a; [POWERBI_ADMIN.md](POWERBI_ADMIN.md) |
| ☐ | An owner for failure emails, monitoring and secret rotation | Project lead | A named person |
| ☐ | Decide on the spike and seed jobs: the bundle deploys every file in `resources/`, including them | Us | Leave them out of `prod` before deploying (not done yet) |
| ☐ | Legal review of the Lakebridge licence, before a client engagement ([PLAN.md §8 #3](../PLAN.md)) | Legal | Written answer |

After the deployment: `recon_setup` succeeds, a member of `recon-studio-users` can open the app, someone outside the group gets the no-access page, and one small check runs to a verdict.

## 3. Every deployment

```bash
python scripts/build_app.py                        # --skip-frontend if only Python changed
databricks bundle deploy [-t prod] --profile <p>
databricks bundle run recon_setup [-t prod] --profile <p>
databricks bundle run recon_studio [-t prod] --profile <p>
```

`recon_setup` is idempotent. Run it after each deploy, and after the results tables are recreated: a new table has no mask.

## 4. Access requests

| Request | Action |
|---|---|
| "I can't see any runs" / the app says *You don't have access to reconciliation results* | Add the user to `recon-studio-users` |
| "I see runs but values say *hidden*" | Add the user to `recon-studio-investigators`, if they may see stored values (masked columns are hashed even then) |
| "A reconciliation I created is missing" | The user can't `SELECT` one of its two tables (checked every 60 s). Grant on the table, not in the app |
| "Run now says the version can't run" | Validation as the user failed: usually a lost grant on a compared table, or a column that changed. The refusal is in the audit log (`run.refused`) |

Group changes can take 10 minutes or more to reach SQL (`is_account_group_member`).

## 5. Monitoring and incidents

| Symptom | Where to look | Usual cause |
|---|---|---|
| A run stays *Queued* | `recon-runner` → Runs | `max_concurrent_runs` (10) reached; runs queue |
| A run ends *Error* | Run page message; `recon-runner` run output | Table dropped or renamed, lost grant for the runner identity, engine error |
| Run is *Failed* | Run page checks | A data finding, not a fault. Scheduled runs then fail their schedule job, which sends the failure email |
| Pages show *A Databricks service did not answer* | App logs (`databricks apps logs recon-studio`) | Warehouse stopped or overloaded; Jobs API error |
| App does not start | App logs | Lakebase endpoint asleep or unreachable; missing resource permission |
| Schedule did not fire | The schedule job's settings; app → definition → Schedule | Paused, or the job was edited in Jobs (the app overwrites edits on the next save) |

No automatic retries: a failed threshold must not rerun a full comparison. Use **Run again** for transient errors.

## 6. Security operations

- **Lakebridge metadata.** `<lakebridge_schema>` holds raw values from every Lakebridge run. `recon_setup` revokes every direct grant on it and its tables, except the owner's. It cannot remove the access of the **catalog owner** and of catalog-wide grants. In dev (`sandbox`), the catalog owner is the workspace-admins group.
- **Masking.** A config's masked columns are SHA-256 hashed when written, unsalted. Values with little variety (a status, a short code) can be guessed from their hash. Rely on the hash only for values that are hard to guess. For the rest, the column mask (investigators only) is the protection.
- **Keys are not masked.** `key_json` stays readable for everyone in `recon-studio-users`, because investigation needs it. Do not use a sensitive column (for example a national ID) as the join key for data that `recon-studio-users` should not see.
- **Retention.** Results are kept until deleted. To remove old runs: `DELETE FROM <results>.<table> WHERE run_id IN (...)` on all three tables. Lakebridge metadata: delete by `recon_id` (the run's `engine_ref`).
- **Secrets.** None are stored by the app: Lakebase uses OAuth tokens of the app's service principal (renewed every 40 minutes), and runs use the job identity.
- **Removing the app.** The schedule jobs belong to the app's service principal and stay behind. Delete the `[recon-studio] schedule: *` jobs first.

## 6a. Connections (SQL Server, Power BI)

Connections are added, tested and shared on the app's **Connections** page, by workspace admins and members of `RECON_CONNECTION_ADMINS_GROUP`. Everything runs as that admin; the secret lives only in the Unity Catalog connection.

**Before the first comparison on a new connection:**
1. Add it and wait for the test to say *Connected*. A SQL Server failure names the layer: host name, port (firewall, IP allow-list, private link) or the database sign-in.
2. Under *Who can compare with it*, give access to the users or groups who set up checks.
3. Give the same access to the **runner identity** (the service principal that deploys the bundle in prod; in dev, the deploying user). Enter its application ID. Without it, runs end *Error* with a permission message even though validation passed, because the runner reads the source with its own identity.

**Rotating a client secret** (or a SQL login password):
1. Create the new secret in Microsoft Entra (app registration → Certificates & secrets) and keep the old one valid for now.
2. In the app, open the connection, enter the new secret in the form and **Save changes**. For a service principal, Unity Catalog checks the secret when it is saved, so a wrong value is refused and the old one keeps working; a SQL login password is not checked until the test. Unity Catalog needs the secret with every change, so the form always asks for it.
3. The test runs after the save; check it says *Connected*.
4. Delete the old secret in Entra. Scheduled runs pick up the new secret on their next run; nothing else stores it.

If a secret expired before it was rotated, the test says so ("The client secret has expired") and runs end *Error*: rotate as above.

**Archiving** a connection hides it from the wizard; checks that use it keep running and its grants stay. To stop them, pause their schedules, or remove access under *Who can compare with it*.

**Power BI connections** call the Power BI REST API as a Microsoft Entra service principal. The client's Power BI admin sets up the tenant and the workspaces: hand them [POWERBI_ADMIN.md](POWERBI_ADMIN.md). On our side:
- The runner identity needs **USE CONNECTION** on the connection (step 3 above), like any other. Model checks call the API from the run with that grant.
- Rotation is as above. The secret is checked when saved; the test then lists the workspaces the service principal can see. A new secret doesn't change workspace access: if a model disappears from the wizard, the service principal was removed from that workspace.
- Every identity gets 120 requests a minute from Power BI; each run paces itself at 100. Saving a schedule warns when checks on the same connection start at the same minute and together could go over 120. Move one of them by a few minutes.
- Dev: the connection is `recon_pbi`; its secret in Entra (`recon-studio-pbi`) expires **2027-03-14**. The Fabric trial capacity ends around 2027-02-12; after that the workspace needs Pro licences or an F-SKU.

**SQL Server sources are always compared with DataComPy** through the connection's foreign catalog (spike S6). Known limits: `datetime2(7)`, `datetimeoffset(7)` and `time(7)` values arrive cut to microseconds, so a difference in the 7th digit isn't seen. Checks that use such a column end at best as *Passed with limits: differences below a microsecond not compared*. The runner reads the declared precision through the connection; if it can't, it treats every date-time column that way and adds a warning to the run; filters run in SQL Server with its collation (usually case-insensitive); the whole table is read through one connection, so very large tables are slow (not measured yet).

## 7. Audit

App actions are written to Lakebase `recon.audit_event`. The table is append-only, enforced by a trigger.

| Action | When |
|---|---|
| `definition.create`, `config_version.create` | A config is saved (wizard, edit, startup import of example configs) |
| `run.submit`, `run.cancel` | Run now / Run again, Cancel. `run.submit` lists the `connections` the check uses |
| `run.refused`, `schedule.refused` | Validation as the user refused a run or a schedule (e.g. lost table access) |
| `schedule.create`, `schedule.update`, `schedule.delete` | Schedule changes; moving a schedule to a new version is `schedule.update`. Create and update list the `connections` |
| `run.export` | CSV download (differences or evidence), with its filters and row count |
| `run.differences` | A page of differences or the dimension hotspots was opened, with its filters and row count |
| `connection.create`, `.update`, `.test`, `.grant`, `.revoke`, `.archive`, `.restore`, `.refused` | Connection admin actions on the Connections page |
| `connection.use` | The wizard read through a connection (Power BI workspaces, models, model metadata) |

Table reads are not in this log. Every read runs as the user, so Unity Catalog records them in `system.access.audit` and in the query history under the user's own identity. Scheduled runs are in the schedule job's run history.

```sql
-- in Lakebase (databricks psql --project recon-studio)
SELECT at, actor, action, entity_id, details FROM recon.audit_event ORDER BY at DESC LIMIT 50;
```

## 8. Upgrading the engines

Versions are pinned in `resources/runner_job.yml` (`databricks-labs-lakebridge==0.17.0`, `datacompy==1.3.0`). Before raising a pin:
1. Run the unit tests, then the integration configs in `tests/integration/README.md` against the seeded data.
2. For DataComPy, recheck the type rules that `src/recon_engine/align.py` works around (large `BIGINT` values, text against numbers and dates, structs, maps): they were read from version 1.3.0.
3. For Lakebridge, check the metadata table layout that the adapter reads (`src/recon_engine/runners/lakebridge_runner.py`).
4. Deploy to dev and compare one run per engine with the previous version's results.

## 9. Demo script

The demo data is a copy of Databricks' TPC-H sample tables in `sandbox.recon_demo`, with errors put in on purpose. Say so when you present it.

**Before the meeting (allow 15 minutes)**
1. `python scripts/demo_data.py break-orders` removes one day of orders from the target.
2. Migrations > Retail data warehouse > **Run all**. Wait until nothing is running. Orders and Products fail; the rest passes.
3. Have this command ready in a terminal: `python scripts/demo_data.py fix-orders`.

**The demo (about 6 minutes)**
1. **Overview**: how much of the migration is validated, and what needs attention. **Present** gives a full screen.
2. Under "Needs attention", open **Orders**. Summary says 3,103 rows are missing. **Differences** lists them.
3. Run `fix-orders` in the terminal. It stands for the migration team loading the missing day.
4. **Run again**. The check takes 1 to 2 minutes. Meanwhile show **Connections** or **Add tables**.
5. Back on **Overview**, Orders is green and the percentage is higher.
6. Migrations > Retail data warehouse > **Report**, then **Print or save as PDF**.

**Good to know**
- `seed` recreates all the demo tables with every error; `fix-customers` and `fix-parts` correct the other two.
- "Connected systems trial" shows SQL Server and Power BI on small test tables. Both live on the Fabric trial, which ends about 2027-02-12.
