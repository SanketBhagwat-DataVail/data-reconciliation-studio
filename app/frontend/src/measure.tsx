import { useEffect, useMemo, useState } from "react";
import { api, type ModelMeta, type NamedId } from "./api";
import { emptyTable, fullName, tableChosen, type TableSel } from "./form";
import {
  FieldIssues,
  NameCard,
  Problem,
  ReviewChecks,
  StepFooter,
  StepTitle,
  Stepper,
  SummaryPart,
  nameProblem,
  numberProblem,
  useSave,
  useStepFocus,
  useValidation,
  type Place,
  type Validation,
} from "./steps";
import {
  Button,
  Card,
  ErrorState,
  Icon,
  Loading,
  Notice,
  PageHeader,
  SearchPicker,
  useLoad,
  type Load,
  type Option,
} from "./ui";
import { PickField, TablePicker } from "./wizard";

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

// ---------- problems found in the form, per step ----------

const dimMissing = (d: DimRow) => d.sRaw === null && !d.sColumn;
const measMissing = (m: MeasRow, table: boolean) =>
  table ? m.sRaw === null && m.sFn !== "count_rows" && !m.sColumn : !m.sMeasure;

function stepProblems(f: MForm): string[][] {
  const table = f.sourceKind === "table";
  const name = nameProblem(f.name);
  const sides = [
    ...(table
      ? tableChosen(f.sourceTable)
        ? []
        : ["Choose the Databricks table."]
      : modelChosen(f.sourceModel)
        ? []
        : ["Choose the model to compare with."]),
    ...(modelChosen(f.target) ? [] : ["Choose the Power BI model."]),
  ];
  if (!sides.length && sameModel(f)) sides.push("Pick two different models.");
  return [
    sides,
    f.dims.some(dimMissing) ? ["Choose a match for every column of the grain."] : [],
    [
      ...(f.measures.length ? [] : ["Add at least one measure."]),
      ...(f.measures.some((m) => measMissing(m, table)) ? ["Choose what each measure is compared with."] : []),
      ...(f.measures.some((m) => numberProblem(m.absTol) || numberProblem(m.relTolPct))
        ? ["Correct the marked tolerance."]
        : []),
    ],
    name ? [name] : [],
  ];
}

const sameModel = (f: MForm) =>
  f.sourceKind === "model" && modelChosen(f.sourceModel) && f.sourceModel.dataset_id === f.target.dataset_id;

/* eslint-disable @typescript-eslint/no-explicit-any */
/** The step and field a server issue is about: a side, or an alias of the grid. */
export function locateMeasureIssue(field: string | null, config: any): Place | null {
  if (!field) return null;
  const mc = config.measure_check;
  const parts = field.split(".");
  if (field === "name") return { step: 3, slot: "name", value: config.name };
  // A side's message can be about the whole grid (e.g. too many rows), so any change counts.
  if (parts[0] === "source" || parts[0] === "target")
    return { step: 0, slot: parts[0], value: [config[parts[0]], mc.dimensions, mc.measures] };
  const i = Number(parts[2]);
  const dim = parts[1] === "dimensions" ? mc.dimensions[i] : mc.dimensions.find((d: any) => d.alias === field);
  if (dim) return { step: 1, slot: `dim:${dim.alias}`, value: dim };
  const meas = parts[1] === "measures" ? mc.measures[i] : mc.measures.find((m: any) => m.alias === field);
  if (meas) return { step: 2, slot: `measure:${meas.alias}`, value: meas };
  return null;
}
/* eslint-enable @typescript-eslint/no-explicit-any */

// ---------- the page ----------

export function MeasureWizard({ definitionId, config: saved }: { definitionId?: string; config?: unknown }) {
  const editing = Boolean(definitionId);
  const [form, setForm] = useState<MForm>(() => (saved ? measureFormFrom(saved) : emptyMForm()));
  const [step, setStep] = useState(editing ? 1 : 0);
  const [reached, setReached] = useState(editing ? STEPS.length - 1 : 0);
  const [tried, setTried] = useState(false);
  const update = (p: Partial<MForm>) => setForm((f) => ({ ...f, ...p }));
  const table = form.sourceKind === "table";
  const t = form.target;
  const s = form.sourceModel;

  const [targetMeta, retryTarget] = useLoad<ModelMeta | null>(
    () => (step > 0 && modelChosen(t) ? api.powerbiMeta(t.connection, t.workspace_id, t.dataset_id) : Promise.resolve(null)),
    [step > 0, t.connection, t.workspace_id, t.dataset_id],
  );
  const [sourceMeta, retrySource] = useLoad<ModelMeta | null>(
    () => (step > 0 && !table && modelChosen(s) ? api.powerbiMeta(s.connection, s.workspace_id, s.dataset_id) : Promise.resolve(null)),
    [step > 0, table, s.connection, s.workspace_id, s.dataset_id],
  );
  const [sourceCols, retryCols] = useLoad<Cols>(
    () =>
      step > 0 && table && tableChosen(form.sourceTable)
        ? api.columns(fullName(form.sourceTable)).then((r) => r.items)
        : Promise.resolve([]),
    [step > 0, table, fullName(form.sourceTable)],
  );

  // A config saved outside the wizard may lack the names: look them up once, so the
  // saved version (and its runs) show the model by name.
  useEffect(() => {
    if (!saved) return;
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

  const config = useMemo(() => toMeasureConfig(form), [form]);
  const validation = useValidation(config, definitionId, step === 3, locateMeasureIssue);
  const { saving, error: saveError, save } = useSave(config, definitionId, validation);
  const problems = stepProblems(form);
  useStepFocus(step);

  const loads: { load: Load<unknown>; retry: () => void }[] = [
    { load: targetMeta, retry: retryTarget },
    table ? { load: sourceCols, retry: retryCols } : { load: sourceMeta, retry: retrySource },
  ];
  const needsData = step === 1 || step === 2;
  const failed = needsData ? loads.filter((l) => l.load.state === "error") : [];
  const loading = needsData && !failed.length && loads.some((l) => l.load.state === "loading");

  const show = (i: number) => {
    setTried(false);
    setStep(i);
    setReached((r) => Math.max(r, i));
  };
  /** Go to a step; the steps before it must be complete. */
  const go = (to: number) => {
    const blocked = problems.findIndex((p, i) => i >= step && i < to && p.length > 0);
    if (blocked < 0) return show(to);
    if (blocked !== step) show(blocked);
    setTried(true);
  };
  const locked = (i: number) => editing && i === 0;
  /** New sides: what was picked from the old ones no longer applies. */
  const sides = (p: Partial<MForm>) => {
    update({ ...p, dims: [], measures: [] });
    setReached(0);
  };
  const steps = {
    form,
    update,
    tried,
    validation,
    target: targetMeta.state === "ready" ? targetMeta.data : null,
    source: sourceMeta.state === "ready" ? sourceMeta.data : null,
    cols: sourceCols.state === "ready" ? sourceCols.data : [],
  };

  return (
    <>
      <PageHeader
        crumbs={
          editing
            ? [
                { label: "Reconciliations", to: "/reconciliations" },
                { label: form.name || "…", to: `/definitions/${definitionId}` },
                { label: "Edit" },
              ]
            : [
                { label: "Reconciliations", to: "/reconciliations" },
                { label: "New", to: "/new" },
                { label: "Measure check" },
              ]
        }
        title={editing ? `Edit ${form.name}` : "New measure check (consumption layer)"}
        description={
          editing
            ? "Saving creates a new version. Earlier versions and their runs stay as they are."
            : "Compare the measures of a Power BI semantic model with Databricks, for example sales by month × region."
        }
      />
      <Stepper
        steps={STEPS}
        current={step}
        reached={reached}
        attention={validation.stepsWithErrors}
        locked={locked}
        onGo={go}
      />

      {failed.map(({ load, retry }, i) => (
        <ErrorState key={i} message={(load as { message: string }).message} retry={retry} />
      ))}
      {loading && <Loading label="Reading the model and the table" />}

      {step === 0 && (
        <Card>
          <StepTitle title="What to compare">
            The model on the right should show the numbers of the table or model on the left.
          </StepTitle>
          <div className="segmented" role="radiogroup" aria-label="Compare the model with">
            <KindRadio
              on={table}
              title="With a Databricks table"
              hint="The gold table the model is built on, or its migrated copy."
              onPick={() => sides({ sourceKind: "table" })}
            />
            <KindRadio
              on={!table}
              title="With another Power BI model"
              hint="For example, the model before and after a migration."
              onPick={() => sides({ sourceKind: "model" })}
            />
          </div>
          <div className="two">
            <div>
              {table ? (
                <TablePicker
                  label="Databricks table"
                  help="Only tables you can read are listed."
                  value={form.sourceTable}
                  missing={tried}
                  onChange={(v) => sides({ sourceTable: v })}
                />
              ) : (
                <ModelPicker
                  label="Model to compare with"
                  value={form.sourceModel}
                  missing={tried}
                  onChange={(v) => sides({ sourceModel: v })}
                />
              )}
              <FieldIssues issues={validation.at("source")} />
            </div>
            <div>
              <ModelPicker
                label="Power BI semantic model"
                value={form.target}
                missing={tried}
                onChange={(v) => sides({ target: v })}
              />
              <FieldIssues issues={validation.at("target")} />
              {sameModel(form) && <Problem>Pick two different models.</Problem>}
            </div>
          </div>
        </Card>
      )}

      {step === 1 && !loading && !failed.length && steps.target && <GrainStep {...steps} target={steps.target} />}
      {step === 2 && !loading && !failed.length && steps.target && <MeasuresStep {...steps} target={steps.target} />}
      {step === 3 && (
        <>
          <StepTitle title="Review and save">Read what this check will do, then save it.</StepTitle>
          <NameCard
            name={form.name}
            description={form.description}
            fixed={editing}
            issues={validation.at("name")}
            onChange={update}
          />
          <Summary form={form} update={update} onEdit={(i) => (locked(i) ? undefined : () => go(i))} />
          <ReviewChecks
            validation={validation}
            config={config}
            locate={locateMeasureIssue}
            steps={STEPS}
            canGo={(i) => !locked(i)}
            onGo={go}
            saveError={saveError}
            hint="The app reads one row from each side and counts the rows at this grain, as you, through the connection."
          />
        </>
      )}

      <StepFooter
        hint={
          step === 3
            ? validation.fresh && !validation.report?.valid && "Fix the errors to save."
            : tried && problems[step][0]
        }
      >
        {step > (editing ? 1 : 0) && <Button onClick={() => go(step - 1)}>Back</Button>}
        {step < 3 ? (
          <Button variant="primary" disabled={loading || failed.length > 0} onClick={() => go(step + 1)}>
            Next
          </Button>
        ) : (
          <Button
            variant="primary"
            disabled={saving || validation.checking || !validation.fresh || !validation.report?.valid}
            onClick={save}
          >
            {saving ? "Saving…" : editing ? "Save new version" : "Save measure check"}
          </Button>
        )}
      </StepFooter>
    </>
  );
}

// ---------- step 1: what to compare ----------

function KindRadio(props: { on: boolean; title: string; hint: string; onPick: () => void }) {
  return (
    <label className={`segment${props.on ? " on" : ""}`}>
      <input type="radio" name="source-kind" checked={props.on} onChange={props.onPick} />
      <span>
        {props.title}
        <span className="hint block">{props.hint}</span>
      </span>
    </label>
  );
}

function ModelPicker(props: {
  label: string;
  value: ModelSel;
  missing: boolean;
  onChange: (m: ModelSel) => void;
}) {
  const { value: v, onChange, missing } = props;
  const none = Promise.resolve({ items: [] as NamedId[] });
  const [conns] = useLoad(api.powerbiConnections, []);
  const [wss] = useLoad(() => (v.connection ? api.powerbiWorkspaces(v.connection) : none), [v.connection]);
  const [mds] = useLoad(
    () => (v.connection && v.workspace_id ? api.powerbiModels(v.connection, v.workspace_id) : none),
    [v.connection, v.workspace_id],
  );
  const named = (d: { items: NamedId[] }) => d.items.map((x) => ({ value: x.id, label: x.name }));
  const nameOf = (l: typeof wss, id: string) =>
    (l.state === "ready" && l.data.items.find((x) => x.id === id)?.name) || "";

  return (
    <fieldset className="picker">
      <legend>{props.label}</legend>
      <p className="hint">Read in place through a Power BI connection you can use.</p>
      <PickField
        label="Connection"
        load={conns}
        options={(d) => d.items.map((c) => ({ value: c.connection, label: c.connection, hint: c.comment }))}
        value={v.connection}
        missing={missing}
        none="No Power BI connection you can use. Ask a connection admin."
        onChange={(connection) => onChange({ ...emptyModel, connection })}
      />
      <PickField
        label="Workspace"
        load={wss}
        options={named}
        value={v.workspace_id}
        valueLabel={v.workspace_name}
        disabled={!v.connection}
        missing={missing}
        none="The connection's service principal isn't in any workspace."
        onChange={(id) =>
          onChange({ ...emptyModel, connection: v.connection, workspace_id: id, workspace_name: nameOf(wss, id) })
        }
      />
      <PickField
        label="Semantic model"
        load={mds}
        options={named}
        value={v.dataset_id}
        valueLabel={v.dataset_name}
        disabled={!v.workspace_id}
        missing={missing}
        none="No semantic models in this workspace."
        onChange={(id) => onChange({ ...v, dataset_id: id, dataset_name: nameOf(mds, id) })}
      />
    </fieldset>
  );
}

// ---------- step 2: grain ----------

interface StepProps {
  form: MForm;
  update: (p: Partial<MForm>) => void;
  tried: boolean;
  validation: Validation;
  target: ModelMeta;
  source: ModelMeta | null;
  cols: Cols;
}

const modelCols = (m: ModelMeta) =>
  m.tables.flatMap((t) => t.columns.map((c) => ({ table: t.name, column: c.name, type: c.type, hidden: c.hidden || t.hidden })));
const colKey = (table: string, column: string) => `${table}\u0000${column}`;
const colOptions = (list: ReturnType<typeof modelCols>): Option[] =>
  list.map((c) => ({
    value: colKey(c.table, c.column),
    label: `${c.table}[${c.column}]`,
    hint: [c.type, c.hidden && "hidden"].filter(Boolean).join(", "),
  }));
/** Options that always include the saved value, even if the model no longer has it. */
const withValue = (options: Option[], value: string, label = value): Option[] =>
  !value || options.some((o) => o.value === value) ? options : [{ value, label, hint: "not found" }, ...options];

/** An expression saved outside the wizard: shown as it is, until the user replaces it. */
function SavedExpression({ text, onChange }: { text: string; onChange: () => void }) {
  return (
    <span className="saved-expr">
      <span className="mono small">{text}</span>{" "}
      <button type="button" className="link small" onClick={onChange}>
        Replace
      </button>
    </span>
  );
}

function GrainStep({ form, update, tried, validation: v, target, source, cols }: StepProps) {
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

  const unused = tCols.filter((c) => !form.dims.some((d) => d.tTable === c.table && d.tColumn === c.column));
  return (
    <Card>
      <StepTitle title="Grain">
        The level the measures are compared at, for example month × region: one row per combination. Without
        any column, only the grand totals are compared.
      </StepTitle>
      {form.dims.length > 0 && (
        <table className="grid compact pickers">
          <thead>
            <tr>
              <th>Model column</th>
              <th>{table ? "Table column" : "Column in the other model"}</th>
              {table && <th>Date level</th>}
              <th>
                <span className="sr-only">Remove</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {form.dims.map((d, i) => (
              <tr key={i}>
                <td className="pick-cell">
                  <SearchPicker
                    label={`Model column ${i + 1}`}
                    value={colKey(d.tTable, d.tColumn)}
                    options={withValue(
                      colOptions([...tCols.filter((c) => c.table === d.tTable && c.column === d.tColumn), ...unused]),
                      colKey(d.tTable, d.tColumn),
                      `${d.tTable}[${d.tColumn}]`,
                    )}
                    onChange={(key) => pickTarget(i, key)}
                  />
                  <FieldIssues issues={v.at(`dim:${d.alias}`)} />
                </td>
                <td className="pick-cell">
                  {d.sRaw !== null ? (
                    <SavedExpression text={d.sRaw} onChange={() => set(i, { sRaw: null })} />
                  ) : table ? (
                    <SearchPicker
                      mono
                      label={`Table column for ${d.tColumn}`}
                      placeholder="Search or choose…"
                      value={d.sColumn || null}
                      invalid={tried && !d.sColumn}
                      options={withValue(cols.map((c) => ({ value: c.name, label: c.name, hint: c.type })), d.sColumn)}
                      onChange={(sColumn) => set(i, { sColumn })}
                    />
                  ) : (
                    <SearchPicker
                      label={`Column in the other model for ${d.tColumn}`}
                      placeholder="Search or choose…"
                      value={d.sColumn ? colKey(d.sTable, d.sColumn) : null}
                      invalid={tried && !d.sColumn}
                      options={withValue(
                        colOptions(sCols),
                        d.sColumn ? colKey(d.sTable, d.sColumn) : "",
                        `${d.sTable}[${d.sColumn}]`,
                      )}
                      onChange={(key) => {
                        const [sTable, sColumn] = key.split("\u0000");
                        set(i, { sTable, sColumn });
                      }}
                    />
                  )}
                  {dimMissing(d) &&
                    (tried ? (
                      <Problem>Choose the matching column.</Problem>
                    ) : (
                      <span className="hint">No match found by name. Choose one.</span>
                    ))}
                </td>
                {table && (
                  <td>
                    {d.sRaw === null && (
                      <select
                        aria-label={`Date level for ${d.tColumn}`}
                        value={d.sGrain}
                        onChange={(e) => set(i, { sGrain: e.target.value as Grain })}
                      >
                        {GRAINS.map((g) => (
                          <option key={g.value} value={g.value}>
                            {g.label}
                          </option>
                        ))}
                      </select>
                    )}
                  </td>
                )}
                <td className="row-action">
                  <Button
                    size="small"
                    aria-label={`Remove ${d.tColumn}`}
                    onClick={() => update({ dims: form.dims.filter((_, j) => j !== i) })}
                  >
                    Remove
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div className="field narrow">
        <span>Add a column to the grain</span>
        <SearchPicker
          label="Add a column to the grain"
          placeholder="Search the model's columns…"
          value={null}
          options={colOptions(unused)}
          onChange={(key) => pickTarget(null, key)}
        />
        <span className="hint">
          {table
            ? "Its table column is filled in by name. Date level turns a date into its month, quarter or year, to match a model column such as Month."
            : "Its match in the other model is filled in by name, and you can change it."}
        </span>
      </div>
    </Card>
  );
}

// ---------- step 3: measures ----------

function MeasuresStep({ form, update, tried, validation: v, target, source, cols }: StepProps) {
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

  const options = (list: ModelMeta["measures"]): Option[] =>
    list.map((m) => ({
      value: m.name,
      label: m.name,
      hint: [m.time_intelligence, m.hidden && "hidden"].filter(Boolean).join(", "),
    }));
  const unused = target.measures.filter((x) => !form.measures.some((m) => m.target === x.name));
  const numeric = cols.filter((c) => NUMERIC.test(c.type));

  return (
    <Card>
      <StepTitle title="Measures">
        Each measure of the model is compared with{" "}
        {table ? "a total computed from the table" : "a measure of the other model"}, for every row of the grain.
      </StepTitle>
      {form.measures.length > 0 && (
        <table className="grid compact pickers">
          <thead>
            <tr>
              <th>Model measure</th>
              <th>{table ? "Computed from the table" : "Measure in the other model"}</th>
              <th>Allowed difference (±)</th>
              <th>
                <span className="sr-only">Remove</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {form.measures.map((m, i) => {
              const tKind = ti(target, m.target);
              const sKind = table ? null : ti(source, m.sMeasure);
              const tol = numberProblem(m.absTol) ?? numberProblem(m.relTolPct);
              const issues = v.at(`measure:${m.alias}`);
              const missing = measMissing(m, table);
              return (
                <tr key={i}>
                  <td className="pick-cell">
                    <SearchPicker
                      label={`Model measure ${i + 1}`}
                      value={m.target}
                      options={withValue(
                        options([...target.measures.filter((x) => x.name === m.target), ...unused]),
                        m.target,
                      )}
                      onChange={(name) => pickTarget(i, name)}
                    />
                    {tKind !== sKind && !issues.length && (
                      <span className="field-issue warn">
                        <Icon name="notCompared" />{" "}
                        {tKind ? `This is a ${tKind} measure` : `The other side is a ${sKind} measure`}: a plain{" "}
                        {table ? "total" : "measure"} won't match it. Compare it with a measure that has the same
                        time logic, or pick the base measure.
                      </span>
                    )}
                    <FieldIssues issues={issues} />
                  </td>
                  <td className="pick-cell">
                    {m.sRaw !== null ? (
                      <SavedExpression text={m.sRaw} onChange={() => set(i, { sRaw: null })} />
                    ) : table ? (
                      <div className="agg-stack">
                        <select
                          aria-label={`How ${m.target} is computed from the table`}
                          value={m.sFn}
                          onChange={(e) => set(i, { sFn: e.target.value as Fn })}
                        >
                          {FNS.map((f) => (
                            <option key={f.value} value={f.value}>
                              {f.label}
                            </option>
                          ))}
                        </select>
                        {m.sFn !== "count_rows" && (
                          <SearchPicker
                            mono
                            label={`Table column for ${m.target}`}
                            placeholder="Search or choose…"
                            value={m.sColumn || null}
                            invalid={tried && missing}
                            options={withValue(
                              (m.sFn === "count" || m.sFn === "min" || m.sFn === "max" ? cols : numeric).map((c) => ({
                                value: c.name,
                                label: c.name,
                                hint: c.type,
                              })),
                              m.sColumn,
                            )}
                            onChange={(sColumn) => set(i, { sColumn })}
                          />
                        )}
                      </div>
                    ) : (
                      <SearchPicker
                        label={`Measure in the other model for ${m.target}`}
                        placeholder="Search or choose…"
                        value={m.sMeasure || null}
                        invalid={tried && missing}
                        options={withValue(options(source?.measures ?? []), m.sMeasure)}
                        onChange={(sMeasure) => set(i, { sMeasure })}
                      />
                    )}
                    {missing &&
                      (tried ? (
                        <Problem>Choose a {table ? "column" : "measure"}.</Problem>
                      ) : (
                        <span className="hint">No match found by name. Choose one.</span>
                      ))}
                  </td>
                  <td>
                    <span className="suffix">
                      <input
                        className="narrow-input"
                        inputMode="decimal"
                        placeholder="0"
                        value={m.absTol}
                        onChange={(e) => set(i, { absTol: e.target.value })}
                        aria-label={`Allowed difference for ${m.target}, as an amount`}
                        aria-invalid={Boolean(numberProblem(m.absTol))}
                      />
                      +
                      <input
                        className="narrow-input"
                        inputMode="decimal"
                        placeholder="0"
                        value={m.relTolPct}
                        onChange={(e) => set(i, { relTolPct: e.target.value })}
                        aria-label={`Allowed difference for ${m.target}, in percent`}
                        aria-invalid={Boolean(numberProblem(m.relTolPct))}
                      />
                      %
                    </span>
                    {tol && <Problem>{tol}</Problem>}
                  </td>
                  <td className="row-action">
                    <Button
                      size="small"
                      aria-label={`Remove ${m.target}`}
                      onClick={() => update({ measures: form.measures.filter((_, j) => j !== i) })}
                    >
                      Remove
                    </Button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {form.measures.length > 0 && (
        <p className="hint after-table">
          A difference passes when it is at most the amount plus the percentage of the model's value. Leave both
          empty to accept no difference.
        </p>
      )}
      <div className={`field narrow${tried && !form.measures.length ? " has-error" : ""}`}>
        <span>Add a measure</span>
        <SearchPicker
          label="Add a measure"
          placeholder="Search the model's measures…"
          value={null}
          invalid={tried && !form.measures.length}
          options={options(unused)}
          onChange={(name) => pickTarget(null, name)}
        />
        {tried && !form.measures.length && <Problem>Add at least one measure.</Problem>}
      </div>
    </Card>
  );
}

// ---------- step 4: review ----------

const modelLabel = (m: ModelSel) => `${m.workspace_name || m.workspace_id} / ${m.dataset_name || m.dataset_id}`;

function dimText(d: DimRow, table: boolean): string {
  if (!table) return `${d.sTable}[${d.sColumn}]`;
  if (d.sRaw !== null) return d.sRaw;
  return d.sGrain ? `${d.sColumn}, by ${d.sGrain}` : d.sColumn;
}

function measText(m: MeasRow, table: boolean): string {
  if (!table) return m.sMeasure;
  if (m.sRaw !== null) return m.sRaw;
  const fn = FNS.find((f) => f.value === m.sFn)!.label;
  return m.sFn === "count_rows" ? fn : `${fn} ${m.sColumn}`;
}

function tolText(m: MeasRow): string {
  const parts = [Number(m.absTol) > 0 && m.absTol.trim(), Number(m.relTolPct) > 0 && `${m.relTolPct.trim()}%`];
  return parts.filter(Boolean).join(" + ") || "0";
}

function Summary(props: {
  form: MForm;
  update: (p: Partial<MForm>) => void;
  onEdit: (step: number) => (() => void) | undefined;
}) {
  const { form, update, onEdit } = props;
  const table = form.sourceKind === "table";
  return (
    <Card title="Summary">
      <SummaryPart title="Sides" onEdit={onEdit(0)}>
        <div>
          <span className="hint">{table ? "Databricks" : "Power BI"}</span>{" "}
          <span className="mono">{table ? fullName(form.sourceTable) : modelLabel(form.sourceModel)}</span>
        </div>
        <div>
          <span className="hint">Power BI</span> <span className="mono">{modelLabel(form.target)}</span>
          <span className="hint"> through {form.target.connection}</span>
        </div>
        {table && form.sourceFilter && (
          <div>
            <span className="hint">Table rows where</span> <span className="mono">{form.sourceFilter}</span>
          </div>
        )}
      </SummaryPart>
      <SummaryPart title="Grain" onEdit={onEdit(1)}>
        {form.dims.length
          ? form.dims.map((d) => (
              <div key={d.alias}>
                {d.tTable}[{d.tColumn}] <span className="hint">↔</span> {dimText(d, table)}
              </div>
            ))
          : "Grand totals only"}
      </SummaryPart>
      <SummaryPart title="Measures" onEdit={onEdit(2)}>
        {form.measures.map((m) => (
          <div key={m.alias}>
            {m.target} <span className="hint">↔</span> {measText(m, table)}{" "}
            <span className="hint">allowed difference ± {tolText(m)}</span>
          </div>
        ))}
      </SummaryPart>
      <SummaryPart title="Blanks">
        <label className="check">
          <input
            type="checkbox"
            checked={form.blankEqualsZero}
            onChange={(e) => update({ blankEqualsZero: e.target.checked })}
          />
          <span>
            Treat a blank as zero
            <span className="hint block">
              Power BI leaves out rows whose measures are all blank. With this on, a row of zeros on one side and no
              row on the other count as equal.
            </span>
          </span>
        </label>
      </SummaryPart>
      <Notice title="This checks the consumption layer.">
        It shows whether the reports match the data, at this grain. It doesn't replace a row check, which finds
        single rows that are missing or different.
      </Notice>
    </Card>
  );
}
