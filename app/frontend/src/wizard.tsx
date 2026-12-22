import { Fragment, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, type Issue, type Suggestion } from "./api";
import {
  emptyForm,
  fromConfig,
  fullName,
  keptExclusions,
  rowsFromSuggestion,
  tableChosen,
  toConfig,
  type Aggregate,
  type ColRow,
  type Form,
  type TableSel,
} from "./form";
import { MeasureWizard } from "./measure";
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
  Link,
  Loading,
  PageHeader,
  SearchPicker,
  num,
  useLoad,
  type Load,
  type Option,
} from "./ui";

const STEPS = ["Tables", "Columns and key", "Checks", "Review and save"];
const NUMERIC = /^(tinyint|smallint|int|integer|bigint|decimal|numeric|float|double|real)/i;

// ---------- problems found in the form, per step ----------

const NO_KEY = "Choose at least one key column.";

function stepProblems(form: Form): string[][] {
  const needsKey = form.columnCompare && !form.rows.some((r) => r.key && r.source);
  const badTolerance = form.rows.some((r) => r.source && r.include && !r.key && numberProblem(r.absTol));
  const badLimits = [form.maxRowCountDiffPct, form.maxMissingPct, form.maxMismatchPct].some((v) =>
    numberProblem(v, 100),
  );
  const name = nameProblem(form.name);
  return [
    [
      ...(tableChosen(form.source) ? [] : ["Choose the source table."]),
      ...(tableChosen(form.target) ? [] : ["Choose the target table."]),
    ],
    [...(needsKey ? [NO_KEY] : []), ...(badTolerance ? ["Correct the tolerance marked in the table."] : [])],
    [
      ...(needsKey ? ["The row-by-row comparison needs a key column."] : []),
      ...(form.aggregates.some((a) => !a.column) ? ["Choose a column for every total, or remove it."] : []),
      ...(badLimits || (!form.fullDetail && numberProblem(form.sampleCap)) ? ["Correct the marked number."] : []),
    ],
    name ? [name] : [],
  ];
}

/* eslint-disable @typescript-eslint/no-explicit-any */
/** The step and field a server issue is about (field names from the backend's checks). */
export function locateRowIssue(field: string | null, config: any): Place | null {
  if (!field) return null;
  const [head, second, third] = field.split(".");
  const column = (target: string, part = ""): Place => {
    const eq = (x: any) => String(x).toLowerCase() === target.toLowerCase();
    return {
      step: 1,
      slot: `column:${target.toLowerCase()}${part}`,
      value: [
        config.column_mapping?.find((m: any) => eq(m.target)),
        config.tolerances?.find((t: any) => eq(t.column)),
        config.exclude_columns?.some(eq),
      ],
    };
  };
  switch (head) {
    case "name":
      return { step: 3, slot: "name", value: config.name };
    case "source":
    case "target":
      return { step: 0, slot: head, value: config[head] };
    case "join_keys":
      return { step: 1, slot: "key", value: config.join_keys };
    case "source_filter":
    case "target_filter":
      return { step: 2, slot: head, value: config[head] };
    case "checks":
    case "thresholds":
      return { step: 2, slot: "checks", value: config[head] };
    case "column_mapping": {
      // The index of an entry (shape errors) or the target column (expression errors).
      const target = /^\d+$/.test(second ?? "") ? config.column_mapping?.[Number(second)]?.target : second;
      return target ? column(target, third?.endsWith("_transform") ? `.${third}` : "") : null;
    }
    case "tolerances": {
      const target = config.tolerances?.[Number(second)]?.column;
      return target ? column(target) : null;
    }
    case "engine":
    case "description":
    case "mismatch_sample_cap":
      return null;
    default:
      return second === undefined ? column(head) : null;
  }
}
/* eslint-enable @typescript-eslint/no-explicit-any */

function RowWizard({ definitionId }: { definitionId?: string }) {
  const editing = Boolean(definitionId);
  const [form, setForm] = useState<Form>(emptyForm);
  const [suggestion, setSuggestion] = useState<Suggestion | null>(null);
  const [suggestedFor, setSuggestedFor] = useState("");
  const [step, setStep] = useState(0);
  const [reached, setReached] = useState(0);
  const [tried, setTried] = useState(false);
  const [busy, setBusy] = useState<string | null>(editing ? "Loading the current version" : null);
  const [error, setError] = useState<string | null>(null);

  // Edit: load the current version, then re-read both tables' columns.
  useEffect(() => {
    if (!definitionId) return;
    (async () => {
      try {
        const { definition } = await api.definition(definitionId);
        const c = definition.config as Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
        const pair = `${fullName(c.source)}|${fullName(c.target)}`;
        const s = await api.suggest({
          source_table: fullName(c.source),
          target_table: fullName(c.target),
          target_filter: c.target_filter ?? null,
        });
        setSuggestion(s);
        setSuggestedFor(pair);
        setForm(fromConfig(c, s));
        setStep(1);
        setReached(STEPS.length - 1);
      } catch (e) {
        setError((e as Error).message);
      } finally {
        setBusy(null);
      }
    })();
  }, [definitionId]);

  const update = (patch: Partial<Form>) => setForm((f) => ({ ...f, ...patch }));
  const pair = `${fullName(form.source)}|${fullName(form.target)}`;
  const config = useMemo(() => toConfig(form), [form]);
  const validation = useValidation(config, definitionId, step === 3 && !busy, locateRowIssue);
  const { saving, error: saveError, save } = useSave(config, definitionId, validation);
  const problems = stepProblems(form);
  useStepFocus(step);

  const show = (i: number) => {
    setTried(false);
    setStep(i);
    setReached((r) => Math.max(r, i));
  };

  /** Go to a step; the steps before it must be complete. */
  async function go(to: number) {
    setError(null);
    if (to <= step) return show(to);
    const blocked = problems.findIndex((p, i) => i >= step && i < to && p.length > 0);
    if (blocked >= 0) {
      if (blocked !== step) show(blocked);
      return setTried(true);
    }
    if (step > 0 || (suggestion && suggestedFor === pair)) return show(to);
    // The tables changed: read their columns, which starts the later steps afresh.
    setBusy("Reading both tables and profiling likely keys");
    try {
      const s = await api.suggest({
        source_table: fullName(form.source),
        target_table: fullName(form.target),
        target_filter: form.targetFilter || null,
      });
      setSuggestion(s);
      setSuggestedFor(pair);
      update({ rows: rowsFromSuggestion(s), name: form.name || s.name });
      show(1);
      setReached(1);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  const locked = (i: number) => busy !== null || (editing && i === 0);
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
                { label: "Rows of two tables" },
              ]
        }
        title={editing ? `Edit ${form.name}` : "New row check"}
        description={
          editing
            ? "Saving creates a new version. Earlier versions and their runs stay as they are."
            : "Pick two tables, confirm how their columns line up, choose the checks, then save."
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

      {error && <ErrorState message={error} />}
      {busy && <Loading label={busy} />}

      {!busy && !(editing && !suggestion) && (
        <>
          {step === 0 && <TablesStep form={form} update={update} tried={tried} validation={validation} />}
          {step === 1 && suggestion && (
            <ColumnsStep form={form} suggestion={suggestion} update={update} tried={tried} validation={validation} />
          )}
          {step === 2 && (
            <ChecksStep form={form} update={update} tried={tried} validation={validation} onGo={go} />
          )}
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
              <Summary form={form} onEdit={(i) => (locked(i) ? undefined : () => go(i))} />
              <ReviewChecks
                validation={validation}
                config={config}
                locate={locateRowIssue}
                steps={STEPS}
                canGo={(i) => !locked(i)}
                onGo={go}
                saveError={saveError}
              >
                {form.columnCompare && (config.join_keys as string[]).length > 0 && (
                  <Button disabled={validation.checking} onClick={() => validation.check(true)}>
                    {validation.deepDone ? "Check the key again" : "Check the key against the data"}
                  </Button>
                )}
              </ReviewChecks>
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
              <Button variant="primary" onClick={() => go(step + 1)}>
                Next
              </Button>
            ) : (
              <Button
                variant="primary"
                disabled={saving || validation.checking || !validation.fresh || !validation.report?.valid}
                onClick={save}
              >
                {saving ? "Saving…" : editing ? "Save new version" : "Save check"}
              </Button>
            )}
          </StepFooter>
        </>
      )}
    </>
  );
}

/** New reconciliation: choose what kind first. Edit: the kind of the saved config. */
export function WizardPage({ definitionId, kind }: { definitionId?: string; kind?: string | null }) {
  const [def] = useLoad(
    () => (definitionId ? api.definition(definitionId) : Promise.resolve(null)),
    [definitionId],
  );
  if (definitionId) {
    if (def.state === "loading") return <Loading label="Loading the current version" />;
    if (def.state === "error") return <ErrorState message={def.message} />;
    const config = def.data?.definition.config;
    if (config?.measure_check) return <MeasureWizard definitionId={definitionId} config={config} />;
    return <RowWizard definitionId={definitionId} />;
  }
  if (kind === "rows") return <RowWizard />;
  if (kind === "measure") return <MeasureWizard />;
  return (
    <>
      <PageHeader
        crumbs={[{ label: "Reconciliations", to: "/reconciliations" }, { label: "New" }]}
        title="New reconciliation"
        description="What do you want to compare?"
      />
      <div className="two">
        <KindChoice
          kind="rows"
          title="Rows of two tables"
          example="Example: an orders table before and after a migration."
        >
          Compares a table with its source, row by row and column by column. Finds missing rows, changed
          values, and different counts and totals. Works with Databricks and SQL Server tables; for Power
          BI, use a measure check.
        </KindChoice>
        <KindChoice
          kind="measure"
          title="Measure check (consumption layer)"
          example="Example: Sales Amount by month × region."
        >
          Compares what a Power BI semantic model reports with Databricks, or with another model. Use it
          together with a row check: it catches differences in the reports, not in single rows.
        </KindChoice>
      </div>
    </>
  );
}

function KindChoice(props: { kind: string; title: string; example: string; children: ReactNode }) {
  return (
    <a className="panel choice" href={`#/new?kind=${props.kind}`}>
      <h2>
        {props.title} <Icon name="chevron" />
      </h2>
      <p>{props.children}</p>
      <p className="hint">{props.example}</p>
    </a>
  );
}

// ---------- step 1: tables ----------

interface StepProps {
  form: Form;
  update: (p: Partial<Form>) => void;
  /** The user pressed Next with something missing: say what, next to each field. */
  tried: boolean;
  validation: Validation;
}

function TablesStep({ form, update, tried, validation: v }: StepProps) {
  const same = tableChosen(form.source) && fullName(form.source) === fullName(form.target);
  return (
    <Card>
      <StepTitle title="Tables">Which two tables should match? Only tables you can read are listed.</StepTitle>
      <div className="two">
        <div>
          <TablePicker
            label="Source table"
            help="The table you migrated from."
            side="source"
            missing={tried}
            value={form.source}
            onChange={(t) => update({ source: t })}
          />
          <FieldIssues issues={v.at("source")} />
        </div>
        <div>
          <TablePicker
            label="Target table"
            help="The table that should match it."
            side="target"
            missing={tried}
            value={form.target}
            onChange={(t) => update({ target: t })}
          />
          <FieldIssues issues={v.at("target")} />
          {same && <Problem>Source and target are the same table.</Problem>}
        </div>
      </div>
    </Card>
  );
}

export const asOptions = (items: string[]): Option[] => items.map((x) => ({ value: x, label: x }));

/** One searchable field whose options are loaded from the server. */
export function PickField<T>(props: {
  label: string;
  load: Load<T>;
  options: (data: T) => Option[];
  value: string;
  /** Name of the chosen value, used until (or unless) the list has it. */
  valueLabel?: string;
  disabled?: boolean;
  /** Shown when there is nothing to choose from. */
  none?: string;
  missing?: boolean;
  onChange: (v: string) => void;
}) {
  const { load } = props;
  const listed = load.state === "ready" ? props.options(load.data) : [];
  const options =
    props.value && !listed.some((o) => o.value === props.value)
      ? [{ value: props.value, label: props.valueLabel || props.value }, ...listed]
      : listed;
  const ready = !props.disabled && load.state === "ready";
  const missing = ready && Boolean(props.missing) && !props.value;
  return (
    <div className={`field${missing ? " has-error" : ""}`}>
      <span>{props.label}</span>
      <SearchPicker
        label={props.label}
        value={props.value || null}
        options={options}
        disabled={props.disabled}
        invalid={missing}
        placeholder={!props.disabled && load.state === "loading" ? "Loading…" : "Search or choose…"}
        onChange={props.onChange}
      />
      {!props.disabled && load.state === "error" && <Problem>{load.message}</Problem>}
      {ready && !options.length ? (
        <span className="hint">{props.none ?? "Nothing here that you can read."}</span>
      ) : (
        missing && <Problem>Choose a {props.label.toLowerCase()}.</Problem>
      )}
    </div>
  );
}

export function TablePicker(props: {
  label: string;
  help: string;
  value: TableSel;
  onChange: (t: TableSel) => void;
  /** Pick a schema, not a table. */
  schemaOnly?: boolean;
  /** Which side this is: shows the system field first. A source can come from a connection
   * the user can use; a target is always a Databricks table (the engine's rule). */
  side?: "source" | "target";
  missing?: boolean;
}) {
  const { value: v, onChange, missing } = props;
  const empty = Promise.resolve({ items: [] as string[] });
  const [cats] = useLoad(api.catalogs, []);
  const source = props.side === "source";
  const [sources] = useLoad(
    () => (source ? api.wizardSources() : Promise.resolve({ items: [] })),
    [source],
  );
  const conns = sources.state === "ready" ? sources.data.items : [];
  const noConns = source && sources.state === "ready" && !conns.length;
  const [access] = useLoad(
    () => (noConns ? api.connectionsAccess() : Promise.resolve({ admin: false })),
    [noConns],
  );
  const admin = access.state === "ready" && access.data.admin;
  const [schemas] = useLoad(() => (v.catalog ? api.schemas(v.catalog) : empty), [v.catalog]);
  const [tables] = useLoad(
    () => (v.catalog && v.schema && !props.schemaOnly ? api.tables(v.catalog, v.schema) : empty),
    [v.catalog, v.schema, props.schemaOnly],
  );
  const items = (d: { items: string[] }) => asOptions(d.items);

  return (
    <fieldset className="picker">
      <legend>{props.label}</legend>
      <p className="hint">{props.help}</p>
      {props.side === "target" && (
        <div className="field">
          <span>Target system</span>
          <SearchPicker
            label={`${props.label}: target system`}
            value=""
            options={[{ value: "", label: "Databricks" }]}
            disabled
            onChange={() => undefined}
          />
          <span className="hint">Targets must be Databricks tables for now.</span>
        </div>
      )}
      {source && (
        <div className="field">
          <span>Source system</span>
          <SearchPicker
            label={`${props.label}: source system`}
            value={v.connection ?? ""}
            options={[
              { value: "", label: "Databricks" },
              ...conns.map((c) => ({ value: c.connection, label: `${c.label}: ${c.connection}` })),
            ]}
            onChange={(name) => {
              const c = conns.find((x) => x.connection === name);
              onChange(
                c
                  ? { catalog: c.catalog, schema: "", table: "", connection: c.connection, system: c.type }
                  : { catalog: "", schema: "", table: "" },
              );
            }}
          />
          {sources.state === "error" && <Problem>{sources.message}</Problem>}
          {noConns && (
            <span className="hint">
              No SQL Server connections available to you. Ask a connection admin
              {admin && (
                <>
                  , or set one up in <Link to="/connections">Connections</Link>
                </>
              )}
              .
            </span>
          )}
        </div>
      )}
      {!v.connection && (
        <PickField
          label="Catalog"
          load={cats}
          options={items}
          value={v.catalog}
          missing={missing}
          onChange={(catalog) => onChange({ catalog, schema: "", table: "" })}
        />
      )}
      <PickField
        label="Schema"
        load={schemas}
        options={items}
        value={v.schema}
        disabled={!v.catalog}
        missing={missing}
        onChange={(schema) => onChange({ ...v, schema, table: "" })}
      />
      {!props.schemaOnly && (
        <PickField
          label="Table"
          load={tables}
          options={items}
          value={v.table}
          disabled={!v.schema}
          missing={missing}
          onChange={(table) => onChange({ ...v, table })}
        />
      )}
    </fieldset>
  );
}

// ---------- step 2: columns ----------

function ColumnsStep(props: StepProps & { suggestion: Suggestion }) {
  const { form, suggestion: s, update, tried, validation: v } = props;
  const [showTransforms, setShowTransforms] = useState(
    form.rows.some((r) => r.sourceTransform || r.targetTransform),
  );
  const setRow = (i: number, patch: Partial<ColRow>) =>
    update({ rows: form.rows.map((r, j) => (j === i ? { ...r, ...patch } : r)) });
  const used = new Set(form.rows.map((r) => r.source?.toLowerCase()).filter(Boolean));
  const free = s.source_columns.filter((c) => !used.has(c.name.toLowerCase()));
  const profile = new Map(s.key_profile?.columns.map((c) => [c.column, c]) ?? []);
  const srcType = new Map(s.source_columns.map((c) => [c.name, c.type]));
  const keys = form.rows.filter((r) => r.key && r.source);

  return (
    <>
      <Card>
        <StepTitle title="Key">
          The key finds the same row on both sides. Pick the column, or columns, that identify one row in both
          tables.
        </StepTitle>
        {s.key_candidates.length > 0 && (
          <div className="chips" role="group" aria-label="Likely key columns">
            {s.key_candidates.map((c) => {
              const p = profile.get(c);
              const on = form.rows.find((r) => r.target === c)?.key;
              return (
                <button
                  key={c}
                  type="button"
                  className={`chip ${on ? "on" : ""}`}
                  aria-pressed={Boolean(on)}
                  onClick={() => {
                    const i = form.rows.findIndex((r) => r.target === c);
                    setRow(i, { key: !on, include: true });
                  }}
                >
                  <span className="mono">{c}</span>
                  {p && p.unique_pct !== null && (
                    <span className={p.unique ? "ok-text" : "hint"}>
                      {" "}
                      {p.unique ? "unique" : `${p.exact ? "" : "~"}${num(p.unique_pct)}% distinct`}
                      {p.nulls ? `, ${num(p.nulls)} empty` : ""}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        )}
        {s.key_profile && (
          <p className="hint">
            Measured on the target ({num(s.key_profile.rows)} rows; ~ means estimated). On the last step you can
            check the key exactly on both sides.
          </p>
        )}
        <p>
          Key:{" "}
          {keys.length ? (
            <strong className="mono">{keys.map((r) => r.target).join(", ")}</strong>
          ) : (
            <span className="hint">none chosen</span>
          )}
        </p>
        {!keys.length &&
          (form.columnCompare ? (
            <>
              {tried && <Problem>{NO_KEY}</Problem>}
              <p className="hint">
                No column identifies a row?{" "}
                <button type="button" className="link" onClick={() => update({ columnCompare: false })}>
                  Compare counts, totals and schema only
                </button>
              </p>
            </>
          ) : (
            <p className="hint">
              Rows won't be compared one by one, so no key is needed.{" "}
              <button type="button" className="link" onClick={() => update({ columnCompare: true })}>
                Compare row by row
              </button>
            </p>
          ))}
        <FieldIssues issues={v.at("key")} />
      </Card>

      <Card
        title="Columns"
        actions={
          <label className="inline-check">
            <input
              type="checkbox"
              checked={showTransforms}
              onChange={(e) => setShowTransforms(e.target.checked)}
            />{" "}
            Show transforms
          </label>
        }
      >
        <p className="hint">
          Columns are matched by name; change a match if it's wrong. Masked columns are stored as one-way hashes,
          so their values stay private while differences can still be counted.
        </p>
        <table className="grid compact pickers">
          <thead>
            <tr>
              <th>Compare</th>
              <th>Key</th>
              <th>Target column</th>
              <th>Source column</th>
              <th>Tolerance (±)</th>
              <th>Mask</th>
            </tr>
          </thead>
          <tbody>
            {form.rows.map((r, i) => (
              <Fragment key={r.target}>
                <ColumnRow
                  row={r}
                  free={free}
                  issues={v.at(`column:${r.target.toLowerCase()}`)}
                  onChange={(p) => setRow(i, p)}
                  onSource={(name) => {
                    const source = name || null;
                    const st = source ? (srcType.get(source) ?? null) : null;
                    setRow(i, {
                      source,
                      source_type: st,
                      match: null,
                      compatible: source ? sameFamily(st ?? "", r.target_type) : null,
                      include: Boolean(source),
                      key: source ? r.key : false,
                    });
                  }}
                />
                {showTransforms && r.source && (
                  <tr className="transform-row">
                    <td colSpan={2} />
                    <td colSpan={4}>
                      <div className="transforms">
                        <Transform
                          label="Source transform"
                          placeholder={`for example trim(${r.source})`}
                          value={r.sourceTransform}
                          issues={v.at(`column:${r.target.toLowerCase()}.source_transform`)}
                          onChange={(sourceTransform) => setRow(i, { sourceTransform })}
                        />
                        <Transform
                          label="Target transform"
                          value={r.targetTransform}
                          issues={v.at(`column:${r.target.toLowerCase()}.target_transform`)}
                          onChange={(targetTransform) => setRow(i, { targetTransform })}
                        />
                      </div>
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
        {free.length > 0 && (
          <p className="hint after-table">Only in the source, not compared: {free.map((c) => c.name).join(", ")}</p>
        )}
      </Card>
    </>
  );
}

function ColumnRow(props: {
  row: ColRow;
  free: { name: string; type: string }[];
  issues: Issue[];
  onChange: (p: Partial<ColRow>) => void;
  onSource: (name: string) => void;
}) {
  const { row: r, onChange } = props;
  const numeric = NUMERIC.test(r.target_type);
  const compared = r.include || r.key;
  const incompatible = r.compatible === false && !r.sourceTransform && !r.targetTransform;
  const tol = r.include && !r.key ? numberProblem(r.absTol) : null;
  return (
    <tr className={!r.source ? "row-muted" : undefined}>
      <td>
        <input
          type="checkbox"
          aria-label={`Compare ${r.target}`}
          checked={compared}
          disabled={!r.source || r.key}
          onChange={(e) => onChange({ include: e.target.checked })}
        />
      </td>
      <td>
        <input
          type="checkbox"
          aria-label={`${r.target} is a key column`}
          checked={r.key}
          disabled={!r.source}
          onChange={(e) => onChange({ key: e.target.checked, include: true })}
        />
      </td>
      <td>
        <span className="mono">{r.target}</span>
        <div className="hint">{r.target_type}</div>
      </td>
      <td className="pick-cell">
        <SearchPicker
          mono
          label={`Source column for ${r.target}`}
          value={r.source ?? ""}
          invalid={incompatible && compared}
          options={[
            { value: "", label: "Not in source" },
            ...(r.source ? [{ value: r.source, label: r.source, hint: r.source_type ?? "" }] : []),
            ...props.free.map((c) => ({ value: c.name, label: c.name, hint: c.type })),
          ]}
          onChange={props.onSource}
        />
        {r.source && (
          <div className="hint">
            {r.source_type}
            {r.match === "similar" && " · matched by similar name, please check"}
            {incompatible && !compared && " · different kind of value, left out"}
          </div>
        )}
        {r.source && incompatible && compared && (
          <Problem>Different kinds of value. Add a transform or leave the column out.</Problem>
        )}
        <FieldIssues issues={props.issues} />
      </td>
      <td>
        {numeric && r.source ? (
          <>
            <input
              className="narrow-input"
              inputMode="decimal"
              placeholder="0"
              aria-label={`Allowed difference for ${r.target}`}
              aria-invalid={Boolean(tol)}
              value={r.absTol}
              disabled={!r.include || r.key}
              onChange={(e) => onChange({ absTol: e.target.value })}
            />
            {tol && <Problem>{tol}</Problem>}
          </>
        ) : (
          <span className="hint">—</span>
        )}
      </td>
      <td>
        <input
          type="checkbox"
          aria-label={`Mask ${r.target} in stored differences`}
          checked={r.mask}
          disabled={!r.include || !r.source}
          onChange={(e) => onChange({ mask: e.target.checked })}
        />
      </td>
    </tr>
  );
}

function Transform(props: {
  label: string;
  placeholder?: string;
  value: string;
  issues: Issue[];
  onChange: (v: string) => void;
}) {
  return (
    <label className={`field${props.issues.length ? " has-error" : ""}`}>
      <span>{props.label}</span>
      <input
        className="mono"
        placeholder={props.placeholder}
        value={props.value}
        onChange={(e) => props.onChange(e.target.value)}
      />
      <FieldIssues issues={props.issues} />
    </label>
  );
}

function family(t: string): string {
  const x = t.toLowerCase();
  if (NUMERIC.test(x)) return "number";
  if (/^(string|varchar|char)/.test(x)) return "text";
  if (/^(date|timestamp)/.test(x)) return "time";
  return x;
}
const sameFamily = (a: string, b: string) => family(a) === family(b);

// ---------- step 3: checks ----------

function ChecksStep({ form, update, tried, validation: v, onGo }: StepProps & { onGo: (i: number) => void }) {
  const compared = form.rows.filter((r) => r.source && (r.include || r.key)).map((r) => r.target);
  const setAgg = (i: number, patch: Partial<Aggregate>) =>
    update({ aggregates: form.aggregates.map((a, j) => (j === i ? { ...a, ...patch } : a)) });
  const noKey = form.columnCompare && !form.rows.some((r) => r.key && r.source);
  const capProblem = form.fullDetail ? null : numberProblem(form.sampleCap);

  return (
    <>
      <Card>
        <StepTitle title="Checks">What should every run compare?</StepTitle>
        <Check
          label="Row counts"
          hint="The number of rows on each side."
          checked={form.rowCount}
          onChange={(x) => update({ rowCount: x })}
        />
        <Check
          label="Schema"
          hint="Columns that exist on only one side, and type differences."
          checked={form.schema}
          onChange={(x) => update({ schema: x })}
        />
        <Check
          label="Row-by-row comparison"
          hint="Matches rows by key and compares every selected column. Finds missing rows and changed values."
          checked={form.columnCompare}
          onChange={(x) => update({ columnCompare: x })}
        />
        {noKey && (
          <p className="indent">
            <Problem>This needs a key column.</Problem>{" "}
            <button type="button" className="link" onClick={() => onGo(1)}>
              Choose a key
            </button>
          </p>
        )}
        {form.columnCompare && (
          <div className="indent">
            <Check
              label="Ignore upper and lower case"
              checked={form.ignoreCase}
              onChange={(x) => update({ ignoreCase: x })}
            />
            <Check
              label="Ignore leading and trailing spaces"
              checked={form.ignoreSpaces}
              onChange={(x) => update({ ignoreSpaces: x })}
            />
            <Check
              label="Keep every difference"
              hint="Stores all differing rows instead of a sample. Slower on large tables."
              checked={form.fullDetail}
              onChange={(x) => update({ fullDetail: x })}
            />
          </div>
        )}
        <FieldIssues issues={v.at("checks")} />
      </Card>

      <Card title="Totals by group">
        <p className="hint">Sums, counts or ranges, for the whole table or per group. Example: amount by region.</p>
        {form.aggregates.map((a, i) => (
          <div key={i}>
            <div className="agg">
              <select
                aria-label="Function"
                value={a.function}
                onChange={(e) => setAgg(i, { function: e.target.value as Aggregate["function"] })}
              >
                {["sum", "count", "min", "max", "avg"].map((f) => (
                  <option key={f}>{f}</option>
                ))}
              </select>
              <span>of</span>
              <div className="agg-pick">
                <SearchPicker
                  mono
                  label="Column"
                  placeholder="Column…"
                  value={a.column || null}
                  invalid={tried && !a.column}
                  options={asOptions(a.column && !compared.includes(a.column) ? [a.column, ...compared] : compared)}
                  onChange={(column) => setAgg(i, { column })}
                />
              </div>
              <span>by</span>
              <div className="agg-pick">
                <SearchPicker
                  mono
                  label="Group by"
                  value={a.groupBy}
                  options={[
                    { value: "", label: "whole table" },
                    ...(a.groupBy && !compared.includes(a.groupBy) ? asOptions([a.groupBy]) : []),
                    ...asOptions(compared),
                  ]}
                  onChange={(groupBy) => setAgg(i, { groupBy })}
                />
              </div>
              <Button
                size="small"
                aria-label={`Remove total ${i + 1}`}
                onClick={() => update({ aggregates: form.aggregates.filter((_, j) => j !== i) })}
              >
                Remove
              </Button>
            </div>
            {tried && !a.column && <Problem>Choose a column, or remove this total.</Problem>}
          </div>
        ))}
        <Button
          size="small"
          onClick={() => update({ aggregates: [...form.aggregates, { function: "sum", column: "", groupBy: "" }] })}
        >
          Add a total
        </Button>
      </Card>

      <Card title="Which rows">
        <p className="hint">
          Optional. A SQL condition on that table's columns, for example{" "}
          <span className="mono">order_date &gt;= '2026-01-01'</span>.
        </p>
        <div className="two">
          <Transform
            label="Source rows where"
            value={form.sourceFilter}
            issues={v.at("source_filter")}
            onChange={(sourceFilter) => update({ sourceFilter })}
          />
          <Transform
            label="Target rows where"
            value={form.targetFilter}
            issues={v.at("target_filter")}
            onChange={(targetFilter) => update({ targetFilter })}
          />
        </div>
      </Card>

      <Card title="When does a run fail?">
        <p className="hint">Differences you accept, as a percentage of rows. 0 means any difference fails.</p>
        <div className="three">
          <Pct
            label="Row count difference"
            value={form.maxRowCountDiffPct}
            onChange={(x) => update({ maxRowCountDiffPct: x })}
          />
          <Pct label="Missing rows" value={form.maxMissingPct} onChange={(x) => update({ maxMissingPct: x })} />
          <Pct
            label="Rows with different values"
            value={form.maxMismatchPct}
            onChange={(x) => update({ maxMismatchPct: x })}
          />
        </div>
        <details className="advanced" open={capProblem ? true : undefined}>
          <summary>Advanced</summary>
          <label className={`field narrow${capProblem ? " has-error" : ""}`}>
            <span>Differences stored per type (sample size)</span>
            <input
              inputMode="numeric"
              value={form.sampleCap}
              disabled={form.fullDetail}
              onChange={(e) => update({ sampleCap: e.target.value })}
            />
            {capProblem && <Problem>{capProblem}</Problem>}
          </label>
        </details>
      </Card>
    </>
  );
}

function Check(props: { label: string; hint?: string; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <label className="check">
      <input type="checkbox" checked={props.checked} onChange={(e) => props.onChange(e.target.checked)} />
      <span>
        {props.label}
        {props.hint && <span className="hint block">{props.hint}</span>}
      </span>
    </label>
  );
}

function Pct(props: { label: string; value: string; onChange: (v: string) => void }) {
  const problem = numberProblem(props.value, 100);
  return (
    <label className={`field${problem ? " has-error" : ""}`}>
      <span>{props.label}</span>
      <span className="suffix">
        <input
          inputMode="decimal"
          value={props.value}
          aria-invalid={Boolean(problem)}
          onChange={(e) => props.onChange(e.target.value)}
        />
        %
      </span>
      {problem && <Problem>{problem}</Problem>}
    </label>
  );
}

// ---------- step 4: review ----------

function Summary({ form, onEdit }: { form: Form; onEdit: (step: number) => (() => void) | undefined }) {
  const names = (rows: ColRow[]) => rows.map((r) => r.target).join(", ");
  const matched = form.rows.filter((r) => r.source);
  const compared = matched.filter((r) => r.include || r.key);
  const left = [...matched.filter((r) => !r.include && !r.key).map((r) => r.target), ...keptExclusions(form)];
  const masked = matched.filter((r) => r.include && r.mask);
  const tolerant = compared.filter((r) => r.include && (Number(r.absTol) > 0 || Number(r.relTol) > 0));
  const renamed = compared.filter((r) => r.source!.toLowerCase() !== r.target.toLowerCase());
  const transformed = compared.filter((r) => r.sourceTransform.trim() || r.targetTransform.trim());
  const ignoring = [form.ignoreCase && "case", form.ignoreSpaces && "outer spaces"].filter(Boolean).join(" and ");
  const checks = [
    form.rowCount && "Row counts",
    form.schema && "Schema",
    form.columnCompare && `Row-by-row comparison${ignoring ? `, ignoring ${ignoring}` : ""}`,
    ...form.aggregates
      .filter((a) => a.column)
      .map((a) => `Total: ${a.function} of ${a.column}${a.groupBy ? ` by ${a.groupBy}` : ""}`),
  ].filter(Boolean) as string[];
  return (
    <Card title="Summary">
      <SummaryPart title="Tables" onEdit={onEdit(0)}>
        <div>
          <span className="hint">Source</span> <span className="mono">{fullName(form.source)}</span>
          {form.source.connection && <span className="hint"> through {form.source.connection}</span>}
        </div>
        <div>
          <span className="hint">Target</span> <span className="mono">{fullName(form.target)}</span>
        </div>
      </SummaryPart>
      {form.columnCompare && (
        <SummaryPart title="Key" onEdit={onEdit(1)}>
          <span className="mono">{names(matched.filter((r) => r.key)) || "none"}</span>
        </SummaryPart>
      )}
      <SummaryPart title="Columns" onEdit={onEdit(1)}>
        <div>{num(compared.length)} compared</div>
        {renamed.length > 0 && (
          <div>Different names: {renamed.map((r) => `${r.source} → ${r.target}`).join(", ")}</div>
        )}
        {tolerant.length > 0 && (
          <div>Tolerance: {tolerant.map((r) => `${r.target} ± ${r.absTol.trim() || 0}${Number(r.relTol) > 0 ? ` (relative ${r.relTol})` : ""}`).join(", ")}</div>
        )}
        {transformed.length > 0 && <div>Transformed first: {names(transformed)}</div>}
        {masked.length > 0 && <div>Masked: {names(masked)}</div>}
        {left.length > 0 && <div>Left out: {left.join(", ")}</div>}
      </SummaryPart>
      <SummaryPart title="Checks" onEdit={onEdit(2)}>
        {checks.length ? checks.map((c) => <div key={c}>{c}</div>) : "none"}
      </SummaryPart>
      {(form.sourceFilter.trim() || form.targetFilter.trim()) && (
        <SummaryPart title="Which rows" onEdit={onEdit(2)}>
          {form.sourceFilter.trim() && (
            <div>
              <span className="hint">Source</span> <span className="mono">{form.sourceFilter}</span>
            </div>
          )}
          {form.targetFilter.trim() && (
            <div>
              <span className="hint">Target</span> <span className="mono">{form.targetFilter}</span>
            </div>
          )}
        </SummaryPart>
      )}
      <SummaryPart title="Fails above" onEdit={onEdit(2)}>
        {form.maxRowCountDiffPct || 0}% row count difference, {form.maxMissingPct || 0}% missing rows,{" "}
        {form.maxMismatchPct || 0}% rows with different values
      </SummaryPart>
    </Card>
  );
}
