import { useState } from "react";
import { api, type DefinitionListItem } from "./api";
import { POLL_MS, RunError, useRunNow } from "./pages";
import { describeCron } from "./schedule";
import {
  Breakable,
  Button,
  ButtonLink,
  EmptyState,
  ErrorState,
  Icon,
  Link,
  PageHeader,
  Select,
  Skeleton,
  SortHeader,
  StatusBadge,
  SystemIcon,
  Table,
  Warnings,
  ago,
  statusLabel,
  useInterval,
  useLoad,
  when,
  type Sort,
} from "./ui";

/** What needs attention first; also the order of the filter chips. */
const STATUS_ORDER = [
  "FAILED",
  "ERROR",
  "NOT_COMPARED",
  "PASSED_WITH_LIMITS",
  "PASSED",
  "RUNNING",
  "STARTING",
  "QUEUED",
  "CANCELED",
  "NONE",
];

type SortKey = "name" | "result" | "ran";
export type ListView = { q: string; status: string; kind: string; migration: string; sort: Sort<SortKey> };
const DEFAULT_VIEW: ListView = { q: "", status: "", kind: "", migration: "", sort: { key: "ran", dir: "desc" } };

// Kept while the page is open, so coming back from a run shows the same list.
let lastView = DEFAULT_VIEW;

const statusOf = (d: DefinitionListItem) => d.latest_run?.status ?? "NONE";
const rank = (s: string) => {
  const i = STATUS_ORDER.indexOf(s);
  return i < 0 ? STATUS_ORDER.length : i;
};

function matches(d: DefinitionListItem, v: ListView, ignoreStatus = false) {
  const q = v.q.trim().toLowerCase();
  return (
    (!q || [d.title, d.name, d.source_table, d.target_table].some((s) => s.toLowerCase().includes(q))) &&
    (!v.kind || d.kind === v.kind) &&
    (!v.migration || (d.migration_id ?? "none") === v.migration) &&
    (ignoreStatus || !v.status || statusOf(d) === v.status)
  );
}

export function applyView(all: DefinitionListItem[], v: ListView): DefinitionListItem[] {
  const sign = v.sort.dir === "asc" ? 1 : -1;
  const byName = (a: DefinitionListItem, b: DefinitionListItem) => a.title.localeCompare(b.title);
  return all
    .filter((d) => matches(d, v))
    .sort((a, b) => {
      if (v.sort.key === "name") return sign * byName(a, b);
      if (v.sort.key === "result")
        return sign * (rank(statusOf(a)) - rank(statusOf(b))) || byName(a, b);
      // Checks that never ran stay at the end in both directions.
      const [x, y] = [a, b].map((d) => (d.latest_run ? Date.parse(d.latest_run.started_at ?? "") : NaN));
      const [noX, noY] = [!a.latest_run, !b.latest_run];
      if (noX || noY) return Number(noX) - Number(noY) || byName(a, b);
      // A run without a start time is still waiting, so it is the newest.
      const [tx, ty] = [isNaN(x) ? Infinity : x, isNaN(y) ? Infinity : y];
      return tx === ty ? byName(a, b) : sign * (tx < ty ? -1 : 1);
    });
}

/** Chips for the results present under the other filters, with their counts. */
export function statusCounts(all: DefinitionListItem[], v: ListView): [string, number][] {
  const n = new Map<string, number>();
  for (const d of all) if (matches(d, v, true)) n.set(statusOf(d), (n.get(statusOf(d)) ?? 0) + 1);
  // The chosen filter stays visible even when nothing matches it any more.
  if (v.status && !n.has(v.status)) n.set(v.status, 0);
  return [...n].sort((a, b) => rank(a[0]) - rank(b[0]));
}

export function DefinitionsPage() {
  const [hidden, setHidden] = useState(false);
  const [load, retry, refresh] = useLoad(() => api.definitions(hidden), [hidden]);
  const active = load.state === "ready" && load.data.definitions.some((d) => d.active_runs > 0);
  useInterval(() => refresh(false), POLL_MS, active);
  return (
    <>
      <PageHeader
        title={hidden ? "Hidden reconciliations" : "Reconciliations"}
        description={
          hidden
            ? "Checks taken off the lists. Their runs are kept; show one again to use it."
            : "Checks that compare a source with a target. You see the checks whose data you can read."
        }
        actions={
          <>
            <Button variant="quiet" onClick={() => setHidden(!hidden)}>
              {hidden ? "Back to the list" : "Show hidden"}
            </Button>
            {!hidden && (
              <ButtonLink variant="primary" href="#/new">
                New reconciliation
              </ButtonLink>
            )}
          </>
        }
      />
      {load.state === "loading" && (
        <div className="panel">
          <Skeleton lines={8} />
        </div>
      )}
      {load.state === "error" && <ErrorState message={load.message} status={load.status} retry={retry} />}
      {load.state === "ready" && (
        <>
          <Warnings items={load.data.warnings} />
          {hidden ? (
            <HiddenList items={load.data.definitions} onChange={() => refresh()} />
          ) : load.data.definitions.length === 0 ? (
            <EmptyState
              title="No reconciliations yet"
              action={
                <ButtonLink variant="primary" href="#/new">
                  New reconciliation
                </ButtonLink>
              }
            >
              Create one to compare two tables, or a Power BI model with its table. If you expected to
              see checks here, you may not have access to the data they compare.
            </EmptyState>
          ) : (
            <DefinitionList items={load.data.definitions} onStarted={() => refresh()} />
          )}
        </>
      )}
    </>
  );
}

function HiddenList({ items, onChange }: { items: DefinitionListItem[]; onChange: () => void }) {
  const [error, setError] = useState<string | null>(null);
  if (!items.length) return <EmptyState title="Nothing is hidden" />;
  return (
    <>
      {error && <ErrorState message={error} />}
      <Table page>
        <thead>
          <tr>
            <th>Name</th>
            <th>Source → target</th>
            <th>
              <span className="sr-only">Show again</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {items.map((d) => (
            <tr key={d.definition_id}>
              <td className="def-name">{d.title}</td>
              <td className="mono small wrap-any">
                {d.source_table} → {d.target_table}
              </td>
              <td className="row-action">
                <Button
                  size="small"
                  aria-label={`Show ${d.title} again`}
                  onClick={() =>
                    api.archiveDefinition(d.definition_id, true).then(onChange, (e: Error) => setError(e.message))
                  }
                >
                  Show again
                </Button>
              </td>
            </tr>
          ))}
        </tbody>
      </Table>
    </>
  );
}

export function DefinitionList({
  items,
  onStarted,
}: {
  items: DefinitionListItem[];
  onStarted: () => void;
}) {
  const [view, setView] = useState(lastView);
  const change = (part: Partial<ListView>) => {
    lastView = { ...view, ...part };
    setView(lastView);
  };
  const clear = () => change({ q: "", status: "", kind: "", migration: "" });
  const shown = applyView(items, view);
  const counts = statusCounts(items, view);
  const total = counts.reduce((sum, [, n]) => sum + n, 0);
  const onSort = (sort: Sort<SortKey>) => change({ sort });
  const migrations = new Map(items.filter((d) => d.migration_id).map((d) => [d.migration_id!, d.migration_name!]));

  return (
    <>
      <div className="toolbar">
        <div className="search-box">
          <Icon name="search" />
          <input
            type="search"
            aria-label="Search by name or table"
            placeholder="Search by name or table"
            value={view.q}
            onChange={(e) => change({ q: e.target.value })}
          />
        </div>
        <Select aria-label="Kind of check" value={view.kind} onChange={(e) => change({ kind: e.target.value })}>
          <option value="">All kinds</option>
          <option value="rows">Row checks</option>
          <option value="measure">Measure checks</option>
        </Select>
        {migrations.size > 0 && (
          <Select aria-label="Migration" value={view.migration} onChange={(e) => change({ migration: e.target.value })}>
            <option value="">All migrations</option>
            {[...migrations].map(([id, name]) => (
              <option key={id} value={id}>
                {name}
              </option>
            ))}
            <option value="none">Not in a migration</option>
          </Select>
        )}
        <span className="hint toolbar-count" role="status">
          {shown.length === items.length ? `${items.length} checks` : `${shown.length} of ${items.length} checks`}
        </span>
      </div>
      <div className="chips" role="group" aria-label="Filter by latest result">
        <button
          type="button"
          className={`chip ${view.status ? "" : "on"}`}
          aria-pressed={!view.status}
          onClick={() => change({ status: "" })}
        >
          All <span className="chip-n">{total}</span>
        </button>
        {counts.map(([s, n]) => (
          <button
            key={s}
            type="button"
            className={`chip ${view.status === s ? "on" : ""}`}
            aria-pressed={view.status === s}
            onClick={() => change({ status: view.status === s ? "" : s })}
          >
            {s === "NONE" ? "No runs" : statusLabel(s)} <span className="chip-n">{n}</span>
          </button>
        ))}
      </div>
      {shown.length === 0 ? (
        <EmptyState title="No checks match" action={<Button onClick={clear}>Clear filters</Button>}>
          Try another name, result or kind.
        </EmptyState>
      ) : (
        <Table page className="definitions">
          <thead>
            <tr>
              <SortHeader label="Name" col="name" sort={view.sort} onSort={onSort} />
              <th>Source → target</th>
              <SortHeader label="Latest result" col="result" sort={view.sort} onSort={onSort} />
              <SortHeader label="Last run" col="ran" first="desc" sort={view.sort} onSort={onSort} />
              <th>Schedule</th>
              <th>
                <span className="sr-only">Run</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {shown.map((d) => (
              <DefinitionRow key={d.definition_id} d={d} onStarted={onStarted} />
            ))}
          </tbody>
        </Table>
      )}
    </>
  );
}

function DefinitionRow({ d, onStarted }: { d: DefinitionListItem; onStarted: () => void }) {
  const run = useRunNow(d.definition_id, onStarted);
  const last = d.latest_run;
  const running = d.active_runs > 0;
  return (
    <>
      <tr className={last?.status === "FAILED" || last?.status === "ERROR" ? "row-bad" : undefined}>
        <td>
          <span className="def-name">
            <Link to={`/definitions/${d.definition_id}`}>
              <Breakable text={d.title} />
            </Link>
          </span>
          <div className="hint">{d.kind === "measure" ? "Measure check · consumption layer" : "Row check"}
            {d.migration_name && ` · ${d.migration_name}`}
          </div>
          {d.description && (
            <div className="hint clamp" title={d.description}>
              {d.description}
            </div>
          )}
        </td>
        <td className="mono small tables">
          <div>
            <SystemIcon system={d.source_system} /> <Breakable text={d.source_table} />
          </div>
          <div>
            <SystemIcon system={d.target_system} /> <Breakable text={d.target_table} />
          </div>
        </td>
        <td>
          <StatusBadge status={last?.status} />
          {last?.status === "FAILED" && !!last.checks_failed && (
            <div className="hint">
              {last.checks_failed} of {last.checks_total} checks failed
            </div>
          )}
          {last?.status === "ERROR" && last.error_message && (
            <div className="hint clamp" title={last.error_message}>
              {last.error_message}
            </div>
          )}
        </td>
        <td className="ran">
          {last ? (
            <>
              {last.has_results ? (
                <Link to={`/runs/${last.run_id}`}>{when(last.started_at)}</Link>
              ) : (
                when(last.started_at)
              )}
              <div className="hint">{ago(last.started_at)}</div>
            </>
          ) : (
            "—"
          )}
        </td>
        <td className="small">
          {d.schedule ? (
            <>
              {describeCron(d.schedule.cron, d.schedule.timezone)}
              {d.schedule.paused && <div className="hint">Paused</div>}
            </>
          ) : (
            "—"
          )}
        </td>
        <td className="row-action">
          <Button
            size="small"
            disabled={run.busy || running}
            aria-label={`Run ${d.title}`}
            onClick={() => run.start()}
          >
            {run.busy ? "Checking…" : running ? "Running…" : "Run"}
          </Button>
        </td>
      </tr>
      {run.error && (
        <tr>
          <td colSpan={6}>
            <RunError error={run.error} />
          </td>
        </tr>
      )}
    </>
  );
}
