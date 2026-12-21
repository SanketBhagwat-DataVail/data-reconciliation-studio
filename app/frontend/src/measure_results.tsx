import {
  api,
  type DifferenceFilter,
  type DifferenceRow,
  type Differences,
  type MeasureInfo,
  type SideEvidence,
} from "./api";
import {
  Bar,
  DetailNote,
  DifferencePages,
  HiddenBadge,
  KeySearch,
  isFiltered,
  parseObject,
  totalText,
  type DifferencesProps,
} from "./investigate";
import { Button, Card, ErrorState, Notice, Skeleton, Tabs, num, useLoad } from "./ui";

// Results of a measure check (PB5): the consumption layer, kept apart from row checks.

/** Check names of a measure run, in its own words. */
export function measureCheckLabel(name: string, m: MeasureInfo): string | null {
  if (name === "missing_in_target") return "Grid rows only in the source";
  if (name === "missing_in_source") return "Grid rows only in the target";
  if (name === "rows_mismatched") return "Grid rows where a measure differs";
  if (name === "unmatched_in_model") return "(Blank) member rows only in the model";
  if (name.startsWith("measure:")) {
    const alias = name.slice(8);
    const pair = m.measures.find((x) => x.alias === alias);
    return pair ? `Measure ${alias}: ${pair.source} vs ${pair.target}` : `Measure ${alias}`;
  }
  return null;
}

/** What a measure's cells may differ by and still count as equal. */
export function toleranceNote(name: string, m: MeasureInfo): string {
  const x = m.measures.find((y) => name === `measure:${y.alias}`);
  if (!x) return "";
  const parts = [x.abs_tol > 0 && num(x.abs_tol), x.rel_tol > 0 && `${Number((x.rel_tol * 100).toPrecision(6))}%`];
  const text = parts.filter(Boolean).join(" + ");
  return text && `a difference up to ${text} counts as equal`;
}

export function ConsumptionNotice({ m }: { m: MeasureInfo }) {
  return (
    <Notice title="This checks the consumption layer.">
      It compares what the reports show: {m.measures.map((x) => x.alias).join(", ")} at{" "}
      {m.dimensions.length ? m.dimensions.join(" × ") : "the grand total"}. Matching measures don't prove that
      every row is correct; row checks do that.
    </Notice>
  );
}

const KINDS: Record<string, string> = {
  measure_mismatch: "Measure differs",
  missing_in_target: "Only in the source",
  missing_in_source: "Only in the target",
  unmatched_in_model: "(Blank) member, model only",
};
const kindLabel = (type: string) => KINDS[type] ?? type.replace(/_/g, " ");

/** A stored value as a number a reader can scan; the text itself if it isn't one. */
function shownNumber(v: unknown): string {
  if (v === null || v === undefined) return "blank";
  const n = Number(v);
  return String(v).trim() === "" || !isFinite(n) ? String(v) : n.toLocaleString(undefined, { maximumFractionDigits: 6 });
}

function signed(n: number | null | undefined, digits: number) {
  if (n === null || n === undefined) return "—";
  const s = n.toLocaleString(undefined, { maximumFractionDigits: digits });
  return n > 0 ? `+${s}` : s;
}

/** One view per measure, plus one per kind of missing grid row. */
const viewKey = (type?: string, column?: string | null) => (type ? `${type}:${column ?? ""}` : "");

/** The differences of a measure check: the grid by measure, and where the differences are. */
export function MeasureDifferences(props: DifferencesProps & { m: MeasureInfo }) {
  const { runId, differences, filter, setFilter, m } = props;
  const { groups } = differences;
  const all = groups.reduce((n, g) => n + (g.total ?? g.stored), 0);
  const atLeast = groups.some((g) => g.total_is_lower_bound) ? "≥ " : "";
  const views: { key: string; label: string; filter: DifferenceFilter }[] = [
    { key: "", label: `All (${atLeast}${num(all)})`, filter: {} },
    ...groups.map((g) => ({
      key: viewKey(g.mismatch_type, g.column_name),
      label: `${g.mismatch_type === "measure_mismatch" ? g.column_name : kindLabel(g.mismatch_type)} (${totalText(g)})`,
      filter: { type: g.mismatch_type, column: g.column_name ?? undefined },
    })),
  ];
  const oneMeasure = filter.type === "measure_mismatch" && Boolean(filter.column);

  return (
    <Card title="Differences">
      <DetailNote d={differences} />
      <Tabs
        label="Differences by measure"
        tabs={views}
        value={viewKey(filter.type, filter.column)}
        onChange={(key) => setFilter({ ...views.find((v) => v.key === key)!.filter, key: filter.key })}
      />
      <Hotspots runId={runId} filter={filter} m={m} sums={oneMeasure} onPick={(key) => setFilter({ ...filter, key })} />

      <h3>Grid rows</h3>
      {m.dimensions.length > 0 && (
        <div className="filters">
          <KeySearch
            label={m.dimensions.join(" or ")}
            placeholder="Exact value"
            value={filter.key}
            onSearch={(key) => setFilter({ ...filter, key })}
          />
          {isFiltered(filter) && (
            <Button variant="quiet" onClick={() => setFilter({})}>
              Clear filters
            </Button>
          )}
        </div>
      )}
      <DifferencePages key={JSON.stringify(filter)} runId={runId} differences={differences} filter={filter}>
        {(rows) => (
          <>
            <thead>
              <tr>
                {m.dimensions.map((d) => (
                  <th key={d}>{d}</th>
                ))}
                <th>Measure</th>
                <th className="num">Source</th>
                <th className="num">Target</th>
                <th className="num">Difference</th>
                <th className="num">%</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => (
                <GridRow key={i} r={r} m={m} differences={differences} />
              ))}
            </tbody>
          </>
        )}
      </DifferencePages>
      <p className="hint">
        Difference = target − source ({m.target} − {m.source}). The percentage is of the source value.
      </p>
    </Card>
  );
}

function GridRow({ r, m, differences: d }: { r: DifferenceRow; m: MeasureInfo; differences: Differences }) {
  const key = parseObject(r.key_json) ?? {};
  const cell = r.mismatch_type === "measure_mismatch";
  /** One value; for a grid row missing on the other side, all its measures. */
  const value = (v: string | null) => {
    if (v === d.hidden_value) return <HiddenBadge d={d} />;
    const row = cell ? null : parseObject(v);
    if (row)
      return m.measures
        .filter((x) => x.alias in row)
        .map((x) => (
          <div key={x.alias}>
            <span className="hint">{x.alias}</span> {shownNumber(row[x.alias])}
          </div>
        ));
    if (v === null && !cell) return <span className="hint">no row</span>;
    return shownNumber(v);
  };
  return (
    <tr>
      {m.dimensions.map((x) => (
        <td key={x}>
          {key[x] === null || key[x] === undefined ? <span className="hint">(blank)</span> : String(key[x])}
        </td>
      ))}
      <td>{cell ? r.column_name : kindLabel(r.mismatch_type)}</td>
      <td className="num">{value(r.source_value)}</td>
      <td className="num">{value(r.target_value)}</td>
      <td className="num strong">{cell ? signed(r.difference, 2) : ""}</td>
      <td className="num">{cell && r.difference_pct != null ? `${signed(r.difference_pct, 3)}%` : ""}</td>
    </tr>
  );
}

function Hotspots(props: {
  runId: string;
  filter: DifferenceFilter;
  m: MeasureInfo;
  /** Adding up differences only makes sense within one measure. */
  sums: boolean;
  onPick: (value: string | undefined) => void;
}) {
  const { runId, filter, m } = props;
  const [load, retry] = useLoad(
    () =>
      m.dimensions.length
        ? api.hotspots(runId, { ...filter, key: undefined })
        : Promise.resolve({ dimensions: [] }),
    [runId, filter.type, filter.column, m.dimensions.length],
  );
  if (load.state === "error") return <ErrorState message={load.message} status={load.status} retry={retry} />;
  if (!m.dimensions.length || (load.state === "ready" && !load.data.dimensions.length)) return null;
  return (
    <section>
      <h3>Where the differences are</h3>
      <p className="hint">The values with the most differing cells. Pick one to see only its grid rows.</p>
      {load.state === "loading" ? (
        <Skeleton lines={3} />
      ) : (
        <div className="two">
          {load.data.dimensions.map((d) => (
            <div key={d.dimension}>
              <h4>{d.dimension}</h4>
              <ol className="hotspots">
                {d.values.map((v) => {
                  const on = v.value !== null && v.value === filter.key;
                  return (
                    <li key={String(v.value)}>
                      <button
                        type="button"
                        className={`linkish hot-row${on ? " on" : ""}`}
                        disabled={v.value === null}
                        aria-pressed={on}
                        onClick={() => props.onPick(on ? undefined : v.value!)}
                      >
                        <span className="hot-name">{v.value ?? "(blank)"}</span>
                        <Bar part={v.cells} whole={d.values[0].cells} />
                        <span className="hot-n">
                          {num(v.cells)} {v.cells === 1 ? "cell" : "cells"}
                          {props.sums && v.abs_difference !== null && (
                            <span className="hint block">
                              {v.abs_difference.toLocaleString(undefined, { maximumFractionDigits: 2 })} in total
                            </span>
                          )}
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ol>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

// ---------- evidence ----------

function utc(s?: string | null) {
  return s ? `${s.replace("T", " ").replace(/(\.\d+)?(Z|\+00:00)$/, "")} UTC` : "—";
}

export function SideFacts({ title, e }: { title: string; e: SideEvidence }) {
  const powerbi = e.connector === "powerbi";
  const queries = e.queries ?? (e.query ? [e.query] : []);
  return (
    <div className="evidence-side">
      <h3>{title}</h3>
      <dl className="facts compact">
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
