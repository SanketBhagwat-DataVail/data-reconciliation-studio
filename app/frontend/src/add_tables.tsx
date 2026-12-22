// Add tables to a migration: a whole schema at once (tables paired by name, keys suggested,
// one check each), or reconciliations that already exist.

import { useEffect, useRef, useState } from "react";
import { api, type Migration, type MigrationItem, type NewItem, type Suggestion } from "./api";
import { emptyForm, emptyTable, rowsFromSuggestion, toConfig, type TableSel } from "./form";
import {
  Button,
  ButtonLink,
  Card,
  Empty,
  ErrorState,
  Icon,
  Notice,
  PageHeader,
  Skeleton,
  Spinner,
  Table,
  Tabs,
  num,
  useLeaveWarning,
  useLoad,
} from "./ui";
import { TablePicker } from "./wizard";

export function AddTablesPage({ id }: { id: string }) {
  const [load, retry] = useLoad(() => Promise.all([api.migration(id), api.definitions()]), [id]);
  const [how, setHow] = useState<"schema" | "existing">("schema");
  if (load.state === "loading")
    return (
      <Card>
        <Skeleton lines={6} />
      </Card>
    );
  if (load.state === "error") return <ErrorState message={load.message} status={load.status} retry={retry} />;
  const m = load.data[0].migration;
  const free = load.data[1].definitions.filter((d) => !d.migration_id);
  return (
    <>
      <PageHeader
        crumbs={[
          { label: "Migrations", to: "/migrations" },
          { label: m.name, to: `/migrations/${id}` },
          { label: "Add tables" },
        ]}
        title="Add tables"
        description="Tables become part of the migration's scope, each with its own check."
      />
      <Tabs
        label="How to add tables"
        value={how}
        onChange={setHow}
        tabs={[
          { key: "schema", label: "A whole schema" },
          { key: "existing", label: "Existing reconciliations" },
        ]}
      />
      {how === "schema" ? (
        <SchemaPairs m={m} taken={load.data[1].definitions.map((d) => d.name.toLowerCase())} />
      ) : (
        <Existing m={m} free={free} />
      )}
    </>
  );
}

// ---------- existing reconciliations ----------

function Existing({ m, free }: { m: Migration; free: { definition_id: string; title: string; source_table: string; target_table: string }[] }) {
  const [picked, setPicked] = useState<string[]>([]);
  const [area, setArea] = useState("");
  const [error, setError] = useState<string | null>(null);
  if (!free.length)
    return <Empty title="Nothing to add">Every reconciliation you can see already belongs to a migration.</Empty>;
  const add = async () => {
    try {
      await api.addItems(
        m.migration_id,
        free.filter((d) => picked.includes(d.definition_id)).map((d) => ({ title: d.title, area, definition_id: d.definition_id })),
      );
      window.location.hash = `#/migrations/${m.migration_id}`;
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };
  return (
    <>
      {error && <Notice tone="error">{error}</Notice>}
      <Table page>
        <thead>
          <tr>
            <th>
              <span className="sr-only">Add</span>
            </th>
            <th>Reconciliation</th>
            <th>Source</th>
            <th>Target</th>
          </tr>
        </thead>
        <tbody>
          {free.map((d) => (
            <tr key={d.definition_id}>
              <td>
                <input
                  type="checkbox"
                  aria-label={`Add ${d.title}`}
                  checked={picked.includes(d.definition_id)}
                  onChange={(e) =>
                    setPicked(e.target.checked ? [...picked, d.definition_id] : picked.filter((x) => x !== d.definition_id))
                  }
                />
              </td>
              <td className="def-name">{d.title}</td>
              <td className="mono small wrap-any">{d.source_table}</td>
              <td className="mono small wrap-any">{d.target_table}</td>
            </tr>
          ))}
        </tbody>
      </Table>
      <div className="step-footer">
        <label className="footer-field">
          Business area <input value={area} maxLength={80} placeholder="Optional" onChange={(e) => setArea(e.target.value)} />
        </label>
        <Button variant="primary" className="push" disabled={!picked.length} onClick={() => void add()}>
          Add {picked.length || ""} to the migration
        </Button>
      </div>
    </>
  );
}

// ---------- a whole schema ----------

type RowState = "looking" | "ready" | "saving" | "done" | "error";

interface Pair {
  id: string;
  source: TableSel;
  target: TableSel;
  include: boolean;
  title: string;
  area: string;
  /** Target column names, comma-separated. */
  key: string;
  keyFrom: "suggested" | "none" | "typed";
  state: RowState;
  message: string;
  suggestion: Suggestion | null;
  /** The migration item that is waiting for this check, if any. */
  item: string | null;
}

const plain = (t: string) => t.toLowerCase().replace(/[^a-z0-9]/g, "");
const full = (t: TableSel) => `${t.catalog}.${t.schema}.${t.table}`;

/** orders_header -> "Orders header" */
const readable = (t: string) => {
  const words = t.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/_+/g, " ").trim().toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
};

/** The name wanted for a table's check: migration and table, as an identifier. */
function nameBase(m: Migration, table: string): string {
  const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
  const base = `${slug(m.name)}_${slug(table)}`;
  return (/^[a-z_]/.test(base) ? base : `m_${base}`).slice(0, 240);
}

/** The server's free name (it knows hidden reconciliations too), made unique within this
 * batch: two tables can give the same name. */
function checkName(free: string, taken: Set<string>): string {
  let name = free;
  for (let n = 2; taken.has(name); n++) name = `${free}_${n}`;
  taken.add(name);
  return name;
}

const newPair = (source: TableSel, target: TableSel, item?: MigrationItem): Pair => ({
  id: `${full(source)}>${full(target)}`,
  source,
  target,
  include: true,
  title: item?.title ?? readable(target.table),
  area: item?.area ?? "",
  key: "",
  keyFrom: "none",
  state: "looking",
  message: "",
  suggestion: null,
  item: item?.item_id ?? null,
});

const select = (name: string): TableSel => {
  const [catalog, schema, table] = name.split(".");
  return { catalog, schema, table };
};

/** Run `fn` over the items, a few at a time. */
async function each<T>(items: T[], fn: (x: T) => Promise<void>) {
  const queue = [...items];
  const worker = async () => {
    for (let x = queue.shift(); x !== undefined; x = queue.shift()) await fn(x);
  };
  await Promise.all([worker(), worker(), worker()]);
}

function SchemaPairs({ m, taken }: { m: Migration; taken: string[] }) {
  const [source, setSource] = useState<TableSel>(emptyTable);
  const [target, setTarget] = useState<TableSel>(emptyTable);
  const [pairs, setPairs] = useState<Pair[] | null>(null);
  const [alone, setAlone] = useState<{ source: string[]; target: string[] }>({ source: [], target: [] });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [runNow, setRunNow] = useState(true);
  useLeaveWarning(busy);
  const names = useRef(new Set(taken));
  // A search that was replaced by a newer one must not write into its rows.
  const round = useRef(0);

  const change = (id: string, part: Partial<Pair>) =>
    setPairs((all) => all && all.map((p) => (p.id === id ? { ...p, ...part } : p)));

  const look = async (list: Pair[]) => {
    const mine = ++round.current;
    setPairs(list);
    await each(list, async (p) => {
      let part: Partial<Pair>;
      try {
        const s = await api.suggest({
          source_table: full(p.source),
          target_table: full(p.target),
          pairs: true,
          name_base: nameBase(m, p.target.table),
        });
        const single = s.key_profile?.columns.find((c) => c.unique);
        const key = single ? [single.column] : (s.key_pair ?? []);
        const usable = s.mapping.some((x) => x.source && x.compatible);
        part = usable
          ? {
              state: "ready",
              suggestion: s,
              key: key.join(", "),
              keyFrom: key.length ? "suggested" : "none",
              message: s.key_profile ? `${num(s.key_profile.rows)} rows` : "",
            }
          : { state: "error", include: false, message: "No columns in common." };
      } catch (e) {
        part = { state: "error", include: false, message: e instanceof Error ? e.message : String(e) };
      }
      if (round.current === mine) change(p.id, part);
    });
  };

  // Tables already in scope that still need a check come first, without picking a schema.
  useEffect(() => {
    const waiting = m.items.filter((i) => !i.definition_id);
    if (waiting.length) void look(waiting.map((i) => newPair(select(i.source_table), select(i.target_table), i)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const find = async () => {
    setError(null);
    setBusy(true);
    try {
      const [s, t] = await Promise.all([
        api.tables(source.catalog, source.schema),
        api.tables(target.catalog, target.schema),
      ]);
      const inScope = new Set(m.items.map((i) => `${i.source_table}>${i.target_table}`.toLowerCase()));
      const byName = new Map(s.items.map((x) => [plain(x), x]));
      const found: Pair[] = [];
      const used = new Set<string>();
      let already = 0;
      for (const x of t.items) {
        const match = byName.get(plain(x));
        if (!match) continue;
        used.add(match);
        const p = newPair({ ...source, table: match }, { ...target, table: x });
        if (inScope.has(p.id.toLowerCase())) already += 1;
        else found.push(p);
      }
      setAlone({
        source: s.items.filter((x) => !used.has(x)),
        target: t.items.filter((x) => !byName.has(plain(x))),
      });
      if (!found.length)
        setError(
          already
            ? "Every pair of tables in these schemas is already in the migration."
            : "No tables with the same name in both schemas.",
        );
      setBusy(false);
      await look(found);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  };

  const keysOf = (p: Pair) => p.key.split(",").map((k) => k.trim()).filter(Boolean);
  const problem = (p: Pair): string | null => {
    const keys = keysOf(p);
    if (!keys.length) return "Enter the key: the columns that identify a row.";
    const known = p.suggestion?.mapping.filter((x) => x.source).map((x) => x.target.toLowerCase()) ?? [];
    const bad = keys.find((k) => !known.includes(k.toLowerCase()));
    return bad ? `${bad} isn't a column of both tables.` : null;
  };

  const chosen = (pairs ?? []).filter((p) => p.include && (p.state === "ready" || p.state === "error") && p.suggestion);
  const blocked = chosen.filter(problem).length;
  const looking = (pairs ?? []).some((p) => p.state === "looking");

  const create = async () => {
    setBusy(true);
    setError(null);
    let failed = 0;
    await each(chosen, async (p) => {
      change(p.id, { state: "saving", message: "" });
      try {
        const lower = keysOf(p).map((k) => k.toLowerCase());
        const keys = p.suggestion!.mapping.map((x) => x.target).filter((x) => lower.includes(x.toLowerCase()));
        const config = toConfig({
          ...emptyForm(),
          name: checkName(p.suggestion!.name, names.current),
          source: p.source,
          target: p.target,
          rows: rowsFromSuggestion(p.suggestion!, keys),
        });
        const saved = await api.save(config);
        const place = { title: p.title.trim() || readable(p.target.table), area: p.area, definition_id: saved.definition_id };
        if (p.item) await api.updateItem(m.migration_id, p.item, place);
        else await api.addItems(m.migration_id, [place satisfies NewItem]);
        let message = "";
        if (runNow)
          try {
            await api.runNow(saved.definition_id, { request_key: crypto.randomUUID() });
          } catch (e) {
            message = `Added, but not started: ${e instanceof Error ? e.message : String(e)}`;
          }
        change(p.id, { state: "done", message });
        if (message) failed += 1;
      } catch (e) {
        failed += 1;
        const issues = (e as { body?: { issues?: { severity: string; message: string }[] } }).body?.issues;
        const why = issues?.find((i) => i.severity === "error")?.message ?? (e instanceof Error ? e.message : String(e));
        change(p.id, { state: "error", message: why });
      }
    });
    setBusy(false);
    if (!failed) window.location.hash = `#/migrations/${m.migration_id}`;
  };

  return (
    <>
      <Card>
        <div className="two">
          <TablePicker label="Source schema" help="Where the tables come from." side="source" schemaOnly value={source} onChange={setSource} />
          <TablePicker label="Target schema" help="Where they were migrated to." side="target" schemaOnly value={target} onChange={setTarget} />
        </div>
        <div className="actions">
          <Button variant={pairs ? "secondary" : "primary"} disabled={busy || looking || !source.schema || !target.schema} onClick={() => void find()}>
            Find matching tables
          </Button>
        </div>
      </Card>
      {error && <Notice tone="warning">{error}</Notice>}
      {pairs && pairs.length > 0 && (
        <>
          <h2>
            {pairs.length === 1 ? "1 table" : `${pairs.length} tables`} found{" "}
            {looking && (
              <span className="hint" role="status">
                <Spinner /> Looking for keys…
              </span>
            )}
          </h2>
          <Table page className="pairs">
            <thead>
              <tr>
                <th>
                  <span className="sr-only">Include</span>
                </th>
                <th>Name</th>
                <th>Business area</th>
                <th>Source → target</th>
                <th>Key</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {pairs.map((p) => {
                const locked = busy || p.state === "done" || p.state === "looking" || !p.suggestion;
                const wrong = p.include && p.suggestion && p.state !== "done" ? problem(p) : null;
                return (
                  <tr key={p.id} className={p.include ? undefined : "row-muted"}>
                    <td>
                      <input type="checkbox" aria-label={`Include ${p.title}`} checked={p.include} disabled={locked} onChange={(e) => change(p.id, { include: e.target.checked })} />
                    </td>
                    <td>
                      <input aria-label={`Name of ${p.target.table}`} value={p.title} maxLength={120} disabled={busy || p.state === "done"} onChange={(e) => change(p.id, { title: e.target.value })} />
                    </td>
                    <td>
                      <input aria-label={`Business area of ${p.title}`} value={p.area} maxLength={80} placeholder="Optional" disabled={busy || p.state === "done"} onChange={(e) => change(p.id, { area: e.target.value })} />
                    </td>
                    <td className="mono small tables">
                      <div>{full(p.source)}</div>
                      <div>→ {full(p.target)}</div>
                    </td>
                    <td>
                      <input className="mono" aria-label={`Key of ${p.title}`} aria-invalid={Boolean(wrong) || undefined} value={p.key} disabled={locked} placeholder={p.state === "looking" ? "Looking…" : "column, column"} onChange={(e) => change(p.id, { key: e.target.value, keyFrom: "typed" })} />
                      <div className={wrong ? "error-text small" : "hint"}>
                        {wrong ?? (p.keyFrom === "suggested" ? "Unique in the target" : "")}
                      </div>
                    </td>
                    <td className="small">
                      <PairState p={p} />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </Table>
          {(alone.source.length > 0 || alone.target.length > 0) && (
            <Notice title="Tables without a partner">
              {alone.source.length > 0 && <div>Only in the source: {alone.source.join(", ")}</div>}
              {alone.target.length > 0 && <div>Only in the target: {alone.target.join(", ")}</div>}
            </Notice>
          )}
          <div className="step-footer">
            <label className="check">
              <input type="checkbox" checked={runNow} disabled={busy} onChange={(e) => setRunNow(e.target.checked)} />
              <span>Run the checks straight away</span>
            </label>
            {blocked > 0 && <span className="step-footer-hint">{blocked === 1 ? "1 table needs a key" : `${blocked} tables need a key`}, or leave them out.</span>}
            <span className="push" />
            <ButtonLink href={`#/migrations/${m.migration_id}`}>{pairs.some((p) => p.state === "done") ? "Done" : "Cancel"}</ButtonLink>
            <Button variant="primary" disabled={busy || looking || !chosen.length || blocked > 0} onClick={() => void create()}>
              {busy ? "Creating…" : `Create ${chosen.length} ${chosen.length === 1 ? "check" : "checks"}`}
            </Button>
          </div>
        </>
      )}
    </>
  );
}

function PairState({ p }: { p: Pair }) {
  if (p.state === "looking" || p.state === "saving")
    return (
      <span className="hint">
        <Spinner /> {p.state === "looking" ? "Reading" : "Saving"}
      </span>
    );
  if (p.state === "done")
    return (
      <>
        <span className="ok-text">
          <Icon name="passed" /> Added
        </span>
        {p.message && <div className="error-text">{p.message}</div>}
      </>
    );
  if (p.state === "error") return <span className="error-text">{p.message}</span>;
  return <span className="hint">{p.message}</span>;
}
