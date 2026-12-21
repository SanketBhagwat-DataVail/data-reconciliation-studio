import { useState } from "react";
import { api, type Issue, type RunRow, type VersionRow } from "./api";
import { SchedulePanel, apiErrorIssues } from "./schedule";
import {
  Breakable,
  Button,
  ButtonLink,
  Card,
  Empty,
  ErrorState,
  Link,
  Notice,
  PageHeader,
  Skeleton,
  StatusBadge,
  Table,
  Warnings,
  ago,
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
    <Notice tone="error" title="The run was not started">
      {error.message}
      {error.issues && <IssueList issues={error.issues} />}
    </Notice>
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
  if (load.state === "loading")
    return (
      <>
        <PageHeader crumbs={[{ label: "Reconciliations", to: "/reconciliations" }, { label: "…" }]} title="Reconciliation" />
        <Card>
          <Skeleton lines={3} />
        </Card>
        <Card>
          <Skeleton lines={6} />
        </Card>
      </>
    );
  if (load.state === "error")
    return load.status === 404 ? (
      <Empty title="Reconciliation not found" action={<Link to="/reconciliations">Back to the list</Link>}>
        It doesn't exist, or you can't read the tables it compares.
      </Empty>
    ) : (
      <ErrorState message={load.message} status={load.status} retry={retry} />
    );
  const { definition: d, versions, runs, schedule, can_run, warnings } = load.data;
  const runButton = (
    <Button variant="primary" disabled={run.busy} onClick={() => run.start()}>
      {run.busy ? "Checking…" : "Run now"}
    </Button>
  );
  return (
    <>
      <PageHeader
        crumbs={[
          d.migration_id
            ? { label: d.migration_name, to: `/migrations/${d.migration_id}` }
            : { label: "Reconciliations", to: "/reconciliations" },
          { label: d.title },
        ]}
        title={d.title}
        description={d.description || undefined}
        actions={
          <>
            <HideButton id={d.definition_id} title={d.title} />
            <ButtonLink href={`#/definitions/${d.definition_id}/edit`}>Edit configuration</ButtonLink>
            {can_run && runButton}
          </>
        }
      />
      <RunError error={run.error} />
      {started && (
        <Notice tone="success" title={`Run started with version ${d.version}`}>
          Its status updates in the run history below. Run {started}.
        </Notice>
      )}
      {notice && <Notice tone="warning">{notice}</Notice>}
      {savedVersion !== undefined &&
        (savedVersion > 0 ? (
          <Notice tone="success">Saved as version {savedVersion}.</Notice>
        ) : (
          <Notice>No changes: the configuration is the same as the current version.</Notice>
        ))}
      <Warnings items={warnings} />
      <dl className="facts">
        <div>
          <dt>Source</dt>
          <dd className="mono">
            <Breakable text={d.source_table} />
          </dd>
        </div>
        <div>
          <dt>Target</dt>
          <dd className="mono">
            <Breakable text={d.target_table} />
          </dd>
        </div>
        <div>
          <dt>Identifier</dt>
          <dd className="mono">
            <Breakable text={d.name} />
          </dd>
        </div>
        <div>
          <dt>Kind of check</dt>
          <dd>{d.kind === "measure" ? "Measure check · consumption layer" : "Row check"}</dd>
        </div>
        {d.kind !== "measure" && (
          <div>
            <dt>Join keys</dt>
            <dd className="mono">{d.join_keys.join(", ") || "none"}</dd>
          </div>
        )}
        <div>
          <dt>Current version</dt>
          <dd>
            v{d.version} · {when(d.version_created_at)}
          </dd>
        </div>
      </dl>

      {can_run && (
        <SchedulePanel
          definitionId={d.definition_id}
          schedule={schedule}
          latestVersion={d.version}
          user={me}
          onChange={() => refresh()}
        />
      )}

      <h2>Run history</h2>
      {runs.length === 0 ? (
        <Empty title="No runs yet" action={can_run && runButton}>
          {can_run
            ? "Run the check now, or set a schedule above."
            : "Nobody has run this check yet, and you can't run it yourself."}
        </Empty>
      ) : (
        <Table page>
          <thead>
            <tr>
              <th>Started</th>
              <th>Result</th>
              <th className="num">Source rows</th>
              <th className="num">Target rows</th>
              <th>Duration</th>
              <th>Version</th>
              <th>Started by</th>
              {active && (
                <th>
                  <span className="sr-only">Cancel</span>
                </th>
              )}
            </tr>
          </thead>
          <tbody>
            {runs.map((r) => (
              <tr key={r.run_id}>
                <td className="ran nowrap">
                  {r.has_results ? (
                    <Link to={`/runs/${r.run_id}`}>{when(r.started_at)}</Link>
                  ) : (
                    when(r.started_at)
                  )}
                  <div className="hint">{ago(r.started_at)}</div>
                </td>
                <td>
                  <StatusBadge status={r.status} />
                  {r.status === "FAILED" && !!r.checks_failed && (
                    <div className="hint">
                      {r.checks_failed} of {r.checks_total} checks failed
                    </div>
                  )}
                  {!r.has_results && r.error_message && (
                    <div className="hint clamp" title={r.error_message}>
                      {r.error_message}
                    </div>
                  )}
                </td>
                <td className="num">{num(r.source_rows)}</td>
                <td className="num">{num(r.target_rows)}</td>
                <td className="tabular">{r.active ? "…" : duration(r.started_at, r.ended_at)}</td>
                <td>{r.version ? `v${r.version}` : "—"}</td>
                <td className="small wrap-any">{startedBy(r)}</td>
                {active && (
                  <td className="row-action">
                    {r.active && <CancelButton runId={r.run_id} onDone={() => refresh()} />}
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </Table>
      )}
      <Versions versions={versions} current={d.version} />
    </>
  );
}

/** Hides the reconciliation from the lists; its runs are kept and it can be shown again. */
function HideButton({ id, title }: { id: string; title: string }) {
  const [error, setError] = useState<string | null>(null);
  return (
    <>
      <Button
        variant="quiet"
        onClick={async () => {
          if (!window.confirm(`Hide "${title}" from the app? Its runs are kept, and you can show it again.`)) return;
          try {
            await api.archiveDefinition(id);
            window.location.hash = "#/reconciliations";
          } catch (e) {
            setError(e instanceof Error ? e.message : String(e));
          }
        }}
      >
        Hide
      </Button>
      {error && (
        <span className="error-text small" role="alert">
          {error}
        </span>
      )}
    </>
  );
}

export function CancelButton({ runId, onDone }: { runId: string; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  return (
    <>
      <Button
        size="small"
        disabled={busy}
        aria-label={`Cancel run ${runId}`}
        onClick={async () => {
          if (!window.confirm(`Cancel run ${runId}?`)) return;
          setBusy(true);
          setError(null);
          try {
            await api.cancelRun(runId);
          } catch (e) {
            setError(e instanceof Error ? e.message : String(e));
          } finally {
            setBusy(false);
            onDone();
          }
        }}
      >
        {busy ? "Cancelling…" : "Cancel"}
      </Button>
      {error && (
        <div className="error-text small" role="alert">
          {error}
        </div>
      )}
    </>
  );
}

function Versions({ versions, current }: { versions: VersionRow[]; current: number }) {
  return (
    <>
      <h2>Versions</h2>
      <Table page>
        <thead>
          <tr>
            <th>Version</th>
            <th>Saved</th>
            <th>Saved by</th>
          </tr>
        </thead>
        <tbody>
          {versions.map((v) => (
            <tr key={v.config_version_id}>
              <td>
                v{v.version}
                {v.version === current && <span className="hint inline">current</span>}
              </td>
              <td>{when(v.created_at)}</td>
              <td className="small wrap-any">{v.created_by}</td>
            </tr>
          ))}
        </tbody>
      </Table>
    </>
  );
}
