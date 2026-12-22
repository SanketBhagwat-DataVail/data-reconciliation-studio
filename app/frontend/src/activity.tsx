// Every run of every reconciliation the user can see: what is going on, and what happened.

import { useState } from "react";
import { api, type ActivityRun } from "./api";
import { appLink, downloadCsv, fileName, stamp } from "./csv";
import { CancelButton, POLL_MS } from "./pages";
import {
  Button,
  Card,
  EmptyState,
  ErrorState,
  Icon,
  Link,
  PageHeader,
  Select,
  Skeleton,
  StatusBadge,
  Table,
  Warnings,
  ago,
  duration,
  num,
  statusLabel,
  useInterval,
  useLoad,
  when,
} from "./ui";

export function ActivityPage() {
  const [load, retry, refresh] = useLoad(api.activity, []);
  const runs = load.state === "ready" ? load.data.runs : [];
  const active = runs.some((r) => r.active);
  useInterval(() => refresh(false), POLL_MS, active);
  return (
    <>
      <PageHeader title="Runs" description="Every check that is running or has run, newest first." />
      {load.state === "loading" && (
        <Card>
          <Skeleton lines={8} />
        </Card>
      )}
      {load.state === "error" && <ErrorState message={load.message} status={load.status} retry={retry} />}
      {load.state === "ready" && (
        <>
          <Warnings items={load.data.warnings} />
          {runs.length ? (
            <RunList runs={runs} onChange={() => refresh()} />
          ) : (
            <EmptyState title="No runs yet">Run a reconciliation, and it shows up here.</EmptyState>
          )}
        </>
      )}
    </>
  );
}

function downloadRuns(runs: ActivityRun[]) {
  downloadCsv(
    fileName("runs"),
    ["Reconciliation", "Migration", "Kind", "Result", "Checks failed", "Checks", "Started", "Ended", "Took", "Source rows", "Target rows", "Started by", "Run ID", "Link"],
    runs.map((r) => [
      r.title, r.migration_name ?? "", r.kind === "measure" ? "Measure check" : "Row check", statusLabel(r.status),
      r.status === "FAILED" ? r.checks_failed : "", r.checks_total, stamp(r.started_at), stamp(r.ended_at),
      r.active ? "" : duration(r.started_at, r.ended_at), r.source_rows, r.target_rows,
      r.trigger === "schedule" ? "Schedule" : (r.requested_by ?? ""), r.run_id,
      appLink(r.has_results ? `/runs/${r.run_id}` : `/definitions/${r.definition_id}`),
    ]),
  );
}

function RunList({ runs, onChange }: { runs: ActivityRun[]; onChange: () => void }) {
  const [status, setStatus] = useState("");
  const [migration, setMigration] = useState("");
  const statuses = [...new Set(runs.map((r) => r.status))];
  const migrations = new Map(runs.filter((r) => r.migration_id).map((r) => [r.migration_id!, r.migration_name!]));
  const shown = runs.filter((r) => (!status || r.status === status) && (!migration || r.migration_id === migration));
  return (
    <>
      <div className="toolbar spaced">
        <Select aria-label="Result" value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">All results</option>
          {statuses.map((s) => (
            <option key={s} value={s}>
              {statusLabel(s)}
            </option>
          ))}
        </Select>
        {migrations.size > 0 && (
          <Select aria-label="Migration" value={migration} onChange={(e) => setMigration(e.target.value)}>
            <option value="">All migrations</option>
            {[...migrations].map(([id, name]) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
          </Select>
        )}
        <span className="hint toolbar-count" role="status">
          {shown.length === runs.length ? `${num(runs.length)} runs` : `${num(shown.length)} of ${num(runs.length)} runs`}
        </span>
        <Button disabled={!shown.length} title="The runs shown, after the filters" onClick={() => downloadRuns(shown)}>
          <Icon name="download" /> Download CSV
        </Button>
      </div>
      {shown.length === 0 ? (
        <EmptyState title="No runs match">Choose another result or migration.</EmptyState>
      ) : (
        <Table page className="definitions">
          <thead>
            <tr>
              <th>Reconciliation</th>
              <th>Result</th>
              <th>Started</th>
              <th>Took</th>
              <th className="num">Source rows</th>
              <th className="num">Target rows</th>
              <th>Started by</th>
              <th>
                <span className="sr-only">Cancel</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {shown.map((r) => (
              <tr key={r.run_id}>
                <td>
                  <span className="def-name">
                    <Link to={r.has_results ? `/runs/${r.run_id}` : `/definitions/${r.definition_id}`}>{r.title}</Link>
                  </span>
                  <div className="hint">{r.migration_name ?? (r.kind === "measure" ? "Measure check" : "Row check")}</div>
                </td>
                <td>
                  <StatusBadge status={r.status} />
                  {r.status === "FAILED" && !!r.checks_failed && (
                    <div className="hint">
                      {r.checks_failed} of {r.checks_total} checks failed
                    </div>
                  )}
                </td>
                <td className="ran">
                  {when(r.started_at)}
                  <div className="hint">{ago(r.started_at)}</div>
                </td>
                <td className="tabular">{r.active ? "…" : duration(r.started_at, r.ended_at)}</td>
                <td className="num">{num(r.source_rows)}</td>
                <td className="num">{num(r.target_rows)}</td>
                <td className="small wrap-any">{r.trigger === "schedule" ? "Schedule" : (r.requested_by ?? "—")}</td>
                <td className="row-action">{r.active && <CancelButton runId={r.run_id} onDone={onChange} />}</td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
    </>
  );
}
