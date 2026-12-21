import { useEffect, useMemo, useState } from "react";
import { ApiError, api, type ModelMeta, type ValidationReport } from "./api";
import { emptyTable, fullName, tableChosen, type TableSel } from "./form";
import { ErrorState, Loading, PageHeader, useLoad, type Load } from "./ui";
import { IssueList, Select, TablePicker } from "./wizard";

// Measure check (consumption layer, PB4): Power BI model ↔ Databricks table, or model ↔ model.
// No DAX or SQL is typed: dimensions are picked columns (with a date grain on the table
// side), measures are model measures or a picked aggregate of a table column.

export interface ModelSel {
  connection: string;
  workspace_id: string;
  workspace_name: string;
  dataset_id: string;
  dataset_name: string;
}

type Grain = "" | "day" | "month" | "quarter" | "year";
type Fn = "sum" | "count_rows" | "count" | "avg" | "min" | "max";

interface DimRow {
  alias: string;
  tTable: string;
  tColumn: string;
  // Source: a table column with an optional date grain, or a model column.
  sTable: string;
  sColumn: string;
  sGrain: Grain;
  /** An expression the wizard can't show as picks (kept as it was saved). */
  sRaw: string | null;
}

interface MeasRow {
  alias: string;
  target: string;
  sMeasure: string; // source model measure
  sFn: Fn;
  sColumn: string;
  sRaw: string | null;
  absTol: string;
  relTolPct: string;
}

interface MForm {
  name: string;
  description: string;
  sourceKind: "table" | "model";
  sourceTable: TableSel;
  sourceModel: ModelSel;
  target: ModelSel;
  sourceFilter: string | null; // kept from a saved config; not edited here
  dims: DimRow[];
  measures: MeasRow[];
  blankEqualsZero: boolean;
}

const emptyModel: ModelSel = {
  connection: "",
  workspace_id: "",
  workspace_name: "",
  dataset_id: "",
  dataset_name: "",
};
const modelChosen = (m: ModelSel) => Boolean(m.connection && m.workspace_id && m.dataset_id);

function emptyMForm(): MForm {
  return {
    name: "",
    description: "",
    sourceKind: "table",
    sourceTable: emptyTable,
    sourceModel: emptyModel,
    target: emptyModel,
    sourceFilter: null,
    dims: [],
    measures: [],
    blankEqualsZero: true,
  };
}

const STEPS = ["What to compare", "Grain", "Measures", "Review and save"];
const NUMERIC = /^(tinyint|smallint|int|integer|bigint|decimal|numeric|float|double|real)/i;
const DATEISH = /^(date|timestamp)/i;
const GRAINS: { value: Grain; label: string }[] = [
  { value: "", label: "As is" },
  { value: "day", label: "Day" },
  { value: "month", label: "Month" },
  { value: "quarter", label: "Quarter" },
  { value: "year", label: "Year" },
];
const FNS: { value: Fn; label: string }[] = [
  { value: "sum", label: "Sum of" },
  { value: "count_rows", label: "Count of rows" },
  { value: "count", label: "Count of values in" },
  { value: "avg", label: "Average of" },
  { value: "min", label: "Minimum of" },
  { value: "max", label: "Maximum of" },
];

// ---------- config ↔ form ----------

const IDENT = /^[A-Za-z_][A-Za-z0-9_]*$/;
const col = (c: string) => (IDENT.test(c) ? c : "`" + c.replace(/`/g, "``") + "`");
const unq = (c: string) =>
  c.startsWith("`") && c.endsWith("`") ? c.slice(1, -1).replace(/``/g, "`") : c;
const COL = "(`(?:[^`]|``)+`|[A-Za-z_][A-Za-z0-9_]*)";
const TRUNC: Record<string, Grain> = { MM: "month", Q: "quarter", YEAR: "year" };

function dimExpr(d: DimRow): string {
  if (d.sRaw !== null) return d.sRaw;
  const c = col(d.sColumn);
  if (d.sGrain === "day") return `cast(${c} AS DATE)`;
  if (d.sGrain === "month") return `trunc(${c}, 'MM')`;
  if (d.sGrain === "quarter") return `trunc(${c}, 'Q')`;
  if (d.sGrain === "year") return `trunc(${c}, 'YEAR')`;
  return c;
}

function parseDim(expr: string): Pick<DimRow, "sColumn" | "sGrain" | "sRaw"> {
  let m = expr.match(new RegExp(`^${COL}$`));
  if (m) return { sColumn: unq(m[1]), sGrain: "", sRaw: null };
  m = expr.match(new RegExp(`^trunc\\(${COL}, '(MM|Q|YEAR)'\\)$`, "i"));
  if (m) return { sColumn: unq(m[1]), sGrain: TRUNC[m[2].toUpperCase()], sRaw: null };
  m = expr.match(new RegExp(`^cast\\(${COL} AS DATE\\)$`, "i"));
  if (m) return { sColumn: unq(m[1]), sGrain: "day", sRaw: null };
  return { sColumn: "", sGrain: "", sRaw: expr };
}

function measExpr(r: MeasRow): string {
  if (r.sRaw !== null) return r.sRaw;
  return r.sFn === "count_rows" ? "count(*)" : `${r.sFn}(${col(r.sColumn)})`;
}

function parseMeas(expr: string): Pick<MeasRow, "sFn" | "sColumn" | "sRaw"> {
  if (/^count\(\s*\*\s*\)$/i.test(expr)) return { sFn: "count_rows", sColumn: "", sRaw: null };
  const m = expr.match(new RegExp(`^(sum|count|avg|min|max)\\(${COL}\\)$`, "i"));
  if (m) return { sFn: m[1].toLowerCase() as Fn, sColumn: unq(m[2]), sRaw: null };
  return { sFn: "sum", sColumn: "", sRaw: expr };
}

function modelSide(m: ModelSel) {
  return {
    kind: "powerbi_model",
    connection: m.connection,
    workspace_id: m.workspace_id,
    dataset_id: m.dataset_id,
    ...(m.workspace_name ? { workspace_name: m.workspace_name } : {}),
    ...(m.dataset_name ? { dataset_name: m.dataset_name } : {}),
  };
}

export function toMeasureConfig(f: MForm): Record<string, unknown> {
  const table = f.sourceKind === "table";
  const num = (s: string) => (s.trim() === "" ? 0 : Number(s));
  return {
    name: f.name,
    description: f.description,
    source: table
      ? { catalog: f.sourceTable.catalog, schema: f.sourceTable.schema, table: f.sourceTable.table }
      : modelSide(f.sourceModel),
    target: modelSide(f.target),
    ...(table && f.sourceFilter ? { source_filter: f.sourceFilter } : {}),
    measure_check: {
      dimensions: f.dims.map((d) => ({
        alias: d.alias,
        source: table ? { column: dimExpr(d) } : { table: d.sTable, column: d.sColumn },
        target: { table: d.tTable, column: d.tColumn },
      })),
      measures: f.measures.map((r) => ({
        alias: r.alias,
        source: table ? measExpr(r) : r.sMeasure,
        target: r.target,
        ...(num(r.absTol) ? { abs_tol: num(r.absTol) } : {}),
        ...(num(r.relTolPct) ? { rel_tol: num(r.relTolPct) / 100 } : {}),
      })),
      blank_equals_zero: f.blankEqualsZero,
    },
  };
}

/* eslint-disable @typescript-eslint/no-explicit-any */
function modelFrom(s: any): ModelSel {
  return {
    connection: s.connection,
    workspace_id: s.workspace_id,
    workspace_name: s.workspace_name ?? "",
    dataset_id: s.dataset_id,
    dataset_name: s.dataset_name ?? "",
  };
}

export function measureFormFrom(c: any): MForm {
  const table = c.source.kind !== "powerbi_model";
  const mc = c.measure_check;
  return {
    name: c.name,
    description: c.description ?? "",
    sourceKind: table ? "table" : "model",
    sourceTable: table
      ? { catalog: c.source.catalog, schema: c.source.schema, table: c.source.table }
      : emptyTable,
    sourceModel: table ? emptyModel : modelFrom(c.source),
    target: modelFrom(c.target),
    sourceFilter: c.source_filter ?? null,
    dims: mc.dimensions.map((d: any) => ({
      alias: d.alias,
      tTable: d.target.table,
      tColumn: d.target.column,
      sTable: table ? "" : d.source.table,
      ...(table
        ? parseDim(d.source.column)
        : { sColumn: d.source.column, sGrain: "" as Grain, sRaw: null }),
    })),
    measures: mc.measures.map((m: any) => ({
      alias: m.alias,
      target: m.target,
      sMeasure: table ? "" : m.source,
      ...(table ? parseMeas(m.source) : { sFn: "sum" as Fn, sColumn: "", sRaw: null }),
      absTol: m.abs_tol ? String(m.abs_tol) : "",
      relTolPct: m.rel_tol ? String(+(m.rel_tol * 100).toPrecision(12)) : "",
    })),
    blankEqualsZero: mc.blank_equals_zero ?? true,
  };
}
/* eslint-enable @typescript-eslint/no-explicit-any */

// ---------- name matching ----------

const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9]/g, "");
const words = (s: string) =>
  s
    .replace(/([a-z])([A-Z])/g, "$1 $2")
    .toLowerCase()
    .split(/[^a-z0-9]+/)
    .filter(Boolean);

function aliasFor(name: string, taken: string[]): string {
  let base = name.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "") || "x";
  if (/^[0-9]/.test(base)) base = "_" + base;
  let alias = base;
  for (let i = 2; taken.includes(alias); i++) alias = `${base}_${i}`;
  return alias;
}

type Cols = { name: string; type: string }[];

/** The table column for a model column: same name, or a date column at the grain its name says. */
export function matchDim(tColumn: string, tType: string | null, cols: Cols): Pick<DimRow, "sColumn" | "sGrain"> {
  const same = cols.find((c) => norm(c.name) === norm(tColumn));
  if (same) return { sColumn: same.name, sGrain: "" };
  const grain = (["day", "month", "quarter", "year"] as Grain[]).find((g) =>
    words(tColumn).includes(g),
  );
  // A fiscal period isn't the calendar one: leave it to the user.
  if (words(tColumn).includes("fiscal")) return { sColumn: "", sGrain: "" };
  if (grain || /date/i.test(tType ?? "")) {
    const d = cols.find((c) => DATEISH.test(c.type));
    if (d) return { sColumn: d.name, sGrain: grain ?? "day" };
  }
  return { sColumn: "", sGrain: "" };
}

/** A table aggregate for a model measure, from its name: "Order Count" → count of rows,
 * "Sales Amount" → sum of `amount`. */
export function matchMeasure(measure: string, cols: Cols): Pick<MeasRow, "sFn" | "sColumn"> {
  const w = words(measure);
  if (w.includes("count") || w.includes("number")) return { sFn: "count_rows", sColumn: "" };
  const numeric = cols.filter((c) => NUMERIC.test(c.type));
  const exact = numeric.find((c) => norm(c.name) === norm(measure));
  const overlap = numeric.find((c) => words(c.name).some((x) => w.includes(x)));
  const pick = exact ?? overlap;
  const fn: Fn = w.includes("average") || w.includes("avg") ? "avg" : w.includes("max") ? "max" : w.includes("min") ? "min" : "sum";
  return { sFn: fn, sColumn: pick?.name ?? "" };
}

// ---------- the page ----------

export function MeasureWizard({ definitionId, config }: { definitionId?: string; config?: unknown }) {
  const editing = Boolean(definitionId);
  const [form, setForm] = useState<MForm>(() => (config ? measureFormFrom(config) : emptyMForm()));
  const [step, setStep] = useState(editing ? 1 : 0);
  const update = (p: Partial<MForm>) => setForm((f) => ({ ...f, ...p }));
  const table = form.sourceKind === "table";
  const t = form.target;
  const s = form.sourceModel;

  const [targetMeta] = useLoad<ModelMeta | null>(
    () => (step > 0 && modelChosen(t) ? api.powerbiMeta(t.connection, t.workspace_id, t.dataset_id) : Promise.resolve(null)),
    [step > 0, t.connection, t.workspace_id, t.dataset_id],
  );
  const [sourceMeta] = useLoad<ModelMeta | null>(
    () => (step > 0 && !table && modelChosen(s) ? api.powerbiMeta(s.connection, s.workspace_id, s.dataset_id) : Promise.resolve(null)),
    [step > 0, table, s.connection, s.workspace_id, s.dataset_id],
  );
  const [sourceCols] = useLoad<Cols>(
    () =>
      step > 0 && table && tableChosen(form.sourceTable)
        ? api.columns(fullName(form.sourceTable)).then((r) => r.items)
        : Promise.resolve([]),
    [step > 0, table, fullName(form.sourceTable)],
  );

  // A config saved outside the wizard may lack the names: look them up once, so the
  // saved version (and its runs) show the model by name.
  useEffect(() => {
    if (!config) return;
    const fill = async (side: "target" | "sourceModel") => {
      const m = form[side];
      if (!modelChosen(m) || (m.workspace_name && m.dataset_name)) return;
      try {
        const [ws, ds] = await Promise.all([
          api.powerbiWorkspaces(m.connection),
          api.powerbiModels(m.connection, m.workspace_id),
        ]);
        const w = ws.items.find((x) => x.id === m.workspace_id);
        const d = ds.items.find((x) => x.id === m.dataset_id);
        setForm((f) => ({
          ...f,
          [side]: { ...f[side], workspace_name: w?.name ?? "", dataset_name: d?.name ?? "" },
        }));
      } catch {
        /* names are for display only */
      }
    };
    fill("target");
    if (form.sourceKind === "model") fill("sourceModel");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const sidesChosen = modelChosen(t) && (table ? tableChosen(form.sourceTable) : modelChosen(s));
  const sameModel = !table && modelChosen(s) && s.dataset_id === t.dataset_id;
  const dimsOk = form.dims.every((d) => d.tColumn && (d.sRaw !== null || d.sColumn));
  const measOk =
    form.measures.length > 0 &&
    form.measures.every(
      (m) => m.target && (table ? m.sRaw !== null || m.sFn === "count_rows" || m.sColumn : m.sMeasure),
    );
  const canNext = [sidesChosen && !sameModel, dimsOk, measOk, true][step];
  const loads = [targetMeta, table ? sourceCols : sourceMeta] as Load<unknown>[];
  const loadError = loads.find((l) => l.state === "error") as { message: string } | undefined;
  const loading = step > 0 && step < 3 && loads.some((l) => l.state === "loading");

  return (
    <>
      <PageHeader
        crumbs={
          editing
            ? [
                { label: "Reconciliations", to: "/" },
                { label: form.name || "…", to: `/definitions/${definitionId}` },
                { label: "Edit" },
              ]
            : [
                { label: "Reconciliations", to: "/" },
                { label: "New", to: "/new" },
                { label: "Measure check" },
              ]
        }
        title={editing ? `Edit ${form.name}` : "New measure check (consumption layer)"}
        description="Compare a Power BI semantic model's measures with Databricks at a grain such as month × region. Measure checks complement row checks: they catch differences in what the model reports, not in single rows."
      />

      <ol className="stepper">
        {STEPS.map((label, i) => (
          <li key={label} className={i === step ? "current" : i < step ? "done" : ""}>
            <button
              className="linkish"
              disabled={i > step || (editing && i === 0)}
              onClick={() => setStep(i)}
            >
              <span className="step-n">{i + 1}</span> {label}
            </button>
          </li>
        ))}
      </ol>

      {loadError && <ErrorState message={loadError.message} />}
      {loading && <Loading label="Reading the model and the table" />}

      {step === 0 && (
        <section className="panel">
          <div className="two">
            <fieldset className="picker">
              <legend>Compare with</legend>
              <label className="check">
                <input
                  type="radio"
                  checked={table}
                  onChange={() => update({ sourceKind: "table", dims: [], measures: [] })}
                />
                <span>
                  A Databricks table
                  <span className="hint"> — the gold table the model is built on, or its migrated copy.</span>
                </span>
              </label>
              <label className="check">
                <input
                  type="radio"
                  checked={!table}
                  onChange={() => update({ sourceKind: "model", dims: [], measures: [] })}
                />
                <span>
                  Another Power BI model
                  <span className="hint"> — e.g. the model before and after a migration.</span>
                </span>
              </label>
              {table ? (
                <TablePicker
                  label="Databricks table"
                  help="The table whose numbers the model should show."
                  value={form.sourceTable}
                  onChange={(v) => update({ sourceTable: v, dims: [], measures: [] })}
                />
              ) : (
                <ModelPicker
                  label="Model to compare with"
                  value={form.sourceModel}
                  onChange={(v) => update({ sourceModel: v, dims: [], measures: [] })}
                />
              )}
            </fieldset>
            <ModelPicker
              label="Power BI semantic model"
              value={form.target}
              onChange={(v) => update({ target: v, dims: [], measures: [] })}
            />
          </div>
          {sameModel && <p className="field-error">Pick two different models.</p>}
        </section>
      )}

      {step === 1 && !loading && targetMeta.state === "ready" && targetMeta.data && (
        <GrainStep
          form={form}
          update={update}
          target={targetMeta.data}
          source={sourceMeta.state === "ready" ? sourceMeta.data : null}
          cols={sourceCols.state === "ready" ? sourceCols.data : []}
        />
      )}
      {step === 2 && !loading && targetMeta.state === "ready" && targetMeta.data && (
        <MeasuresStep
          form={form}
          update={update}
          target={targetMeta.data}
          source={sourceMeta.state === "ready" ? sourceMeta.data : null}
          cols={sourceCols.state === "ready" ? sourceCols.data : []}
        />
      )}
      {step === 3 && <ReviewStep form={form} update={update} definitionId={definitionId} />}

      <div className="actions">
        {step > (editing ? 1 : 0) && (
          <button className="btn" onClick={() => setStep(step - 1)}>
            Back
          </button>
        )}
        {step < 3 && (
          <button
            className="btn primary"
            disabled={!canNext || loading || Boolean(loadError)}
            onClick={() => setStep(step + 1)}
          >
            Next
          </button>
        )}
        {step === 2 && !measOk && <span className="hint">Add at least one measure and fill in both sides.</span>}
      </div>
    </>
  );
}

// ---------- step 1: what to compare ----------

function ModelPicker(props: { label: string; value: ModelSel; onChange: (m: ModelSel) => void }) {
  const { value: v, onChange } = props;
  const none = Promise.resolve({ items: [] });
  const [conns] = useLoad(api.powerbiConnections, []);
  const [wss] = useLoad(() => (v.connection ? api.powerbiWorkspaces(v.connection) : none), [v.connection]);
  const [mds] = useLoad(
    () => (v.connection && v.workspace_id ? api.powerbiModels(v.connection, v.workspace_id) : none),
    [v.connection, v.workspace_id],
  );
  const status = (l: Load<unknown>) =>
    l.state === "loading" ? "Loading…" : l.state === "error" ? `Error: ${l.message}` : null;
  const connItems = conns.state === "ready" ? conns.data.items : [];
  const wsItems = wss.state === "ready" ? wss.data.items : [];
  const mdItems = mds.state === "ready" ? mds.data.items : [];
  const err = [wss, mds].find((l) => l.state === "error") as { message: string } | undefined;

  return (
    <fieldset className="picker">
      <legend>{props.label}</legend>
      <p className="hint">
        Read in place through a Power BI connection. You need access to the connection; ask a
        connection admin if it isn't listed or is refused.
      </p>
      <Select
        label="Connection"
        value={v.connection}
        options={connItems.map((c) => c.connection)}
        status={status(conns) ?? (connItems.length ? null : "No Power BI connections")}
        onChange={(connection) => onChange({ ...emptyModel, connection })}
      />
      <label className="field">
        <span>Workspace</span>
        <select
          value={v.workspace_id}
          disabled={!v.connection}
          onChange={(e) => {
            const w = wsItems.find((x) => x.id === e.target.value);
            onChange({ ...emptyModel, connection: v.connection, workspace_id: w?.id ?? "", workspace_name: w?.name ?? "" });
          }}
        >
          <option value="">{(v.connection && status(wss)) || "Choose…"}</option>
          {wsItems.map((w) => (
            <option key={w.id} value={w.id}>
              {w.name}
            </option>
          ))}
        </select>
      </label>
      <label className="field">
        <span>Semantic model</span>
        <select
          value={v.dataset_id}
          disabled={!v.workspace_id}
          onChange={(e) => {
            const d = mdItems.find((x) => x.id === e.target.value);
            onChange({ ...v, dataset_id: d?.id ?? "", dataset_name: d?.name ?? "" });
          }}
        >
          <option value="">{(v.workspace_id && status(mds)) || "Choose…"}</option>
          {mdItems.map((d) => (
            <option key={d.id} value={d.id}>
              {d.name}
            </option>
          ))}
        </select>
      </label>
      {err && <p className="field-error">{err.message}</p>}
    </fieldset>
  );
}

// ---------- step 2: grain ----------

interface StepProps {
  form: MForm;
  update: (p: Partial<MForm>) => void;
  target: ModelMeta;
  source: ModelMeta | null;
  cols: Cols;
}

const modelCols = (m: ModelMeta) =>
  m.tables.flatMap((t) => t.columns.map((c) => ({ table: t.name, column: c.name, type: c.type, hidden: c.hidden || t.hidden })));
const colKey = (table: string, column: string) => `${table}\u0000${column}`;

function GrainStep({ form, update, target, source, cols }: StepProps) {
  const table = form.sourceKind === "table";
  const tCols = modelCols(target);
  const sCols = source ? modelCols(source) : [];
  const set = (i: number, p: Partial<DimRow>) =>
    update({ dims: form.dims.map((d, j) => (j === i ? { ...d, ...p } : d)) });

  function pickTarget(i: number | null, key: string) {
    const c = tCols.find((x) => colKey(x.table, x.column) === key);
    if (!c) return;
    const taken = form.dims.filter((_, j) => j !== i).map((d) => d.alias);
    const sm = sCols.find((x) => x.table === c.table && x.column === c.column) ??
      sCols.find((x) => norm(x.column) === norm(c.column));
    const row: DimRow = {
      alias: aliasFor(c.column, taken),
      tTable: c.table,
      tColumn: c.column,
      sTable: table ? "" : sm?.table ?? "",
      ...(table ? matchDim(c.column, c.type, cols) : { sColumn: sm?.column ?? "", sGrain: "" as Grain }),
      sRaw: null,
    };
    update({ dims: i === null ? [...form.dims, row] : form.dims.map((d, j) => (j === i ? row : d)) });
  }

  const options = (list: typeof tCols) =>
    list.map((c) => (
      <option key={colKey(c.table, c.column)} value={colKey(c.table, c.column)}>
        {c.table}[{c.column}]{c.hidden ? " (hidden)" : ""}
      </option>
    ));

  return (
    <section className="panel">
      <h2>Grain</h2>
      <p className="hint">
        The grain is the level the measures are compared at, e.g. month × region: one row per
        combination. Pick a column of the model; its match on the other side is filled in by name,
        and you can change it. No dimensions compares the grand totals.
      </p>
      {form.dims.length > 0 && (
        <table className="grid">
          <thead>
            <tr>
              <th>Model column</th>
              <th>{table ? "Table column" : "Column in the other model"}</th>
              {table && <th>Grain</th>}
              <th />
            </tr>
          </thead>
          <tbody>
            {form.dims.map((d, i) => (
              <tr key={i}>
                <td>
                  <select value={colKey(d.tTable, d.tColumn)} onChange={(e) => pickTarget(i, e.target.value)}>
                    {options(tCols)}
                  </select>
                </td>
                <td>
                  {d.sRaw !== null ? (
                    <span className="mono small" title="Saved as an expression">
                      {d.sRaw}{" "}
                      <button className="linkish small" onClick={() => set(i, { sRaw: null })}>
                        change
                      </button>
                    </span>
                  ) : table ? (
                    <select value={d.sColumn} onChange={(e) => set(i, { sColumn: e.target.value })}>
                      <option value="">Choose…</option>
                      {cols.map((c) => (
                        <option key={c.name} value={c.name}>
                          {c.name} ({c.type})
                        </option>
                      ))}
                    </select>
                  ) : (
                    <select
                      value={colKey(d.sTable, d.sColumn)}
                      onChange={(e) => {
                        const [st, sc] = e.target.value.split("\u0000");
                        set(i, { sTable: st, sColumn: sc ?? "" });
                      }}
                    >
                      <option value={colKey("", "")}>Choose…</option>
                      {options(sCols)}
                    </select>
                  )}
                </td>
                {table && (
                  <td>
                    {d.sRaw === null && (
                      <select value={d.sGrain} onChange={(e) => set(i, { sGrain: e.target.value as Grain })}>
                        {GRAINS.map((g) => (
                          <option key={g.value} value={g.value}>
                            {g.label}
                          </option>
                        ))}
                      </select>
                    )}
                  </td>
                )}
                <td>
                  <button className="btn" onClick={() => update({ dims: form.dims.filter((_, j) => j !== i) })}>
                    Remove
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <label className="field narrow">
        <span>Add a dimension</span>
        <select value="" onChange={(e) => pickTarget(null, e.target.value)}>
          <option value="">Choose a model column…</option>
          {options(tCols.filter((c) => !form.dims.some((d) => d.tTable === c.table && d.tColumn === c.column)))}
        </select>
      </label>
      {table && (
        <p className="hint">
          Grain turns a date or timestamp into its day, month, quarter or year, to line up with a
          model column such as Month.
        </p>
      )}
    </section>
  );
}

// ---------- step 3: measures ----------

function MeasuresStep({ form, update, target, source, cols }: StepProps) {
  const table = form.sourceKind === "table";
  const set = (i: number, p: Partial<MeasRow>) =>
    update({ measures: form.measures.map((m, j) => (j === i ? { ...m, ...p } : m)) });
  const ti = (meta: ModelMeta | null, name: string) =>
    meta?.measures.find((m) => m.name === name)?.time_intelligence ?? null;

  function pickTarget(i: number | null, name: string) {
    if (!name) return;
    const taken = [...form.dims.map((d) => d.alias), ...form.measures.filter((_, j) => j !== i).map((m) => m.alias)];
    const same = source?.measures.find((m) => norm(m.name) === norm(name));
    const row: MeasRow = {
      alias: aliasFor(name, taken),
      target: name,
      sMeasure: same?.name ?? "",
      ...(table ? matchMeasure(name, cols) : { sFn: "sum" as Fn, sColumn: "" }),
      sRaw: null,
      absTol: "",
      relTolPct: "",
    };
    update({ measures: i === null ? [...form.measures, row] : form.measures.map((m, j) => (j === i ? row : m)) });
  }

  const measureOptions = (meta: ModelMeta) =>
    meta.measures.map((m) => (
      <option key={m.name} value={m.name}>
        {m.name}
        {m.time_intelligence ? ` — ${m.time_intelligence}` : ""}
        {m.hidden ? " (hidden)" : ""}
      </option>
    ));
  const numeric = cols.filter((c) => NUMERIC.test(c.type));

  return (
    <section className="panel">
      <h2>Measures</h2>
      <p className="hint">
        Each model measure is compared with {table ? "an aggregate of a table column" : "a measure of the other model"}{" "}
        at the grain. A tolerance lets small differences pass: a difference passes when it is at
        most the absolute amount plus the percentage of the model's value.
      </p>
      {form.measures.length > 0 && (
        <table className="grid">
          <thead>
            <tr>
              <th>Model measure</th>
              <th>{table ? "Computed from the table" : "Measure in the other model"}</th>
              <th>Tolerance</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {form.measures.map((m, i) => {
              const tKind = ti(target, m.target);
              const sKind = table ? null : ti(source, m.sMeasure);
              return (
                <tr key={i}>
                  <td>
                    <select value={m.target} onChange={(e) => pickTarget(i, e.target.value)}>
                      {measureOptions(target)}
                    </select>
                    {tKind !== sKind && (
                      <p className="field-error small">
                        {tKind ? `This is a ${tKind} measure` : `The other side is a ${sKind} measure`}: a
                        plain {table ? "aggregate" : "measure"} won't match it. Compare it with a measure
                        that has the same time logic, or pick the base measure.
                      </p>
                    )}
                  </td>
                  <td>
                    {m.sRaw !== null ? (
                      <span className="mono small" title="Saved as an expression">
                        {m.sRaw}{" "}
                        <button className="linkish small" onClick={() => set(i, { sRaw: null })}>
                          change
                        </button>
                      </span>
                    ) : table ? (
                      <span className="agg">
                        <select value={m.sFn} onChange={(e) => set(i, { sFn: e.target.value as Fn })}>
                          {FNS.map((f) => (
                            <option key={f.value} value={f.value}>
                              {f.label}
                            </option>
                          ))}
                        </select>
                        {m.sFn !== "count_rows" && (
                          <select value={m.sColumn} onChange={(e) => set(i, { sColumn: e.target.value })}>
                            <option value="">Choose…</option>
                            {(m.sFn === "count" || m.sFn === "min" || m.sFn === "max" ? cols : numeric).map((c) => (
                              <option key={c.name} value={c.name}>
                                {c.name}
                              </option>
                            ))}
                          </select>
                        )}
                      </span>
                    ) : (
                      source && (
                        <select value={m.sMeasure} onChange={(e) => set(i, { sMeasure: e.target.value })}>
                          <option value="">Choose…</option>
                          {measureOptions(source)}
                        </select>
                      )
                    )}
                  </td>
                  <td>
                    <span className="suffix">
                      ±
                      <input
                        className="narrow-input"
                        inputMode="decimal"
                        placeholder="0"
                        value={m.absTol}
                        onChange={(e) => set(i, { absTol: e.target.value })}
                        aria-label="Absolute tolerance"
                      />
                      +
                      <input
                        className="narrow-input"
                        inputMode="decimal"
                        placeholder="0"
                        value={m.relTolPct}
                        onChange={(e) => set(i, { relTolPct: e.target.value })}
                        aria-label="Relative tolerance in percent"
                      />
                      %
                    </span>
                  </td>
                  <td>
                    <button
                      className="btn"
                      onClick={() => update({ measures: form.measures.filter((_, j) => j !== i) })}
                    >
                      Remove
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      <label className="field narrow">
        <span>Add a measure</span>
        <select value="" onChange={(e) => pickTarget(null, e.target.value)}>
          <option value="">Choose a model measure…</option>
          {measureOptions({ ...target, measures: target.measures.filter((x) => !form.measures.some((m) => m.target === x.name)) })}
        </select>
      </label>
    </section>
  );
}

// ---------- step 4: review ----------

function ReviewStep(props: { form: MForm; update: (p: Partial<MForm>) => void; definitionId?: string }) {
  const { form, update, definitionId } = props;
  const config = useMemo(() => toMeasureConfig(form), [form]);
  const [report, setReport] = useState<ValidationReport | null>(null);
  const [checking, setChecking] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const key = JSON.stringify(config);

  useEffect(() => {
    let live = true;
    const t = setTimeout(async () => {
      setChecking(true);
      try {
        const r = await api.validate(config, false, definitionId);
        if (live) setReport(r);
      } catch (e) {
        if (live)
          setReport({
            valid: false,
            issues: [{ severity: "error", message: (e as Error).message, field: null }],
            routing: null,
            config: null,
          });
      } finally {
        if (live) setChecking(false);
      }
    }, 500);
    return () => {
      live = false;
      clearTimeout(t);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  async function save() {
    setSaving(true);
    setSaveError(null);
    try {
      const r = await api.save(config, definitionId);
      if (r.schedule_warning) sessionStorage.setItem("recon.notice", r.schedule_warning);
      window.location.hash = `#/definitions/${r.definition_id}?saved=${r.created ? r.version : 0}`;
    } catch (e) {
      const body = e instanceof ApiError ? (e.body as ValidationReport | null) : null;
      if (body?.issues) setReport({ ...body, valid: false });
      setSaveError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  const label = (m: ModelSel) => `${m.workspace_name || m.workspace_id} / ${m.dataset_name || m.dataset_id}`;
  return (
    <section className="panel">
      <div className="two">
        <label className="field">
          <span>Name</span>
          <input
            className="mono"
            value={form.name}
            disabled={Boolean(definitionId)}
            onChange={(e) => update({ name: e.target.value })}
          />
          <span className="hint">Letters, digits and underscores. Can't be changed later.</span>
        </label>
        <label className="field">
          <span>Description</span>
          <input value={form.description} onChange={(e) => update({ description: e.target.value })} />
        </label>
      </div>
      <label className="check">
        <input
          type="checkbox"
          checked={form.blankEqualsZero}
          onChange={(e) => update({ blankEqualsZero: e.target.checked })}
        />
        <span>
          Treat a blank as zero
          <span className="hint">
            {" "}
            — Power BI leaves out rows whose measures are all blank, so a row of zeros on one side
            and no row on the other count as equal.
          </span>
        </span>
      </label>

      <dl className="facts">
        <div>
          <dt>Compared with</dt>
          <dd className="mono">{form.sourceKind === "table" ? fullName(form.sourceTable) : label(form.sourceModel)}</dd>
        </div>
        <div>
          <dt>Model</dt>
          <dd className="mono">{label(form.target)}</dd>
        </div>
        <div>
          <dt>Grain</dt>
          <dd>{form.dims.map((d) => d.tColumn).join(" × ") || "grand total"}</dd>
        </div>
        <div>
          <dt>Measures</dt>
          <dd>{form.measures.map((m) => m.target).join(", ")}</dd>
        </div>
      </dl>

      <h2>
        Checks before saving{" "}
        {checking && (
          <span className="hint inline">
            <span className="spinner" aria-hidden /> Checking both sides…
          </span>
        )}
      </h2>
      <p className="hint">
        The app reads one row from each side and counts the rows at this grain, as you, through the
        connection.
      </p>
      {report && <IssueList issues={report.issues} />}

      <details className="config">
        <summary>Configuration (JSON)</summary>
        <pre>{JSON.stringify(report?.config ?? config, null, 2)}</pre>
      </details>

      {saveError && <p className="field-error">{saveError}</p>}
      <div className="actions">
        <button className="btn primary" disabled={saving || checking || !report?.valid} onClick={save}>
          {saving ? "Saving…" : definitionId ? "Save new version" : "Save measure check"}
        </button>
        {report && !report.valid && <span className="hint">Fix the errors above to save.</span>}
      </div>
    </section>
  );
}
