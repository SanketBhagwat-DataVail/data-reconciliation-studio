import { useState } from "react";
import { api, type Issue, type RunRow, type VersionRow } from "./api";
import { SchedulePanel, apiErrorIssues } from "./schedule";
import {
  Empty,
  ErrorState,
  Link,
  Loading,
  PageHeader,
  StatusBadge,
  Warnings,
  duration,
  num,
  useInterval,
  useLoad,
  useMe,
  when,
} from "./ui";
import { IssueList } from "./steps";

export const POLL_MS = 5000;

/** Start a run; reports refusals (validation issues) to the caller. */
export function useRunNow(definitionId: string, onStarted: (runId: string) => void) {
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

export function RunError({ error }: { error: { message: string; issues: Issue[] | null } | null }) {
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
      <PageHeader
        crumbs={[{ label: "Reconciliations", to: "/" }, { label: d.name }]}
        title={d.name}
        description={d.description || undefined}
        actions={
          <>
            {can_run && (
              <button className="btn primary" disabled={run.busy} onClick={() => run.start()}>
                {run.busy ? "Checking…" : "Run now"}
              </button>
            )}
            <a className="btn" href={`#/definitions/${d.definition_id}/edit`}>
              Edit configuration
            </a>
          </>
        }
      />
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

export function CancelButton({ runId, onDone }: { runId: string; onDone: () => void }) {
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
