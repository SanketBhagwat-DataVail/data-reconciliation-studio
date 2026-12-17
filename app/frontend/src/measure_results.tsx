import { useEffect, useRef, useState } from "react";
import {
  api,
  evidenceUrl,
  exportUrl,
  type DifferenceFilter,
  type DifferenceRow,
  type Differences,
  type Evidence,
  type MeasureInfo,
  type SideEvidence,
} from "./api";
import { ErrorState, Loading, num, useLoad } from "./ui";

// Results of a measure check (PB5): the consumption layer, kept apart from row checks.

const PAGE = 50;

/** Check names of a measure run, in its own words. */
export function measureCheckLabel(name: string, m: MeasureInfo): string | null {
  if (name === "missing_in_target") return "Grid rows only in the source";
  if (name === "missing_in_source") return "Grid rows only in the target";
  if (name === "rows_mismatched") return "Grid rows where a measure differs";
  if (name === "unmatched_in_model") return "(Blank) member rows only in the model";
  if (name.startsWith("measure:")) {
    const alias = name.slice(8);
    const pair = m.measures.find((x) => x.alias === alias);
    return pair ? `${alias}: ${pair.source} vs ${pair.target}` : `Measure ${alias}`;
  }
  return null;
}

export function ConsumptionBanner({ m }: { m: MeasureInfo }) {
  return (
    <div className="notice layer">
      <strong>Measure check (consumption layer).</strong> It compares what the reports show:{" "}
      {m.measures.map((x) => x.alias).join(", ")} at{" "}
      {m.dimensions.length ? m.dimensions.join(" × ") : "the grand total"}, {m.source} against{" "}
      {m.target}. Matching measures don't prove that every row is correct; row checks do that.
    </div>
  );
}

function kindLabel(type: string, m: MeasureInfo) {
  if (type === "measure_mismatch") return "Measure differs";
  if (type === "missing_in_target") return `Only in ${m.source}`;
  if (type === "missing_in_source") return `Only in ${m.target}`;
  if (type === "unmatched_in_model") return "(Blank) member, model only";
  return type.replace(/_/g, " ");
}

function keyOf(r: DifferenceRow): Record<string, unknown> {
  try {
    return r.key_json ? (JSON.parse(r.key_json) as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

/** A missing grid row stores the whole row as JSON: show its measures. */
function rowMeasures(v: string | null, m: MeasureInfo): string | null {
  if (!v || !v.startsWith("{")) return v;
  try {
    const o = JSON.parse(v) as Record<string, unknown>;
    return m.measures
      .filter((x) => x.alias in o)
      .map((x) => `${x.alias} = ${o[x.alias] ?? "blank"}`)
      .join(", ");
  } catch {
    return v;
  }
}

function signed(n: number | null | undefined, digits = 2) {
  if (n === null || n === undefined) return "—";
  const s = n.toLocaleString(undefined, { maximumFractionDigits: digits });
  return n > 0 ? `+${s}` : s;
}

export function MeasureInvestigation(props: {
  runId: string;
  differences: Differences;
  m: MeasureInfo;
}) {
  const { runId, differences, m } = props;
  const { groups, note, complete } = differences;
  const [filter, setFilter] = useState<DifferenceFilter>({});
  const [offset, setOffset] = useState(0);
  const rowsRef = useRef<HTMLDivElement>(null);
  const apply = (f: DifferenceFilter, scroll = false) => {
    setFilter(f);
    setOffset(0);
    if (scroll) setTimeout(() => rowsRef.current?.scrollIntoView({ behavior: "smooth" }), 0);
  };
  const measureFilter = filter.type === "measure_mismatch" ? (filter.column ?? "") : "";

  if (groups.length === 0)
    return (
      <>
        <h2>Differences</h2>
        <p className="sub">Every cell of the grid matched: no differences were stored.</p>
      </>
    );

  return (
    <>
      <h2>Differences</h2>
      <p className={`notice ${complete === false ? "warn-notice" : ""}`}>{note}</p>

      <div className="filters">
        <label>
          Measure
          <select
            value={measureFilter}
            onChange={(e) =>
              apply(e.target.value ? { type: "measure_mismatch", column: e.target.value } : {})
            }
          >
            <option value="">All differences</option>
            {m.measures.map((x) => (
              <option key={x.alias} value={x.alias}>
                {x.alias}
              </option>
            ))}
          </select>
        </label>
        {filter.key && (
          <span className="chip">
            {filter.key}{" "}
            <button className="linkish" onClick={() => apply({ ...filter, key: undefined })} aria-label="Clear">
              ×
            </button>
          </span>
        )}
      </div>

      <table className="grid">
        <thead>
          <tr>
            <th>Kind</th>
            <th>Measure</th>
            <th className="num">Found</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {groups.map((g) => (
            <tr key={`${g.mismatch_type}:${g.column_name}`}>
              <td>{kindLabel(g.mismatch_type, m)}</td>
              <td className="mono">{g.column_name ?? "—"}</td>
              <td className="num">
                {num(g.total ?? g.stored)}
                {g.pct !== null && <span className="hint"> ({num(g.pct)}% of cells)</span>}
              </td>
              <td>
                <button
                  className="btn small"
                  onClick={() => apply({ type: g.mismatch_type, column: g.column_name ?? undefined }, true)}
                >
                  Show
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <DimensionHotspots
        runId={runId}
        filter={filter}
        dims={m.dimensions}
        onPick={(value) => apply({ ...filter, key: value }, true)}
      />

      <div ref={rowsRef}>
        <h3>Cells</h3>
        <p className="hint">
          Difference = target − source ({m.target} − {m.source}); the percentage is of the source
          value. A cell passes when the difference is within its tolerance.
        </p>
        <MeasureRows runId={runId} differences={differences} m={m} filter={filter} offset={offset} setOffset={setOffset} />
        <div className="actions">
          <a className="btn" href={exportUrl(runId, filter)} download>
            Download these differences (CSV)
          </a>
          <a className="btn" href={evidenceUrl(runId)} download>
            Download the evidence (CSV)
          </a>
        </div>
      </div>
    </>
  );
}

function DimensionHotspots(props: {
  runId: string;
  filter: DifferenceFilter;
  dims: string[];
  onPick: (value: string) => void;
}) {
  const { runId, filter } = props;
  const [load] = useLoad(
    () => (props.dims.length ? api.hotspots(runId, { ...filter, key: undefined }) : Promise.resolve({ dimensions: [] })),
    [runId, filter.type, filter.column, props.dims.length],
  );
  if (!props.dims.length) return null;
  if (load.state === "loading") return <Loading label="Finding hotspots" />;
  if (load.state === "error") return <ErrorState message={load.message} />;
  const dims = load.data.dimensions;
  if (!dims.length) return null;
  return (
    <>
      <h3>Where the differences are</h3>
      <p className="hint">The dimension values with the most differing cells. Pick one to see its cells.</p>
      <div className="two">
        {dims.map((d) => {
          const top = d.values[0]?.cells ?? 0;
          return (
            <div key={d.dimension}>
              <h4 className="mono">{d.dimension}</h4>
              <ol className="hotspots">
                {d.values.map((v) => (
                  <li key={String(v.value)}>
                    <button
                      className="linkish hot-row"
                      disabled={v.value === null}
                      onClick={() => v.value !== null && props.onPick(v.value)}
                      title={v.value === null ? "Blank" : "Show these cells"}
                    >
                      <span className="mono hot-name">{v.value ?? "(blank)"}</span>
                      <span className="hot-bar" aria-hidden>
                        <span style={{ width: `${top ? Math.max(2, (100 * v.cells) / top) : 0}%` }} />
                      </span>
                      <span className="num hot-n">
                        {num(v.cells)}
                        {v.abs_difference !== null && (
                          <span className="hint"> · Σ|Δ| {v.abs_difference.toLocaleString(undefined, { maximumFractionDigits: 2 })}</span>
                        )}
                      </span>
                    </button>
                  </li>
                ))}
              </ol>
            </div>
          );
        })}
      </div>
    </>
  );
}

function MeasureRows(props: {
  runId: string;
  differences: Differences;
  m: MeasureInfo;
  filter: DifferenceFilter;
  offset: number;
  setOffset: (n: number) => void;
}) {
  const { runId, differences, m, filter, offset, setOffset } = props;
  const [load, retry] = useLoad(
    () => api.differences(runId, filter, offset, PAGE),
    [runId, filter.type, filter.column, filter.key, offset],
  );
  const [shown, setShown] = useState<{ rows: DifferenceRow[]; total: number | null } | null>(null);
  useEffect(() => {
    if (load.state === "ready") setShown(load.data);
  }, [load]);
  if (load.state === "error") return <ErrorState message={load.message} status={load.status} retry={retry} />;
  if (!shown) return <Loading label="Loading cells" />;
  const { rows, total } = shown;
  if (!rows.length) return <p className="sub">No stored differences match.</p>;
  const hidden = (v: string | null) => v === differences.hidden_value;
  const anyHidden = rows.some((r) => hidden(r.source_value) || hidden(r.target_value));
  const end = offset + rows.length;
  return (
    <div className={load.state === "loading" ? "is-loading" : undefined}>
      {anyHidden && (
        <p className="notice">
          Values are hidden: only members of <span className="mono">{differences.investigators_group}</span> see
          stored values. Dimension values and counts are visible to everyone with access to results.
        </p>
      )}
      <table className="grid rows">
        <thead>
          <tr>
            {m.dimensions.map((d) => (
              <th key={d}>{d}</th>
            ))}
            <th>Kind</th>
            <th>Measure</th>
            <th className="num" title={m.source}>
              Source
            </th>
            <th className="num" title={m.target}>
              Target
            </th>
            <th className="num">Difference</th>
            <th className="num">%</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => {
            const k = keyOf(r);
            const cell = r.mismatch_type === "measure_mismatch";
            return (
              <tr key={offset + i}>
                {m.dimensions.map((d) => (
                  <td key={d} className="mono small">
                    {k[d] === null || k[d] === undefined ? <span className="hint">(blank)</span> : String(k[d])}
                  </td>
                ))}
                <td className="small">{kindLabel(r.mismatch_type, m)}</td>
                <td className="mono">{r.column_name ?? "—"}</td>
                <td className="num mono small">{hidden(r.source_value) ? "hidden" : cell ? r.source_value : rowMeasures(r.source_value, m) ?? "—"}</td>
                <td className="num mono small">{hidden(r.target_value) ? "hidden" : cell ? r.target_value : rowMeasures(r.target_value, m) ?? "—"}</td>
                <td className="num">{cell ? signed(r.difference) : ""}</td>
                <td className="num">{cell && r.difference_pct != null ? `${signed(r.difference_pct, 3)}%` : ""}</td>
              </tr>
            );
          })}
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

// ---------- evidence ----------

function utc(s?: string | null) {
  return s ? `${s.replace("T", " ").replace(/(\.\d+)?(Z|\+00:00)$/, "")} UTC` : "—";
}

function SideFacts({ title, e }: { title: string; e: SideEvidence }) {
  const powerbi = e.connector === "powerbi";
  const queries = e.queries ?? (e.query ? [e.query] : []);
  return (
    <div className="evidence-side">
      <h3>{title}</h3>
      <dl className="facts">
        {powerbi ? (
          <>
            <div>
              <dt>Read through</dt>
              <dd className="mono">connection {e.connection}</dd>
            </div>
            <div>
              <dt>Identity</dt>
              <dd className="mono">service principal {e.service_principal ?? "—"}</dd>
            </div>
            <div>
              <dt>Model's last refresh</dt>
              <dd>
                {e.model_refresh?.end_time ? utc(e.model_refresh.end_time) : "none completed (DirectQuery or never refreshed)"}
                {e.model_refresh?.later_refresh_failed && <span className="badge warn"> a later refresh failed</span>}
              </dd>
            </div>
            <div>
              <dt>Requests</dt>
              <dd>
                {num(e.requests)} ({num(e.pages)} page{e.pages === 1 ? "" : "s"})
              </dd>
            </div>
          </>
        ) : (
          <>
            <div>
              <dt>Table</dt>
              <dd className="mono">{e.table}</dd>
            </div>
            <div>
              <dt>Delta version read</dt>
              <dd>
                {e.delta_version ?? "—"}
                {e.version_at_refresh != null && e.version_at_refresh !== e.delta_version && (
                  <span className="hint">
                    {" "}
                    — same rows as version {e.version_at_refresh}, current at the model refresh (later
                    commits only {(e.same_data_as_refresh_via ?? []).join(", ") || "tidied files"})
                  </span>
                )}
                {e.version_at_refresh != null && e.version_at_refresh === e.delta_version && (
                  <span className="hint"> — current at the model refresh</span>
                )}
              </dd>
            </div>
          </>
        )}
        <div>
          <dt>Rows read</dt>
          <dd>{num(e.rows)}</dd>
        </div>
        <div>
          <dt>Read</dt>
          <dd>
            {utc(e.started_at)} → {utc(e.finished_at)}
          </dd>
        </div>
      </dl>
      {queries.map((q, i) => (
        <details key={i} className="query">
          <summary>{powerbi ? `DAX query ${queries.length > 1 ? i + 1 : ""}` : "SQL query"}</summary>
          <pre>{q}</pre>
        </details>
      ))}
    </div>
  );
}

export function EvidencePanel(props: { runId: string; evidence: Evidence | string | null; m: MeasureInfo }) {
  const ev = props.evidence && typeof props.evidence === "object" ? props.evidence : null;
  if (!ev) return null;
  return (
    <section className="panel evidence">
      <h2>Evidence: how each side was read</h2>
      <p className="hint">
        The job ran as <span className="mono">{ev.run_as ?? "—"}</span>. Both sides were read in place;
        nothing was copied.{" "}
        <a href={evidenceUrl(props.runId)} download>
          Download as CSV
        </a>
      </p>
      <div className="two">
        {ev.source && <SideFacts title={`Source: ${props.m.source}`} e={ev.source} />}
        {ev.target && <SideFacts title={`Target: ${props.m.target}`} e={ev.target} />}
      </div>
    </section>
  );
}
