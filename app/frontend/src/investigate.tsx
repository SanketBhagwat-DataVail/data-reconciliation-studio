import { useEffect, useRef, useState } from "react";
import {
  api,
  exportUrl,
  type DifferenceFilter,
  type DifferenceGroup,
  type DifferenceRow,
  type Differences,
} from "./api";
import { ErrorState, Loading, num, useLoad } from "./ui";

const PAGE = 50;
const EXPORT_MAX = 100_000;

const TYPE_LABELS: Record<string, string> = {
  value_mismatch: "Value differs",
  missing_in_target: "Missing in target",
  missing_in_source: "Missing in source",
  duplicate_key_source: "Duplicate key (source)",
  duplicate_key_target: "Duplicate key (target)",
};

export const typeLabel = (t: string) => TYPE_LABELS[t] ?? t.replace(/_/g, " ");

function totalText(g: DifferenceGroup) {
  if (g.total === null) return "—";
  return `${g.total_is_lower_bound ? "≥ " : ""}${num(g.total)}`;
}

function StoredBadge({ g }: { g: DifferenceGroup }) {
  if (g.complete === null) return <span className="badge muted">Unknown</span>;
  return g.complete ? (
    <span className="badge ok">All stored</span>
  ) : (
    <span className="badge warn" title="Only part of this group's rows are stored">
      Sample
    </span>
  );
}

/** {"order_id":"7"} → order_id = 7 */
function keyText(keyJson: string | null) {
  if (!keyJson) return "—";
  try {
    const k = JSON.parse(keyJson) as Record<string, unknown>;
    return Object.entries(k)
      .map(([n, v]) => `${n} = ${v === null ? "null" : String(v)}`)
      .join(", ");
  } catch {
    return keyJson;
  }
}

function Value({ v, hidden }: { v: string | null; hidden: Differences }) {
  if (v === null) return <span className="hint">null</span>;
  if (v === hidden.hidden_value)
    return (
      <span className="badge muted" title={`Only members of ${hidden.investigators_group} see values`}>
        hidden
      </span>
    );
  return (
    <span className="mono value" title={v}>
      {v}
    </span>
  );
}

/** Drill-down into a run's stored differences: hotspots, filters, rows, CSV export. */
export function Investigation({ runId, differences }: { runId: string; differences: Differences }) {
  const { groups, note, complete, masked_columns } = differences;
  const [filter, setFilter] = useState<DifferenceFilter>({});
  const [keyInput, setKeyInput] = useState("");
  const [offset, setOffset] = useState(0);
  const rowsRef = useRef<HTMLDivElement>(null);

  const apply = (f: DifferenceFilter, scroll = false) => {
    setFilter(f);
    setKeyInput(f.key ?? "");
    setOffset(0);
    if (scroll) setTimeout(() => rowsRef.current?.scrollIntoView({ behavior: "smooth" }), 0);
  };

  const hot = groups
    .filter((g) => g.mismatch_type === "value_mismatch" && g.column_name)
    .slice(0, 8);
  const top = hot.length ? (hot[0].total ?? hot[0].stored) : 0;
  const types = [...new Set(groups.map((g) => g.mismatch_type))];
  const columns = [
    ...new Set(
      groups
        .filter((g) => (!filter.type || g.mismatch_type === filter.type) && g.column_name)
        .map((g) => g.column_name as string),
    ),
  ].sort();

  if (groups.length === 0)
    return (
      <>
        <h2>Differences</h2>
        <p className="sub">No row-level differences were stored for this run.</p>
      </>
    );

  return (
    <>
      <h2>Differences</h2>
      <p className={`notice ${complete === false ? "warn-notice" : ""}`}>{note}</p>
      {masked_columns.length > 0 && (
        <p className="hint">
          Masked columns are stored and exported as SHA-256 hashes:{" "}
          <span className="mono">{masked_columns.join(", ")}</span>. Equal hashes mean equal
          values.
        </p>
      )}

      {hot.length > 0 && (
        <>
          <h3>Columns with the most differences</h3>
          <ol className="hotspots">
            {hot.map((g) => {
              const n = g.total ?? g.stored;
              return (
                <li key={g.column_name}>
                  <button
                    className="linkish hot-row"
                    onClick={() => apply({ type: "value_mismatch", column: g.column_name! }, true)}
                    title="Show these rows"
                  >
                    <span className="mono hot-name">{g.column_name}</span>
                    <span className="hot-bar" aria-hidden>
                      <span style={{ width: `${top ? Math.max(2, (100 * n) / top) : 0}%` }} />
                    </span>
                    <span className="num hot-n">
                      {totalText(g)}
                      {g.pct !== null && <span className="hint"> ({num(g.pct)}%)</span>}
                    </span>
                  </button>
                </li>
              );
            })}
          </ol>
        </>
      )}

      <h3>By kind</h3>
      <table className="grid">
        <thead>
          <tr>
            <th>Kind</th>
            <th>Column</th>
            <th className="num">Found</th>
            <th className="num">Rows stored</th>
            <th>Stored rows</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {groups.map((g) => (
            <tr key={`${g.mismatch_type}:${g.column_name}`}>
              <td>{typeLabel(g.mismatch_type)}</td>
              <td className="mono">{g.column_name ?? "—"}</td>
              <td className="num">{totalText(g)}</td>
              <td className="num">{num(g.stored)}</td>
              <td>
                <StoredBadge g={g} />
              </td>
              <td>
                <button
                  className="btn small"
                  onClick={() =>
                    apply(
                      { type: g.mismatch_type, column: g.column_name ?? undefined },
                      true,
                    )
                  }
                >
                  Show rows
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <div ref={rowsRef}>
        <h3>Rows</h3>
        <form
          className="filters"
          onSubmit={(e) => {
            e.preventDefault();
            apply({ ...filter, key: keyInput });
          }}
        >
          <label>
            Kind
            <select
              value={filter.type ?? ""}
              onChange={(e) => apply({ ...filter, type: e.target.value || undefined, column: undefined })}
            >
              <option value="">All kinds</option>
              {types.map((t) => (
                <option key={t} value={t}>
                  {typeLabel(t)}
                </option>
              ))}
            </select>
          </label>
          <label>
            Column
            <select
              value={filter.column ?? ""}
              disabled={columns.length === 0}
              onChange={(e) => apply({ ...filter, column: e.target.value || undefined })}
            >
              <option value="">All columns</option>
              {columns.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </label>
          <label>
            Key value
            <input
              value={keyInput}
              onChange={(e) => setKeyInput(e.target.value)}
              placeholder="e.g. 10042"
              maxLength={500}
            />
          </label>
          <button className="btn" type="submit">
            Search
          </button>
          {(filter.type || filter.column || filter.key) && (
            <button className="btn" type="button" onClick={() => apply({})}>
              Clear
            </button>
          )}
          <a className="btn primary export" href={exportUrl(runId, filter)} download>
            Download CSV
          </a>
        </form>
        <p className="hint">
          Key search matches one key column's exact value. The download has the rows matching
          these filters (at most {num(EXPORT_MAX)}), with the values as stored.
        </p>
        <DifferenceRows
          runId={runId}
          differences={differences}
          filter={filter}
          offset={offset}
          setOffset={setOffset}
        />
      </div>
    </>
  );
}

function DifferenceRows(props: {
  runId: string;
  differences: Differences;
  filter: DifferenceFilter;
  offset: number;
  setOffset: (n: number) => void;
}) {
  const { runId, differences, filter, offset, setOffset } = props;
  const [load, retry] = useLoad(
    () => api.differences(runId, filter, offset, PAGE),
    [runId, filter.type, filter.column, filter.key, offset],
  );
  // Keep the last page on screen while the next one loads.
  const [shown, setShown] = useState<{ rows: DifferenceRow[]; total: number | null } | null>(null);
  useEffect(() => {
    if (load.state === "ready") setShown(load.data);
  }, [load]);

  if (load.state === "error") return <ErrorState message={load.message} status={load.status} retry={retry} />;
  if (!shown) return <Loading label="Loading rows" />;
  const { rows, total } = shown;
  if (rows.length === 0)
    return (
      <p className="sub">
        {filter.key
          ? `No stored difference has a key value of “${filter.key}”.`
          : "No stored differences match these filters."}
      </p>
    );
  const end = offset + rows.length;
  const anyHidden = rows.some(
    (r) => r.source_value === differences.hidden_value || r.target_value === differences.hidden_value,
  );
  return (
    <div className={load.state === "loading" ? "is-loading" : undefined}>
      {anyHidden && (
        <p className="notice">
          Values are hidden: only members of <span className="mono">{differences.investigators_group}</span>{" "}
          see stored values. Keys, columns and counts are visible to everyone with access to results,
          and downloads show values the same way.
        </p>
      )}
      <table className="grid rows">
        <thead>
          <tr>
            <th>Kind</th>
            <th>Column</th>
            <th>Key</th>
            <th>Source value</th>
            <th>Target value</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={`${offset + i}`}>
              <td className="small">{typeLabel(r.mismatch_type)}</td>
              <td className="mono">{r.column_name ?? "—"}</td>
              <td className="mono small">{keyText(r.key_json)}</td>
              <td>
                <Value v={r.source_value} hidden={differences} />
              </td>
              <td>
                <Value v={r.target_value} hidden={differences} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="pager">
        <span className="hint">
          Rows {num(offset + 1)}–{num(end)}
          {total !== null ? ` of ${num(total)} stored` : ""}
        </span>
        <button className="btn small" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>
          Previous
        </button>
        <button
          className="btn small"
          disabled={total !== null ? end >= total : rows.length < PAGE}
          onClick={() => setOffset(offset + PAGE)}
        >
          Next
        </button>
      </div>
    </div>
  );
}
