import { useState } from "react";
import { api, type CheckRow, type Issue, type RunRow, type VersionRow } from "./api";
import { SchedulePanel, apiErrorIssues, describeCron } from "./schedule";
import {
  ACTIVE_STATUSES,
  Empty,
  ErrorState,
  Link,
  Loading,
  StatusBadge,
  VerdictBadge,
  Warnings,
  duration,
  num,
  useInterval,
  useLoad,
  useMe,
  when,
} from "./ui";
import { Investigation } from "./investigate";
import { ConsumptionBanner, EvidencePanel, MeasureInvestigation, measureCheckLabel } from "./measure_results";
import { IssueList } from "./wizard";

const POLL_MS = 5000;

/** Start a run; reports refusals (validation issues) to the caller. */
function useRunNow(definitionId: string, onStarted: (runId: string) => void) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<{ message: string; issues: Issue[] | null } | null>(null);
  async function start(version?: number) {
    setBusy(true);
    setError(null);
    try {
      // One key per click: a retried request can't start a second run.
      const r = await api.runNow(definitionId, { version, request_key: crypto.randomUUID() });
      onStarted(r.run_id);
    } catch (e) {
      setError({ message: e instanceof Error ? e.message : String(e), issues: apiErrorIssues(e) });
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, start };
}

function RunError({ error }: { error: { message: string; issues: Issue[] | null } | null }) {
  if (!error) return null;
  return (
    <div className="state state-error" role="alert">
      <strong>The run was not started.</strong>
      <span>{error.message}</span>
      {error.issues && <IssueList issues={error.issues} />}
    </div>
  );
}

function startedBy(r: RunRow) {
  if (r.trigger === "schedule") return "Schedule";
  return r.requested_by ?? "—";
}

// ---------- Definitions list ----------

export function DefinitionsPage() {
  const [load, retry, refresh] = useLoad(api.definitions, []);
  const active = load.state === "ready" && load.data.definitions.some((d) => d.active_runs > 0);
  useInterval(() => refresh(false), POLL_MS, active);
  return (
    <>
      <header className="page-head split">
        <div>
          <h1>Reconciliations</h1>
          <p className="sub">
            Checks that compare a source table with a target table. Only checks on tables you can
            read are listed.
          </p>
        </div>
        <a className="btn primary" href="#/new">
          New reconciliation
        </a>
      </header>
      {load.state === "loading" && <Loading />}
      {load.state === "error" && <ErrorState message={load.message} status={load.status} retry={retry} />}
      {load.state === "ready" && (
        <>
          <Warnings items={load.data.warnings} />
          {load.data.definitions.length === 0 ? (
            <Empty title="No reconciliations to show">
              Either none exist yet, or you don't have read access to the tables they compare.{" "}
              <Link to="/new">Create one</Link>.
            </Empty>
          ) : (
            <table className="grid">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Source → target</th>
                  <th>Last result</th>
                  <th>Last run</th>
                  <th>Schedule</th>
                  <th className="num">Runs</th>
                </tr>
              </thead>
              <tbody>
                {load.data.definitions.map((d) => (
                  <tr key={d.definition_id}>
                    <td>
                      <Link to={`/definitions/${d.definition_id}`}>{d.name}</Link>
                      {d.kind === "measure" && (
                        <div>
                          <span className="badge info" title="Compares what the reports show, not single rows">
                            Measure check · consumption layer
                          </span>
                        </div>
                      )}
                      {d.description && <div className="hint">{d.description}</div>}
                    </td>
                    <td className="mono small">
                      {d.source_table}
                      <br />→ {d.target_table}
                    </td>
                    <td>
                      <StatusBadge status={d.latest_run?.status} />
                      {d.latest_run && failedText(d.latest_run)}
                    </td>
                    <td>
                      {d.latest_run?.has_results ? (
                        <Link to={`/runs/${d.latest_run.run_id}`}>
                          {when(d.latest_run.started_at)}
                        </Link>
                      ) : (
                        when(d.latest_run?.started_at)
                      )}
                    </td>
                    <td className="small">
                      {d.schedule
                        ? `${describeCron(d.schedule.cron, d.schedule.timezone)}${d.schedule.paused ? " · paused" : ""}`
                        : "—"}
                    </td>
                    <td className="num">{d.run_count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </>
      )}
    </>
  );
}

function failedText(r: RunRow) {
  if (r.status !== "FAILED" || !r.checks_failed) return null;
  return (
    <span className="hint inline">
      {r.checks_failed} of {r.checks_total} checks failed
    </span>
  );
}

// ---------- Definition + run history ----------

export function DefinitionPage({ id, savedVersion }: { id: string; savedVersion?: number }) {
  const [load, retry, refresh] = useLoad(() => api.definition(id), [id]);
  const me = useMe();
  const [started, setStarted] = useState<string | null>(null);
  const [notice] = useState(() => {
    const n = sessionStorage.getItem("recon.notice");
    sessionStorage.removeItem("recon.notice");
    return n;
  });
  const run = useRunNow(id, (runId) => {
    setStarted(runId);
    refresh();
  });
  const active = load.state === "ready" && load.data.runs.some((r) => r.active);
  useInterval(() => refresh(false), POLL_MS, active);
  if (load.state === "loading") return <Loading />;
  if (load.state === "error")
    return load.status === 404 ? (
      <Empty title="Reconciliation not found">
        It doesn't exist, or you can't read the tables it compares.{" "}
        <Link to="/">Back to the list</Link>
      </Empty>
    ) : (
      <ErrorState message={load.message} status={load.status} retry={retry} />
    );
  const { definition: d, versions, runs, schedule, can_run, warnings } = load.data;
  return (
    <>
      <nav className="crumbs">
        <Link to="/">Reconciliations</Link> / {d.name}
      </nav>
      <header className="page-head split">
        <div>
          <h1>{d.name}</h1>
          {d.description && <p className="sub">{d.description}</p>}
        </div>
        <div className="actions">
          {can_run && (
            <button className="btn primary" disabled={run.busy} onClick={() => run.start()}>
              {run.busy ? "Checking…" : "Run now"}
            </button>
          )}
          <a className="btn" href={`#/definitions/${d.definition_id}/edit`}>
            Edit configuration
          </a>
        </div>
      </header>
      <RunError error={run.error} />
      {started && (
        <p className="notice" role="status">
          Run {started} started with v{d.version}. Its status updates below.
        </p>
      )}
      {notice && <p className="notice warn-notice">{notice}</p>}
      {savedVersion !== undefined && (
        <p className="notice" role="status">
          {savedVersion > 0
            ? `Saved as version ${savedVersion}.`
            : "No changes: the configuration is the same as the current version."}
        </p>
      )}
      <Warnings items={warnings} />
      <dl className="facts">
        <div>
          <dt>Source</dt>
          <dd className="mono">{d.source_table}</dd>
        </div>
        <div>
          <dt>Target</dt>
          <dd className="mono">{d.target_table}</dd>
        </div>
        {d.kind === "measure" ? (
          <div>
            <dt>Check</dt>
            <dd>Measure check (consumption layer)</dd>
          </div>
        ) : (
          <div>
            <dt>Join keys</dt>
            <dd className="mono">{d.join_keys.join(", ") || "none"}</dd>
          </div>
        )}
        <div>
          <dt>Engine</dt>
          <dd>{d.engine}</dd>
        </div>
        <div>
          <dt>Config version</dt>
          <dd>
            v{d.version} · {when(d.version_created_at)}
          </dd>
        </div>
      </dl>

      {can_run && (
        <>
          <h2>Schedule</h2>
          <SchedulePanel
            definitionId={d.definition_id}
            schedule={schedule}
            latestVersion={d.version}
            user={me}
            onChange={() => refresh()}
          />
        </>
      )}

      <h2>Run history</h2>
      {runs.length === 0 ? (
        <Empty title="No runs yet" />
      ) : (
        <table className="grid">
          <thead>
            <tr>
              <th>Started</th>
              <th>Result</th>
              <th>Checks</th>
              <th>Engine</th>
              <th className="num">Source rows</th>
              <th className="num">Target rows</th>
              <th>Duration</th>
              <th>Version</th>
              <th>Started by</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {runs.map((r) => (
              <tr key={r.run_id}>
                <td>
                  {r.has_results ? (
                    <Link to={`/runs/${r.run_id}`}>{when(r.started_at)}</Link>
                  ) : (
                    when(r.started_at)
                  )}
                </td>
                <td>
                  <StatusBadge status={r.status} />
                  {!r.has_results && r.error_message && (
                    <div className="hint">{r.error_message}</div>
                  )}
                </td>
                <td>{r.checks_total ? `${r.checks_total - (r.checks_failed ?? 0)} / ${r.checks_total} pass` : "—"}</td>
                <td>{r.engine ?? "—"}</td>
                <td className="num">{num(r.source_rows)}</td>
                <td className="num">{num(r.target_rows)}</td>
                <td>{r.active ? "…" : duration(r.started_at, r.ended_at)}</td>
                <td>{r.version ? `v${r.version}` : "—"}</td>
                <td className="small">{startedBy(r)}</td>
                <td>{r.active && <CancelButton runId={r.run_id} onDone={() => refresh()} />}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <Versions versions={versions} />
    </>
  );
}

function CancelButton({ runId, onDone }: { runId: string; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  return (
    <button
      className="btn small"
      disabled={busy}
      onClick={async () => {
        if (!window.confirm(`Cancel run ${runId}?`)) return;
        setBusy(true);
        try {
          await api.cancelRun(runId);
        } catch (e) {
          window.alert(e instanceof Error ? e.message : String(e));
        } finally {
          setBusy(false);
          onDone();
        }
      }}
    >
      {busy ? "Cancelling…" : "Cancel"}
    </button>
  );
}

function Versions({ versions }: { versions: VersionRow[] }) {
  return (
    <>
      <h2>Versions</h2>
      <table className="grid narrow">
        <thead>
          <tr>
            <th>Version</th>
            <th>Saved</th>
            <th>By</th>
          </tr>
        </thead>
        <tbody>
          {versions.map((v) => (
            <tr key={v.config_version_id}>
              <td>v{v.version}</td>
              <td>{when(v.created_at)}</td>
              <td>{v.created_by}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

// ---------- Run results ----------

const CHECK_LABELS: Record<string, string> = {
  row_count: "Row count",
  schema: "Schema",
  duplicate_keys_source: "Duplicate keys in source",
  duplicate_keys_target: "Duplicate keys in target",
  missing_in_target: "Rows missing in target",
  missing_in_source: "Rows missing in source",
  rows_mismatched: "Rows with different values",
  row_hash: "Row hash",
  column_compare: "Column comparison",
};

function checkLabel(name: string) {
  if (CHECK_LABELS[name]) return CHECK_LABELS[name];
  if (name.startsWith("column:")) return `Column ${name.slice(7)}`;
  if (name.startsWith("aggregate:")) return `Aggregate ${name.slice(10)}`;
  return name;
}

function detailsOf(c: CheckRow): Record<string, unknown> {
  return c.details && typeof c.details === "object" ? (c.details as Record<string, unknown>) : {};
}

function observedText(c: CheckRow) {
  const d = detailsOf(c);
  if (c.observed === null) return "—";
  if (c.unit === "pct") return `${num(c.observed)}%`;
  if (c.unit === "rows" && typeof d.pct === "number") return `${num(c.observed)} (${num(d.pct)}%)`;
  return `${num(c.observed)} ${c.unit ?? ""}`;
}

function limitText(c: CheckRow) {
  if (c.limit_value === null) return "—";
  // Row-based checks compare a percentage against the limit.
  if (c.unit === "pct" || c.unit === "rows") return `≤ ${num(c.limit_value)}%`;
  return `≤ ${num(c.limit_value)}`;
}

function noteText(c: CheckRow): string {
  const d = detailsOf(c);
  if (typeof d.skipped === "string") return d.skipped;
  if (c.check_name === "schema") {
    const parts: string[] = [];
    const s = d.only_in_source as string[] | undefined;
    const t = d.only_in_target as string[] | undefined;
    const tm = d.type_mismatches as { column: string }[] | undefined;
    if (s?.length) parts.push(`only in source: ${s.join(", ")}`);
    if (t?.length) parts.push(`only in target: ${t.join(", ")}`);
    if (tm?.length) parts.push(`type differs: ${tm.map((x) => x.column).join(", ")}`);
    return parts.join("; ");
  }
  if (c.check_name === "row_count")
    return `source ${num(d.source_rows as number)}, target ${num(d.target_rows as number)}`;
  if (d.counted_from_sample) return "counted from a sample";
  return "";
}

export function RunPage({ runId }: { runId: string }) {
  const [load, retry, refresh] = useLoad(() => api.run(runId), [runId]);
  const defId = load.state === "ready" ? load.data.definition.definition_id : "";
  const again = useRunNow(defId, () => {
    window.location.hash = `#/definitions/${defId}`;
  });
  const active =
    load.state === "ready" && (load.data.run.active || ACTIVE_STATUSES.has(load.data.run.status));
  useInterval(() => refresh(false), POLL_MS, active);
  if (load.state === "loading") return <Loading label="Loading run results" />;
  if (load.state === "error")
    return load.status === 404 ? (
      <Empty title="Run not found">
        It doesn't exist, or you can't read the tables it compares.{" "}
        <Link to="/">Back to the list</Link>
      </Empty>
    ) : (
      <ErrorState message={load.message} status={load.status} retry={retry} />
    );
  const { run, definition: d, checks, differences, warnings, measure } = load.data;
  const failed = checks.filter((c) => c.passed === false).length;
  const label = (name: string) => (measure && measureCheckLabel(name, measure)) || checkLabel(name);

  return (
    <>
      <nav className="crumbs">
        <Link to="/">Reconciliations</Link> /{" "}
        <Link to={`/definitions/${d.definition_id}`}>{d.name}</Link> / Run {run.run_id}
      </nav>
      <header className="page-head split">
        <div>
          <h1>
            Run {run.run_id} <StatusBadge status={run.status} />
          </h1>
          <p className="sub">
            {when(run.started_at)} · {active ? "running" : duration(run.started_at, run.ended_at)}{" "}
            · config v{run.version}
            {run.trigger === "schedule"
              ? " · started by the schedule"
              : run.requested_by
                ? ` · started by ${run.requested_by}`
                : ""}
          </p>
        </div>
        <div className="actions">
          {run.active && <CancelButton runId={run.run_id} onDone={() => refresh()} />}
          {!active && run.status !== "PASSED" && run.status !== "PASSED_WITH_LIMITS" && (
            <button
              className="btn"
              disabled={again.busy}
              onClick={() => again.start(run.version ?? undefined)}
              title={`Runs config v${run.version} again`}
            >
              {again.busy ? "Checking…" : "Run again"}
            </button>
          )}
        </div>
      </header>
      <RunError error={again.error} />
      {active && (
        <p className="notice" role="status">
          This run is still going; the page updates by itself.
        </p>
      )}
      <Warnings items={warnings} />
      {run.error_message && (
        <div className="state state-error">
          <strong>The run stopped with an error.</strong>
          <span className="mono small">{run.error_message}</span>
        </div>
      )}

      {measure && <ConsumptionBanner m={measure} />}
      {run.compared && (
        <p className="compared">
          <span className="hint">What was compared:</span> {run.compared}
        </p>
      )}
      <section className="tiles">
        <Tile label="Checks failed" value={`${failed} of ${checks.length}`} tone={failed ? "bad" : "ok"} />
        {measure ? (
          <>
            <Tile label="Source grid rows" value={num(run.source_rows)} hint={measure.source} />
            <Tile label="Target grid rows" value={num(run.target_rows)} hint={measure.target} />
          </>
        ) : (
          <>
            <Tile label="Source rows" value={num(run.source_rows)} hint={`Delta version ${num(run.source_version)}`} />
            <Tile label="Target rows" value={num(run.target_rows)} hint={`Delta version ${num(run.target_version)}`} />
          </>
        )}
        <Tile label="Engine" value={run.engine ?? "—"} hint={run.engine_ref ?? undefined} />
      </section>

      <h2>{measure ? "Measure checks (consumption layer)" : "Checks"}</h2>
      <table className="grid">
        <thead>
          <tr>
            <th>Check</th>
            <th>Result</th>
            <th className="num">Observed</th>
            <th className="num">Allowed</th>
            <th>Notes</th>
          </tr>
        </thead>
        <tbody>
          {checks.map((c) => (
            <tr key={c.check_name} className={c.passed === false ? "row-bad" : undefined}>
              <td>{label(c.check_name)}</td>
              <td>
                <VerdictBadge verdict={c.verdict} />
              </td>
              <td className="num">{observedText(c)}</td>
              <td className="num">{limitText(c)}</td>
              <td className="small">
                {[c.verdict_note, c.passed === null ? "" : noteText(c)].filter(Boolean).join(". ")}
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      {active ? (
        <p className="sub">Differences appear here when the run finishes.</p>
      ) : (
        measure ? (
          <MeasureInvestigation key={run.run_id} runId={String(run.run_id)} differences={differences} m={measure} />
        ) : (
          <Investigation key={run.run_id} runId={String(run.run_id)} differences={differences} />
        )
      )}
      {measure && !active && <EvidencePanel runId={String(run.run_id)} evidence={run.evidence} m={measure} />}

      {(run.routing_reasons?.length || run.warnings?.length) && (
        <>
          <h2>{measure ? "How it was read" : "Engine choice"}</h2>
          <ul className="plain">
            {run.routing_reasons?.map((r) => <li key={r}>{r}</li>)}
          </ul>
          <Warnings items={run.warnings} />
        </>
      )}

      <details className="config">
        <summary>Config used by this run</summary>
        <pre>{JSON.stringify(run.config, null, 2)}</pre>
      </details>
    </>
  );
}

function Tile(props: { label: string; value: string; hint?: string; tone?: "ok" | "bad" }) {
  return (
    <div className={`tile ${props.tone ?? ""}`}>
      <div className="tile-label">{props.label}</div>
      <div className="tile-value">{props.value}</div>
      {props.hint && <div className="hint">{props.hint}</div>}
    </div>
  );
}
