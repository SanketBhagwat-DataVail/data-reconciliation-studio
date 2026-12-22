// Migrations: the list, the form, and one migration with its tables, issues and report.

import { useState } from "react";
import { api, type Migration, type MigrationFields, type MigrationItem } from "./api";
import { groupByArea, headline, hiddenNote, needsAttention, resultLink } from "./overview";
import { POLL_MS } from "./pages";
import { BUCKETS, BucketBadge, Legend, ProgressBar, bucketLabel, tables } from "./progress";
import { Report } from "./report";
import {
  Breakable,
  Button,
  ButtonLink,
  Card,
  EmptyState,
  ErrorState,
  Field,
  Icon,
  Link,
  Notice,
  PageHeader,
  Skeleton,
  SystemIcon,
  Table,
  Tabs,
  Warnings,
  ago,
  num,
  systemLabel,
  useInterval,
  useLeaveWarning,
  useLoad,
  when,
} from "./ui";
import { appLink, downloadCsv, fileName, stamp } from "./csv";
import { itemFindings, limitWords, matchPct } from "./wording";

const LIST = { label: "Migrations", to: "/migrations" };

// ---------- list ----------

export function MigrationsPage() {
  const [load, retry, refresh] = useLoad(api.migrations, []);
  const running = load.state === "ready" && load.data.migrations.some((m) => m.summary.running);
  useInterval(() => refresh(false), POLL_MS, running);
  const add = (
    <ButtonLink variant="primary" href="#/migrations/new">
      New migration
    </ButtonLink>
  );
  return (
    <>
      <PageHeader
        title="Migrations"
        description="Each migration groups the tables that move from one system to another."
        actions={add}
      />
      {load.state === "loading" && (
        <Card>
          <Skeleton lines={5} />
        </Card>
      )}
      {load.state === "error" && <ErrorState message={load.message} status={load.status} retry={retry} />}
      {load.state === "ready" && (
        <>
          <Warnings items={load.data.warnings} />
          {load.data.migrations.length === 0 ? (
            <EmptyState title="No migrations yet" action={add}>
              Create one, then add the tables you are moving.
            </EmptyState>
          ) : (
            <div className="cards">
              {load.data.migrations.map((m) => (
                <a key={m.migration_id} className="panel choice" href={`#/migrations/${m.migration_id}`}>
                  <h2>
                    {m.name} <Icon name="chevron" />
                  </h2>
                  <p className="sub">
                    {m.source_label} <Icon name="arrow" /> {m.target_label}
                  </p>
                  <p className="card-line">{headline(m)}</p>
                  <ProgressBar counts={m.summary.counts} />
                  <Legend counts={m.summary.counts} />
                  <p className="hint">
                    {m.summary.running > 0
                      ? `${tables(m.summary.running)} being checked now`
                      : m.summary.last_run_at
                        ? `Last check ${ago(m.summary.last_run_at)}`
                        : "No checks have run yet"}
                  </p>
                </a>
              ))}
            </div>
          )}
        </>
      )}
    </>
  );
}

// ---------- new / edit ----------

export function MigrationFormPage({ id }: { id?: string }) {
  const [load, retry] = useLoad(() => (id ? api.migration(id) : Promise.resolve(null)), [id]);
  if (load.state === "loading")
    return (
      <Card>
        <Skeleton lines={5} />
      </Card>
    );
  if (load.state === "error") return <ErrorState message={load.message} status={load.status} retry={retry} />;
  return <MigrationForm m={load.data?.migration ?? null} />;
}

function MigrationForm({ m }: { m: Migration | null }) {
  const [f, setF] = useState<MigrationFields>({
    name: m?.name ?? "",
    description: m?.description ?? "",
    source_label: m?.source_label ?? "",
    target_label: m?.target_label ?? "",
  });
  const [tried, setTried] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const set = (part: Partial<MigrationFields>) => setF({ ...f, ...part });
  const missing = (v: string, text: string) => (tried && !v.trim() ? text : undefined);
  const save = async () => {
    setTried(true);
    if (!f.name.trim() || !f.source_label.trim() || !f.target_label.trim()) return;
    setBusy(true);
    setError(null);
    try {
      if (m) await api.updateMigration(m.migration_id, f);
      const id = m?.migration_id ?? (await api.createMigration(f)).migration_id;
      window.location.hash = m ? `#/migrations/${id}` : `#/migrations/${id}/add`;
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  };
  const remove = async () => {
    if (!m || !window.confirm(`Remove "${m.name}"? Its reconciliations and their runs are kept.`)) return;
    try {
      await api.archiveMigration(m.migration_id);
      window.location.hash = "#/migrations";
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };
  return (
    <>
      <PageHeader
        crumbs={m ? [LIST, { label: m.name, to: `/migrations/${m.migration_id}` }, { label: "Edit" }] : [LIST, { label: "New" }]}
        title={m ? "Edit migration" : "New migration"}
        description={m ? undefined : "Give it a name and say what moves where. You add the tables next."}
      />
      {error && <Notice tone="error">{error}</Notice>}
      <form
        className="panel narrow-form"
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <Field label="Name" error={missing(f.name, "Enter a name.")}>
          <input value={f.name} maxLength={120} placeholder="Retail data warehouse" onChange={(e) => set({ name: e.target.value })} />
        </Field>
        <Field label="Moving from" help="In your own words." error={missing(f.source_label, "Say what it moves from.")}>
          <input value={f.source_label} maxLength={120} placeholder="SQL Server (on premises)" onChange={(e) => set({ source_label: e.target.value })} />
        </Field>
        <Field label="Moving to" error={missing(f.target_label, "Say what it moves to.")}>
          <input value={f.target_label} maxLength={120} placeholder="Databricks lakehouse" onChange={(e) => set({ target_label: e.target.value })} />
        </Field>
        <Field label="Description (optional)">
          <textarea rows={3} value={f.description} maxLength={1000} onChange={(e) => set({ description: e.target.value })} />
        </Field>
        <div className="actions">
          <Button type="submit" variant="primary" disabled={busy}>
            {busy ? "Saving…" : m ? "Save" : "Create and add tables"}
          </Button>
          <ButtonLink href={m ? `#/migrations/${m.migration_id}` : "#/migrations"}>Cancel</ButtonLink>
          {m && (
            <Button variant="danger" className="push" onClick={() => void remove()}>
              Remove migration
            </Button>
          )}
        </div>
      </form>
    </>
  );
}

// ---------- one migration ----------

const TABS = ["tables", "issues", "report"] as const;
type Tab = (typeof TABS)[number];

export function MigrationPage({ id, tab: wanted }: { id: string; tab: string | null }) {
  const [load, retry, refresh] = useLoad(() => api.migration(id), [id]);
  const runs = useRunAll(() => refresh());
  const m = load.state === "ready" ? load.data.migration : null;
  useInterval(() => refresh(false), POLL_MS, Boolean(m?.summary.running) || runs.busy);
  const tab: Tab = TABS.find((t) => t === wanted) ?? "tables";

  if (load.state === "loading")
    return (
      <>
        <PageHeader crumbs={[LIST, { label: "…" }]} title="Migration" />
        <Card>
          <Skeleton lines={3} />
        </Card>
        <Card>
          <Skeleton lines={8} />
        </Card>
      </>
    );
  if (load.state === "error" || !m)
    return load.state === "error" && load.status !== 404 ? (
      <ErrorState message={load.message} status={load.status} retry={retry} />
    ) : (
      <EmptyState title="Migration not found" action={<Link to="/migrations">Back to the migrations</Link>}>
        It doesn't exist, or you can't read any of its tables.
      </EmptyState>
    );

  const attention = needsAttention(m.items);
  const ready = m.items.filter((i) => i.definition_id && !i.running);
  return (
    <>
      <PageHeader
        crumbs={[LIST, { label: m.name }]}
        title={m.name}
        description={
          <>
            {m.source_label} <Icon name="arrow" /> {m.target_label}
            {m.description && <span className="block">{m.description}</span>}
          </>
        }
        actions={
          <>
            <ButtonLink variant="quiet" href={`#/migrations/${id}/edit`}>
              Edit
            </ButtonLink>
            <ButtonLink href={`#/migrations/${id}/add`}>Add tables</ButtonLink>
            <Button variant="primary" disabled={runs.busy || !ready.length} onClick={() => void runs.start(ready)}>
              <Icon name="play" /> {runs.busy ? `Starting ${runs.done} of ${runs.total}…` : "Run all"}
            </Button>
          </>
        }
      />
      <Warnings items={load.data.warnings} />
      <RunAllResult r={runs} />
      <section className="panel progress-card" aria-label="Progress">
        <p className="hero-line" role="status">
          {headline(m)}
        </p>
        <ProgressBar counts={m.summary.counts} size="lg" />
        <Legend counts={m.summary.counts} />
      </section>
      <Tabs<Tab>
        label="Migration"
        value={tab}
        onChange={(t) => window.location.replace(`#/migrations/${id}${t === "tables" ? "" : `?tab=${t}`}`)}
        tabs={[
          { key: "tables", label: <>Tables <span className="tab-n">{m.items.length}</span></> },
          { key: "issues", label: <>Issues {attention.length > 0 && <span className="tab-n">{attention.length}</span>}</> },
          { key: "report", label: "Report" },
        ]}
      />
      {tab === "tables" && <TablesTab m={m} onChange={() => refresh()} onRun={(i) => void runs.start([i])} busy={runs.busy} />}
      {tab === "issues" && <IssuesTab m={m} items={attention} unchecked={m.summary.counts.not_checked} />}
      {tab === "report" && <Report m={m} />}
    </>
  );
}

// ---------- run all ----------

/** Starts a run for each table, a few at a time. Each start is checked by the server as usual. */
export function useRunAll(onStarted: () => void) {
  const [state, setState] = useState<{
    busy: boolean;
    done: number;
    total: number;
    refused: { title: string; why: string }[];
  }>({ busy: false, done: 0, total: 0, refused: [] });
  useLeaveWarning(state.busy);
  const start = async (items: { title: string; definition_id: string | null }[]) => {
    const queue = items.filter((i) => i.definition_id);
    const total = queue.length;
    const refused: { title: string; why: string }[] = [];
    let done = 0;
    setState({ busy: true, done, total, refused });
    const worker = async () => {
      for (let i = queue.shift(); i; i = queue.shift()) {
        try {
          await api.runNow(i.definition_id!, { request_key: crypto.randomUUID() });
        } catch (e) {
          refused.push({ title: i.title, why: e instanceof Error ? e.message : String(e) });
        }
        done += 1;
        setState({ busy: true, done, total, refused });
      }
    };
    await Promise.all([worker(), worker(), worker(), worker()]);
    setState({ busy: false, done, total, refused });
    onStarted();
  };
  return { ...state, start };
}

export function RunAllResult({ r }: { r: ReturnType<typeof useRunAll> }) {
  if (r.busy || !r.total) return null;
  const started = r.total - r.refused.length;
  return (
    <>
      {started > 0 && (
        <Notice tone="success">
          {started === 1 ? "1 check started." : `${started} checks started.`} Results appear here by themselves.
        </Notice>
      )}
      {r.refused.length > 0 && (
        <Notice tone="error" title={`${r.refused.length === 1 ? "1 check wasn't" : `${r.refused.length} checks weren't`} started`}>
          {r.refused.map((x) => (
            <div key={x.title}>
              {x.title}: {x.why}
            </div>
          ))}
        </Notice>
      )}
    </>
  );
}

// ---------- tables ----------

function TablesTab(props: { m: Migration; onChange: () => void; onRun: (i: MigrationItem) => void; busy: boolean }) {
  const { m, onChange, onRun, busy } = props;
  const [q, setQ] = useState("");
  const [state, setState] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  if (!m.items.length)
    return (
      <EmptyState
        title="No tables yet"
        action={
          <ButtonLink variant="primary" href={`#/migrations/${m.migration_id}/add`}>
            Add tables
          </ButtonLink>
        }
      >
        {m.hidden_items ? hiddenNote(m.hidden_items) : "Add a whole schema at once, or pick checks that already exist."}
      </EmptyState>
    );
  const text = q.trim().toLowerCase();
  const shown = m.items.filter(
    (i) =>
      (!state || i.bucket === state) &&
      (!text || [i.title, i.area, i.source_table, i.target_table].some((s) => s.toLowerCase().includes(text))),
  );
  return (
    <>
      <div className="toolbar spaced">
        <div className="search-box">
          <Icon name="search" />
          <input type="search" aria-label="Search tables" placeholder="Search tables" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        <div className="chips" role="group" aria-label="Filter by state">
          {[{ key: "", label: "All" }, ...BUCKETS.filter((b) => m.summary.counts[b.key])].map((b) => (
            <button key={b.key} type="button" className={`chip ${state === b.key ? "on" : ""}`} aria-pressed={state === b.key} onClick={() => setState(b.key)}>
              {b.label} <span className="chip-n">{b.key ? m.summary.counts[b.key as "passed"] : m.items.length}</span>
            </button>
          ))}
        </div>
        <Button
          className="push"
          title={shown.length === m.items.length ? "Every table, with its latest result" : "The tables shown, with their latest result"}
          onClick={() => downloadTables(m, shown)}
        >
          <Icon name="download" /> Download CSV
        </Button>
      </div>
      {shown.length === 0 ? (
        <EmptyState title="No tables match" action={<Button onClick={() => { setQ(""); setState(""); }}>Clear filters</Button>} />
      ) : (
        <Table page className="definitions">
          <thead>
            <tr>
              <th>Table</th>
              <th>Source → target</th>
              <th className="num">Source rows</th>
              <th className="num">Target rows</th>
              <th className="num">Rows that match</th>
              <th>Result</th>
              <th>
                <span className="sr-only">Actions</span>
              </th>
            </tr>
          </thead>
          {groupByArea(shown).map(([area, items]) => (
            <tbody key={area}>
              <tr className="group-row">
                <th colSpan={7} scope="colgroup">
                  {area}
                </th>
              </tr>
              {items.map((i) =>
                editing === i.item_id ? (
                  <EditRow key={i.item_id} m={m} i={i} onDone={(changed) => { setEditing(null); if (changed) onChange(); }} />
                ) : (
                  <ItemRow key={i.item_id} m={m} i={i} busy={busy} onRun={() => onRun(i)} onEdit={() => setEditing(i.item_id)} />
                ),
              )}
            </tbody>
          ))}
        </Table>
      )}
      {m.hidden_items > 0 && <p className="hint">{hiddenNote(m.hidden_items)}</p>}
    </>
  );
}

function ItemRow(props: { m: Migration; i: MigrationItem; busy: boolean; onRun: () => void; onEdit: () => void }) {
  const { m, i, busy, onRun, onEdit } = props;
  const last = i.last_run;
  return (
    <tr className={i.bucket === "failed" ? "row-bad" : undefined}>
      <td>
        <span className="def-name">
          {i.definition_id ? <Link to={`/definitions/${i.definition_id}`}>{i.title}</Link> : i.title}
        </span>
        <div className="hint">{i.kind === "measure" ? "Measure check · consumption layer" : i.join_keys.length ? `Key: ${i.join_keys.join(", ")}` : "No check yet"}</div>
      </td>
      <td className="mono small tables">
        <div>
          <SystemIcon system={i.source_system} /> <Breakable text={i.source_table} />
        </div>
        <div>
          <SystemIcon system={i.target_system} /> <Breakable text={i.target_table} />
        </div>
      </td>
      <td className="num">{num(last?.source_rows)}</td>
      <td className="num">{num(last?.target_rows)}</td>
      <td className="num">
        {i.rows ? matchPct(i.rows.match_pct) : "—"}
        {i.rows && i.rows.different > 0 && <div className="hint">{num(i.rows.different)} differ</div>}
      </td>
      <td>
        {last?.has_results ? (
          <a className="badge-link" href={`#${resultLink(i)}`} title="Open the results">
            <BucketBadge item={i} />
          </a>
        ) : (
          <BucketBadge item={i} />
        )}
        <div className="hint" title={last ? when(last.started_at) : undefined}>
          {i.running ? (
            <>
              <span className="live-dot" aria-hidden /> Checking now
            </>
          ) : i.outdated ? (
            "Settings changed; run it again"
          ) : last ? (
            ago(last.started_at)
          ) : i.definition_id ? (
            "Ready to run"
          ) : (
            "Needs a check"
          )}
        </div>
      </td>
      <td className="row-action">
        <Button size="small" variant="quiet" aria-label={`Edit ${i.title}`} onClick={onEdit}>
          Edit
        </Button>{" "}
        {i.definition_id ? (
          <Button size="small" disabled={busy || i.running} aria-label={`Run ${i.title}`} onClick={onRun}>
            {i.running ? "Running…" : "Run"}
          </Button>
        ) : (
          <ButtonLink size="small" href={`#/migrations/${m.migration_id}/add`}>
            Set up
          </ButtonLink>
        )}
      </td>
    </tr>
  );
}

function EditRow({ m, i, onDone }: { m: Migration; i: MigrationItem; onDone: (changed: boolean) => void }) {
  const [title, setTitle] = useState(i.title);
  const [area, setArea] = useState(i.area);
  const [error, setError] = useState<string | null>(null);
  const act = async (fn: () => Promise<unknown>) => {
    try {
      await fn();
      onDone(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };
  return (
    <tr>
      <td colSpan={7}>
        <form
          className="edit-row"
          onSubmit={(e) => {
            e.preventDefault();
            void act(() => api.updateItem(m.migration_id, i.item_id, { title, area }));
          }}
        >
          <Field label="Name">
            <input autoFocus required value={title} maxLength={120} onChange={(e) => setTitle(e.target.value)} />
          </Field>
          <Field label="Business area">
            <input value={area} maxLength={80} list="areas" onChange={(e) => setArea(e.target.value)} />
          </Field>
          <datalist id="areas">
            {[...new Set(m.items.map((x) => x.area).filter(Boolean))].map((a) => (
              <option key={a} value={a} />
            ))}
          </datalist>
          <Button type="submit" variant="primary">
            Save
          </Button>
          <Button onClick={() => onDone(false)}>Cancel</Button>
          <Button
            variant="danger"
            className="push"
            onClick={() => {
              if (window.confirm(`Take "${i.title}" out of this migration? Its reconciliation and runs are kept.`))
                void act(() => api.removeItem(m.migration_id, i.item_id));
            }}
          >
            Take out of scope
          </Button>
        </form>
        {error && <p className="error-text" role="alert">{error}</p>}
      </td>
    </tr>
  );
}

// ---------- issues ----------

// ---------- CSV ----------

const total = (i: MigrationItem) => (i.rows ? i.rows.common + i.rows.only_source + i.rows.only_target : null);
// Rounded down, like the page, so a match never looks better than it is.
const pct = (i: MigrationItem) => (i.rows ? Math.min(100, Math.floor(i.rows.match_pct * 100) / 100) : null);

function downloadTables(m: Migration, items: MigrationItem[]) {
  downloadCsv(
    fileName(m.name, "tables"),
    [
      "Table", "Business area", "Result", "Source system", "Source table", "Target system", "Target table", "Key",
      "Source rows", "Target rows", "Rows compared", "Rows changed", "Only in source", "Only in target",
      "Rows that match (%)", "Limits", "Checked", "Scheduled", "Run ID", "Link",
    ],
    items.map((i) => [
      i.title, i.area, bucketLabel(i), systemLabel(i.source_system), i.source_table, systemLabel(i.target_system), i.target_table,
      i.join_keys.join(", "), i.last_run?.source_rows, i.last_run?.target_rows, i.rows?.common, i.rows?.changed,
      i.rows?.only_source, i.rows?.only_target, pct(i), i.limits.map(limitWords).join("; "), stamp(i.last_run?.started_at),
      i.scheduled, i.last_run?.run_id, appLink(resultLink(i)),
    ]),
  );
}

function downloadIssues(m: Migration, items: MigrationItem[]) {
  downloadCsv(
    fileName(m.name, "issues"),
    ["Table", "Business area", "Result", "What was found", "Rows affected", "Rows in all", "Rows that match (%)", "Source table", "Target table", "Checked", "Run ID", "Link"],
    items.map((i) => [
      i.title, i.area, bucketLabel(i), itemFindings(i).join(" "), i.rows?.different, total(i), pct(i),
      i.source_table, i.target_table, stamp(i.last_run?.started_at), i.last_run?.run_id, appLink(resultLink(i)),
    ]),
  );
}

function IssuesTab({ m, items, unchecked }: { m: Migration; items: MigrationItem[]; unchecked: number }) {
  if (!items.length)
    return (
      <EmptyState title="No open issues">
        {unchecked ? `${tables(unchecked)} not checked yet, so this can still change.` : "Every table is validated."}
      </EmptyState>
    );
  return (
    <>
      <div className="toolbar spaced">
        <span className="hint">{items.length === 1 ? "1 open issue" : `${items.length} open issues`}, largest first</span>
        <Button className="push" onClick={() => downloadIssues(m, items)}>
          <Icon name="download" /> Download CSV
        </Button>
      </div>
      <ol className="issue-cards">
        {items.map((i) => (
          <li key={i.item_id} className={`panel issue-card ${i.bucket}`}>
            <div className="issue-head">
              <h2>{i.title}</h2>
              <BucketBadge item={i} />
              {i.area && <span className="hint">{i.area}</span>}
              <span className="hint push">Checked {ago(i.last_run?.started_at)}</span>
            </div>
            <ul className="findings">
              {itemFindings(i).map((f) => (
                <li key={f}>{f}</li>
              ))}
            </ul>
            {i.rows && i.rows.different > 0 && (
              <p className="hint">
                {num(i.rows.different)} of {num(i.rows.common + i.rows.only_source + i.rows.only_target)} rows affected;{" "}
                {matchPct(i.rows.match_pct)} match.
              </p>
            )}
            <div className="actions">
              <ButtonLink href={`#${resultLink(i)}`}>See the results</ButtonLink>
              {i.definition_id && (
                <ButtonLink variant="quiet" href={`#/definitions/${i.definition_id}`}>
                  History and settings
                </ButtonLink>
              )}
            </div>
          </li>
        ))}
      </ol>
    </>
  );
}
