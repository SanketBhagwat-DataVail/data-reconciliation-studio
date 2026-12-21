// The stored differences of a run: what row checks and measure checks share (paging, search
// by key, hidden values), and the view for row checks.

import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, type DifferenceFilter, type DifferenceGroup, type DifferenceRow, type Differences } from "./api";
import { Button, Card, ErrorState, Icon, Notice, Select, Skeleton, Table, num, useLoad } from "./ui";

const PAGE = 50;

const TYPE_LABELS: Record<string, string> = {
  value_mismatch: "Value differs",
  missing_in_target: "Missing in target",
  missing_in_source: "Missing in source",
  duplicate_key_source: "Duplicate key (source)",
  duplicate_key_target: "Duplicate key (target)",
};

const typeLabel = (t: string) => TYPE_LABELS[t] ?? t.replace(/_/g, " ");

export const isFiltered = (f: DifferenceFilter) => Boolean(f.type || f.column || f.key);

export interface DifferencesProps {
  runId: string;
  differences: Differences;
  filter: DifferenceFilter;
  setFilter: (f: DifferenceFilter) => void;
}

/** Counted from a sample, a total is a lower bound. */
export function totalText(g: DifferenceGroup) {
  return `${g.total_is_lower_bound ? "≥ " : ""}${num(g.total ?? g.stored)}`;
}

export function parseObject(json: string | null): Record<string, unknown> | null {
  if (!json?.startsWith("{")) return null;
  try {
    return JSON.parse(json) as Record<string, unknown>;
  } catch {
    return null;
  }
}

export function HiddenBadge({ d }: { d: Differences }) {
  return (
    <span className="badge muted" title={`Only members of ${d.investigators_group} see values`}>
      hidden
    </span>
  );
}

/** How much of the detail is stored, in the engine's terms. */
export function DetailNote({ d }: { d: Differences }) {
  return <Notice tone={d.complete ? "info" : "warning"}>{d.note}</Notice>;
}

export function Bar({ part, whole }: { part: number; whole: number }) {
  return (
    <span className="hot-bar" aria-hidden>
      <span style={{ width: `${whole ? Math.max(2, (100 * part) / whole) : 0}%` }} />
    </span>
  );
}

/** Search by one exact key value; runs on Enter or the button. */
export function KeySearch(props: {
  value: string | undefined;
  label: string;
  placeholder: string;
  onSearch: (key: string | undefined) => void;
}) {
  const [text, setText] = useState(props.value ?? "");
  useEffect(() => setText(props.value ?? ""), [props.value]);
  return (
    <form
      className="key-search"
      role="search"
      onSubmit={(e) => {
        e.preventDefault();
        props.onSearch(text.trim() || undefined);
      }}
    >
      <label>
        {props.label}
        <span className="search-box">
          <Icon name="search" />
          <input
            aria-label={props.label}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder={props.placeholder}
            maxLength={500}
          />
        </span>
      </label>
      <Button type="submit">Search</Button>
    </form>
  );
}

/** One page of stored differences: loads it, and keeps the last page on screen meanwhile. */
export function DifferencePages(props: {
  runId: string;
  differences: Differences;
  filter: DifferenceFilter;
  /** The header row and one row per difference. */
  children: (rows: DifferenceRow[]) => ReactNode;
}) {
  const { runId, differences: d, filter } = props;
  const [offset, setOffset] = useState(0);
  const frame = useRef<HTMLDivElement>(null);
  const [load, retry] = useLoad(
    () => api.differences(runId, filter, offset, PAGE),
    [runId, filter.type, filter.column, filter.key, offset],
  );
  const [shown, setShown] = useState<{ rows: DifferenceRow[]; total: number | null; offset: number } | null>(null);
  useEffect(() => {
    if (load.state !== "ready") return;
    setShown(load.data);
    frame.current?.querySelector(".table-frame")?.scrollTo(0, 0);
  }, [load]);

  if (load.state === "error") return <ErrorState message={load.message} status={load.status} retry={retry} />;
  if (!shown) return <Skeleton lines={6} />;
  const { rows, total, offset: from } = shown;
  if (!rows.length)
    return (
      <p className="sub" role="status">
        {filter.key
          ? `No stored difference has the key value “${filter.key}”. The search needs the exact value.`
          : "No stored differences match this filter."}
      </p>
    );
  const end = from + rows.length;
  const busy = load.state === "loading";
  const hidden = rows.some((r) => r.source_value === d.hidden_value || r.target_value === d.hidden_value);
  return (
    <div ref={frame} className={busy ? "is-loading" : undefined} aria-busy={busy}>
      {hidden && (
        <Notice title="Values are hidden.">
          Only members of <span className="mono">{d.investigators_group}</span> see stored values. Keys, columns
          and counts are visible to everyone with access to the results, and downloads show values the same way.
        </Notice>
      )}
      <Table className="compact rows">{props.children(rows)}</Table>
      <nav className="pager" aria-label="Pages of differences">
        <span className="hint" role="status">
          {num(from + 1)}–{num(end)}
          {total !== null ? ` of ${num(total)} stored` : ""}
        </span>
        <Button size="small" disabled={busy || from === 0} onClick={() => setOffset(Math.max(0, from - PAGE))}>
          Previous
        </Button>
        <Button
          size="small"
          disabled={busy || (total !== null ? end >= total : rows.length < PAGE)}
          onClick={() => setOffset(from + PAGE)}
        >
          Next
        </Button>
      </nav>
    </div>
  );
}

// ---------- row checks ----------

/** {"order_id":"7"} → order_id = 7 */
function keyText(keyJson: string | null) {
  const k = parseObject(keyJson);
  if (!k) return keyJson ?? "—";
  return Object.entries(k)
    .map(([n, v]) => `${n} = ${v === null ? "null" : String(v)}`)
    .join(", ");
}

function Value({ v, d }: { v: string | null; d: Differences }) {
  if (v === d.hidden_value) return <HiddenBadge d={d} />;
  if (v === null) return <span className="hint">null</span>;
  const row = parseObject(v);
  if (!row) return <span className="mono value">{v}</span>;
  // A missing row stores every column.
  return (
    <details className="whole-row">
      <summary>Whole row, {num(Object.keys(row).length)} columns</summary>
      <dl>
        {Object.entries(row).map(([name, x]) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd className="mono">{x === null ? "null" : String(x)}</dd>
          </div>
        ))}
      </dl>
    </details>
  );
}

function SideValue({ r, side, d }: { r: DifferenceRow; side: "source" | "target"; d: Differences }) {
  const v = side === "source" ? r.source_value : r.target_value;
  if (r.mismatch_type === `missing_in_${side}`) return <span className="hint">no row</span>;
  // For a duplicate key the value is how many rows have it, on the side that has them.
  if (r.mismatch_type.startsWith("duplicate_key_") && v !== d.hidden_value)
    return r.mismatch_type.endsWith(side) ? <>{v} rows with this key</> : <span className="hint">—</span>;
  return <Value v={v} d={d} />;
}

function StoredBadge({ g }: { g: DifferenceGroup }) {
  if (g.complete === null) return <span className="badge muted">Unknown</span>;
  return g.complete ? (
    <span className="badge muted">
      <Icon name="check" /> All {num(g.stored)}
    </span>
  ) : (
    <span className="badge limits">
      <Icon name="limits" /> Sample of {num(g.stored)}
    </span>
  );
}

/** The differences of a row check: counts by kind and column, then the rows. */
export function RowDifferences({ runId, differences, filter, setFilter }: DifferencesProps) {
  const { groups, masked_columns } = differences;
  const rowsRef = useRef<HTMLDivElement>(null);
  const most = Math.max(...groups.map((g) => g.total ?? g.stored));
  const types = [...new Set(groups.map((g) => g.mismatch_type))];
  const columnsOf = (type?: string) =>
    [
      ...new Set(
        groups.filter((g) => (!type || g.mismatch_type === type) && g.column_name).map((g) => g.column_name!),
      ),
    ].sort();
  const columns = columnsOf(filter.type);

  return (
    <Card title="Differences">
      <DetailNote d={differences} />
      <Table className="compact">
        <thead>
          <tr>
            <th>Kind</th>
            <th>Column</th>
            <th>Found</th>
            <th>Stored</th>
            <th>
              <span className="sr-only">Show</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {groups.map((g) => (
            <tr key={`${g.mismatch_type}:${g.column_name}`}>
              <td>{typeLabel(g.mismatch_type)}</td>
              <td>{g.column_name ? <span className="mono">{g.column_name}</span> : <span className="hint">{g.mismatch_type.startsWith("duplicate_key_") ? "key" : "whole row"}</span>}</td>
              <td>
                <span className="found">
                  <Bar part={g.total ?? g.stored} whole={most} />
                  <span>
                    {totalText(g)}
                    {g.pct !== null && <span className="hint"> ({num(g.pct)}%)</span>}
                  </span>
                </span>
              </td>
              <td>
                <StoredBadge g={g} />
              </td>
              <td className="row-action">
                <Button
                  size="small"
                  aria-label={`Show rows: ${typeLabel(g.mismatch_type)}${g.column_name ? `, ${g.column_name}` : ""}`}
                  onClick={() => {
                    setFilter({ type: g.mismatch_type, column: g.column_name ?? undefined });
                    setTimeout(() => rowsRef.current?.scrollIntoView(), 0);
                  }}
                >
                  Show rows
                </Button>
              </td>
            </tr>
          ))}
        </tbody>
      </Table>

      <div ref={rowsRef} className="diff-rows">
        <h3>Rows</h3>
        <div className="filters">
          <label>
            Kind
            <Select
              aria-label="Kind"
              value={filter.type ?? ""}
              onChange={(e) => {
                const type = e.target.value || undefined;
                const keep = filter.column && columnsOf(type).includes(filter.column);
                setFilter({ ...filter, type, column: keep ? filter.column : undefined });
              }}
            >
              <option value="">All kinds</option>
              {types.map((t) => (
                <option key={t} value={t}>
                  {typeLabel(t)}
                </option>
              ))}
            </Select>
          </label>
          <label>
            Column
            <Select
              aria-label="Column"
              value={filter.column ?? ""}
              disabled={!columns.length}
              onChange={(e) => setFilter({ ...filter, column: e.target.value || undefined })}
            >
              <option value="">All columns</option>
              {columns.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </Select>
          </label>
          <KeySearch
            label="Key"
            placeholder="Exact value, e.g. 10042"
            value={filter.key}
            onSearch={(key) => setFilter({ ...filter, key })}
          />
          {isFiltered(filter) && (
            <Button variant="quiet" onClick={() => setFilter({})}>
              Clear filters
            </Button>
          )}
        </div>
        {masked_columns.length > 0 && (
          <p className="hint">
            Masked columns are stored as one-way hashes: <span className="mono">{masked_columns.join(", ")}</span>.
            Equal hashes mean equal values.
          </p>
        )}
        <DifferencePages key={JSON.stringify(filter)} runId={runId} differences={differences} filter={filter}>
          {(rows) => (
            <>
              <thead>
                <tr>
                  <th>Key</th>
                  <th>Kind</th>
                  <th>Column</th>
                  <th>Source value</th>
                  <th>Target value</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r, i) => (
                  <tr key={i}>
                    <td className="mono">{keyText(r.key_json)}</td>
                    <td>{typeLabel(r.mismatch_type)}</td>
                    <td className="mono">{r.column_name ?? "—"}</td>
                    <td>
                      <SideValue r={r} side="source" d={differences} />
                    </td>
                    <td>
                      <SideValue r={r} side="target" d={differences} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </>
          )}
        </DifferencePages>
      </div>
    </Card>
  );
}
