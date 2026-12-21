import { useEffect, useMemo, useState } from "react";
import { ApiError, api, type Issue, type Suggestion, type ValidationReport } from "./api";
import {
  emptyForm,
  fromConfig,
  fullName,
  rowsFromSuggestion,
  tableChosen,
  toConfig,
  type Aggregate,
  type ColRow,
  type Form,
  type TableSel,
} from "./form";
import { MeasureWizard } from "./measure";
import { ErrorState, Loading, PageHeader, num, useLoad } from "./ui";

const STEPS = ["Tables", "Columns and keys", "Checks", "Review and save"];
const NUMERIC = /^(tinyint|smallint|int|integer|bigint|decimal|numeric|float|double|real)/i;

function RowWizard({ definitionId }: { definitionId?: string }) {
  const editing = Boolean(definitionId);
  const [form, setForm] = useState<Form>(emptyForm);
  const [suggestion, setSuggestion] = useState<Suggestion | null>(null);
  const [suggestedFor, setSuggestedFor] = useState("");
  const [step, setStep] = useState(0);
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
      } catch (e) {
        setError((e as Error).message);
      } finally {
        setBusy(null);
      }
    })();
  }, [definitionId]);

  const update = (patch: Partial<Form>) => setForm((f) => ({ ...f, ...patch }));
  const pair = `${fullName(form.source)}|${fullName(form.target)}`;

  async function loadColumns() {
    setError(null);
    if (suggestion && suggestedFor === pair) return setStep(1);
    setBusy("Reading both tables and profiling likely keys");
    try {
      const s = await api.suggest({
        source_table: fullName(form.source),
        target_table: fullName(form.target),
        target_filter: form.targetFilter || null,
      });
      setSuggestion(s);
      setSuggestedFor(pair);
      update({
        rows: rowsFromSuggestion(s),
        name: form.name || (editing ? form.name : form.target.table),
      });
      setStep(1);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  const keys = form.rows.filter((r) => r.key && r.source);
  const canNext = [
    tableChosen(form.source) && tableChosen(form.target),
    !form.columnCompare || keys.length > 0,
    true,
    true,
  ][step];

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
                { label: "Rows of two tables" },
              ]
        }
        title={editing ? `Edit ${form.name}` : "New reconciliation"}
        description={
          editing
            ? "Saving creates a new version. Earlier versions and their runs stay as they are."
            : "Pick two tables, confirm how their columns line up, choose the checks, then save."
        }
      />

      <ol className="stepper">
        {STEPS.map((label, i) => (
          <li key={label} className={i === step ? "current" : i < step ? "done" : ""}>
            <button
              className="linkish"
              disabled={i > step || (editing && i === 0) || busy !== null}
              onClick={() => setStep(i)}
            >
              <span className="step-n">{i + 1}</span> {label}
            </button>
          </li>
        ))}
      </ol>

      {error && <ErrorState message={error} />}
      {busy && <Loading label={busy} />}

      {!busy && step === 0 && (
        <section className="panel">
          <div className="two">
            <TablePicker
              label="Source table"
              help="The table you migrated from."
              connections
              value={form.source}
              onChange={(t) => update({ source: t })}
            />
            <TablePicker
              label="Target table"
              help="The table that should match it."
              value={form.target}
              onChange={(t) => update({ target: t })}
            />
          </div>
          {pair && fullName(form.source) === fullName(form.target) && tableChosen(form.source) && (
            <p className="field-error">Source and target are the same table.</p>
          )}
        </section>
      )}

      {!busy && step === 1 && suggestion && (
        <ColumnsStep form={form} suggestion={suggestion} update={update} />
      )}
      {!busy && step === 2 && <ChecksStep form={form} update={update} />}
      {!busy && step === 3 && (
        <ReviewStep form={form} update={update} definitionId={definitionId} />
      )}

      {!busy && (
        <div className="actions">
          {step > (editing ? 1 : 0) && (
            <button className="btn" onClick={() => setStep(step - 1)}>
              Back
            </button>
          )}
          {step < 3 && (
            <button
              className="btn primary"
              disabled={!canNext}
              onClick={() => (step === 0 ? loadColumns() : setStep(step + 1))}
            >
              Next
            </button>
          )}
          {step === 1 && !canNext && (
            <span className="hint">Choose at least one key column, or turn off the column comparison in Checks.</span>
          )}
        </div>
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
        crumbs={[{ label: "Reconciliations", to: "/" }, { label: "New" }]}
        title="New reconciliation"
        description="What do you want to compare?"
      />
      <div className="two">
        <a className="panel choice" href="#/new?kind=rows">
          <h2>Rows of two tables</h2>
          <p className="hint">
            A migrated table against its source, row by row and column by column: missing rows,
            changed values, counts and totals.
          </p>
        </a>
        <a className="panel choice" href="#/new?kind=measure">
          <h2>Measure check (consumption layer)</h2>
          <p className="hint">
            A Power BI semantic model's measures against Databricks, or against another model, at a
            grain such as month × region. Measure checks complement row checks: they catch
            differences in what the reports show.
          </p>
        </a>
      </div>
    </>
  );
}

// ---------- step 1: tables ----------

export function TablePicker(props: {
  label: string;
  help: string;
  value: TableSel;
  onChange: (t: TableSel) => void;
  /** Also offer the connections the user can use (source side). */
  connections?: boolean;
}) {
  const { value: v, onChange } = props;
  const empty = Promise.resolve({ items: [] as string[] });
  const [cats] = useLoad(api.catalogs, []);
  const [sources] = useLoad(
    () => (props.connections ? api.wizardSources() : Promise.resolve({ items: [] })),
    [props.connections],
  );
  const conns = sources.state === "ready" ? sources.data.items : [];
  const [schemas] = useLoad(() => (v.catalog ? api.schemas(v.catalog) : empty), [v.catalog]);
  const [tables] = useLoad(
    () => (v.catalog && v.schema ? api.tables(v.catalog, v.schema) : empty),
    [v.catalog, v.schema],
  );
  const opts = (l: typeof cats) => (l.state === "ready" ? l.data.items : []);
  const status = (l: typeof cats) =>
    l.state === "loading" ? "Loading…" : l.state === "error" ? `Error: ${l.message}` : null;

  return (
    <fieldset className="picker">
      <legend>{props.label}</legend>
      <p className="hint">{props.help} Only tables you can read are listed.</p>
      {conns.length > 0 && (
        <label className="field">
          <span>From</span>
          <select
            value={v.connection ?? ""}
            onChange={(e) => {
              const c = conns.find((x) => x.connection === e.target.value);
              onChange(
                c
                  ? { catalog: c.catalog, schema: "", table: "", connection: c.connection, system: c.type }
                  : { catalog: "", schema: "", table: "" },
              );
            }}
          >
            <option value="">Databricks</option>
            {conns.map((c) => (
              <option key={c.connection} value={c.connection}>
                {c.connection} ({c.label})
              </option>
            ))}
          </select>
        </label>
      )}
      {!v.connection && (
        <Select
          label="Catalog"
          value={v.catalog}
          options={opts(cats)}
          status={status(cats)}
          onChange={(catalog) => onChange({ catalog, schema: "", table: "" })}
        />
      )}
      <Select
        label="Schema"
        value={v.schema}
        options={opts(schemas)}
        status={v.catalog ? status(schemas) : null}
        disabled={!v.catalog}
        onChange={(schema) => onChange({ ...v, schema, table: "" })}
      />
      <Select
        label="Table"
        value={v.table}
        options={opts(tables)}
        status={v.schema ? status(tables) : null}
        disabled={!v.schema}
        onChange={(table) => onChange({ ...v, table })}
      />
    </fieldset>
  );
}

export function Select(props: {
  label: string;
  value: string;
  options: string[];
  status?: string | null;
  disabled?: boolean;
  onChange: (v: string) => void;
}) {
  return (
    <label className="field">
      <span>{props.label}</span>
      <select
        value={props.value}
        disabled={props.disabled}
        onChange={(e) => props.onChange(e.target.value)}
      >
        <option value="">{props.status ?? "Choose…"}</option>
        {props.options.map((o) => (
          <option key={o}>{o}</option>
        ))}
      </select>
    </label>
  );
}

// ---------- step 2: columns ----------

function ColumnsStep(props: {
  form: Form;
  suggestion: Suggestion;
  update: (p: Partial<Form>) => void;
}) {
  const { form, suggestion: s, update } = props;
  const [showTransforms, setShowTransforms] = useState(
    form.rows.some((r) => r.sourceTransform || r.targetTransform),
  );
  const setRow = (i: number, patch: Partial<ColRow>) =>
    update({ rows: form.rows.map((r, j) => (j === i ? { ...r, ...patch } : r)) });
  const used = new Set(form.rows.map((r) => r.source?.toLowerCase()).filter(Boolean));
  const free = s.source_columns.filter((c) => !used.has(c.name.toLowerCase()));
  const profile = new Map(s.key_profile?.columns.map((c) => [c.column, c]) ?? []);
  const srcType = new Map(s.source_columns.map((c) => [c.name, c.type]));

  return (
    <section className="panel">
      <h2 className="first">Key</h2>
      <p className="sub">
        The key identifies the same row on both sides. Pick the column (or columns) that is unique
        in both tables.
      </p>
      {s.key_candidates.length > 0 && (
        <div className="chips">
          {s.key_candidates.map((c) => {
            const p = profile.get(c);
            const on = form.rows.find((r) => r.target === c)?.key;
            return (
              <button
                key={c}
                className={`chip ${on ? "on" : ""}`}
                onClick={() => {
                  const i = form.rows.findIndex((r) => r.target === c);
                  setRow(i, { key: !on, include: true });
                }}
              >
                <span className="mono">{c}</span>
                {p && p.unique_pct !== null && (
                  <span className={p.unique ? "ok-text" : "hint"}>
                    {" "}
                    {p.unique
                      ? "unique"
                      : `${p.exact ? "" : "~"}${num(p.unique_pct)}% distinct`}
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
          Measured on the target ({num(s.key_profile.rows)} rows; ~ means estimated). The review
          step checks the chosen key exactly on both sides.
        </p>
      )}

      <h2>
        Columns{" "}
        <label className="inline-check">
          <input
            type="checkbox"
            checked={showTransforms}
            onChange={(e) => setShowTransforms(e.target.checked)}
          />{" "}
          Show transforms
        </label>
      </h2>
      <table className="grid compact">
        <thead>
          <tr>
            <th>Compare</th>
            <th>Key</th>
            <th>Target column</th>
            <th>Source column</th>
            <th>Tolerance (±)</th>
            <th>Mask</th>
            {showTransforms && <th>Source transform</th>}
            {showTransforms && <th>Target transform</th>}
          </tr>
        </thead>
        <tbody>
          {form.rows.map((r, i) => {
            const numeric = NUMERIC.test(r.target_type);
            const incompatible = r.compatible === false && !r.sourceTransform && !r.targetTransform;
            return (
              <tr key={r.target} className={!r.source ? "row-muted" : undefined}>
                <td>
                  <input
                    type="checkbox"
                    aria-label={`Compare ${r.target}`}
                    checked={r.include || r.key}
                    disabled={!r.source || r.key}
                    onChange={(e) => setRow(i, { include: e.target.checked })}
                  />
                </td>
                <td>
                  <input
                    type="checkbox"
                    aria-label={`${r.target} is a key column`}
                    checked={r.key}
                    disabled={!r.source}
                    onChange={(e) => setRow(i, { key: e.target.checked, include: true })}
                  />
                </td>
                <td>
                  <span className="mono">{r.target}</span>
                  <div className="hint">{r.target_type}</div>
                </td>
                <td>
                  <select
                    value={r.source ?? ""}
                    aria-label={`Source column for ${r.target}`}
                    onChange={(e) => {
                      const source = e.target.value || null;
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
                  >
                    <option value="">Not in source</option>
                    {r.source && <option value={r.source}>{r.source}</option>}
                    {free.map((c) => (
                      <option key={c.name} value={c.name}>
                        {c.name}
                      </option>
                    ))}
                  </select>
                  {r.source && (
                    <div className={incompatible ? "field-error" : "hint"}>
                      {r.source_type}
                      {incompatible && " — different kind of value; add a transform or leave it out"}
                      {r.match === "similar" && " · matched by similar name"}
                    </div>
                  )}
                </td>
                <td>
                  {numeric && r.source ? (
                    <input
                      className="narrow-input"
                      inputMode="decimal"
                      placeholder="0"
                      aria-label={`Allowed difference for ${r.target}`}
                      value={r.absTol}
                      disabled={!r.include || r.key}
                      onChange={(e) => setRow(i, { absTol: e.target.value })}
                    />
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
                    onChange={(e) => setRow(i, { mask: e.target.checked })}
                  />
                </td>
                {showTransforms && (
                  <td>
                    <input
                      className="mono expr"
                      placeholder="e.g. trim(status)"
                      value={r.sourceTransform}
                      disabled={!r.source}
                      onChange={(e) => setRow(i, { sourceTransform: e.target.value })}
                    />
                  </td>
                )}
                {showTransforms && (
                  <td>
                    <input
                      className="mono expr"
                      value={r.targetTransform}
                      disabled={!r.source}
                      onChange={(e) => setRow(i, { targetTransform: e.target.value })}
                    />
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
      {free.length > 0 && (
        <p className="hint">
          Source columns with no target match (not compared): {free.map((c) => c.name).join(", ")}
        </p>
      )}
      <p className="hint">
        Masked columns are stored as one-way hashes in the differences table, so values stay
        private while mismatches can still be counted.
      </p>
    </section>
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

function ChecksStep({ form, update }: { form: Form; update: (p: Partial<Form>) => void }) {
  const compared = form.rows.filter((r) => r.source && (r.include || r.key)).map((r) => r.target);
  const setAgg = (i: number, patch: Partial<Aggregate>) =>
    update({ aggregates: form.aggregates.map((a, j) => (j === i ? { ...a, ...patch } : a)) });

  return (
    <section className="panel">
      <h2 className="first">What to check</h2>
      <Check
        label="Row counts"
        hint="Compare the number of rows on each side."
        checked={form.rowCount}
        onChange={(v) => update({ rowCount: v })}
      />
      <Check
        label="Schema"
        hint="Report columns that exist on only one side, and type differences."
        checked={form.schema}
        onChange={(v) => update({ schema: v })}
      />
      <Check
        label="Row-by-row comparison"
        hint="Match rows by key and compare every selected column. Finds missing rows and changed values."
        checked={form.columnCompare}
        onChange={(v) => update({ columnCompare: v })}
      />
      {form.columnCompare && (
        <div className="indent">
          <Check
            label="Ignore upper/lower case"
            checked={form.ignoreCase}
            onChange={(v) => update({ ignoreCase: v })}
          />
          <Check
            label="Ignore leading and trailing spaces"
            checked={form.ignoreSpaces}
            onChange={(v) => update({ ignoreSpaces: v })}
          />
          <Check
            label="Keep every difference"
            hint="Stores all differing rows instead of a sample. Slower on large tables."
            checked={form.fullDetail}
            onChange={(v) => update({ fullDetail: v })}
          />
        </div>
      )}

      <h2>Totals by group</h2>
      <p className="sub">
        Compare sums, counts or ranges, optionally per group (for example, amount by region).
      </p>
      {form.aggregates.map((a, i) => (
        <div className="agg" key={i}>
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
          <select
            aria-label="Column"
            value={a.column}
            onChange={(e) => setAgg(i, { column: e.target.value })}
          >
            <option value="">column…</option>
            {compared.map((c) => (
              <option key={c}>{c}</option>
            ))}
          </select>
          <span>by</span>
          <select
            aria-label="Group by"
            value={a.groupBy}
            onChange={(e) => setAgg(i, { groupBy: e.target.value })}
          >
            <option value="">whole table</option>
            {a.groupBy.includes(",") && <option>{a.groupBy}</option>}
            {compared.map((c) => (
              <option key={c}>{c}</option>
            ))}
          </select>
          <button
            className="btn small"
            onClick={() => update({ aggregates: form.aggregates.filter((_, j) => j !== i) })}
          >
            Remove
          </button>
        </div>
      ))}
      <button
        className="btn small"
        onClick={() =>
          update({
            aggregates: [...form.aggregates, { function: "sum", column: "", groupBy: "" }],
          })
        }
      >
        Add a total
      </button>

      <h2>Which rows</h2>
      <p className="sub">
        Optional conditions on each table, written as a SQL condition on that table's columns,
        for example <span className="mono">order_date &gt;= '2026-01-01'</span>.
      </p>
      <div className="two">
        <label className="field">
          <span>Source rows where</span>
          <input
            className="mono"
            value={form.sourceFilter}
            onChange={(e) => update({ sourceFilter: e.target.value })}
          />
        </label>
        <label className="field">
          <span>Target rows where</span>
          <input
            className="mono"
            value={form.targetFilter}
            onChange={(e) => update({ targetFilter: e.target.value })}
          />
        </label>
      </div>

      <h2>When does a run fail?</h2>
      <p className="sub">Allowed differences, as a percentage of rows. 0 means any difference fails.</p>
      <div className="three">
        <Pct
          label="Row count difference"
          value={form.maxRowCountDiffPct}
          onChange={(v) => update({ maxRowCountDiffPct: v })}
        />
        <Pct
          label="Missing rows"
          value={form.maxMissingPct}
          onChange={(v) => update({ maxMissingPct: v })}
        />
        <Pct
          label="Rows with different values"
          value={form.maxMismatchPct}
          onChange={(v) => update({ maxMismatchPct: v })}
        />
      </div>

      <details className="advanced">
        <summary>Advanced</summary>
        <div className="two">
          <label className="field">
            <span>Differences stored per type (sample size)</span>
            <input
              inputMode="numeric"
              value={form.sampleCap}
              disabled={form.fullDetail}
              onChange={(e) => update({ sampleCap: e.target.value })}
            />
          </label>
        </div>
      </details>
    </section>
  );
}

function Check(props: {
  label: string;
  hint?: string;
  checked: boolean;
  onChange: (v: boolean) => void;
}) {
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
  return (
    <label className="field">
      <span>{props.label}</span>
      <span className="suffix">
        <input inputMode="decimal" value={props.value} onChange={(e) => props.onChange(e.target.value)} />
        %
      </span>
    </label>
  );
}

// ---------- step 4: review ----------

function ReviewStep(props: {
  form: Form;
  update: (p: Partial<Form>) => void;
  definitionId?: string;
}) {
  const { form, update, definitionId } = props;
  const config = useMemo(() => toConfig(form), [form]);
  const [report, setReport] = useState<ValidationReport | null>(null);
  const [checking, setChecking] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [deepDone, setDeepDone] = useState(false);
  const key = JSON.stringify(config);

  async function check(deep: boolean) {
    setChecking(deep ? "Checking the key against the data" : "Checking the configuration");
    try {
      setReport(await api.validate(config, deep, definitionId));
      setDeepDone(deep);
    } catch (e) {
      setReport({
        valid: false,
        issues: [{ severity: "error", message: (e as Error).message, field: null }],
        routing: null,
        config: null,
      });
    } finally {
      setChecking(null);
    }
  }

  // Re-check (quick) whenever the config changes, debounced while typing the name.
  useEffect(() => {
    const t = setTimeout(() => check(false), 400);
    return () => clearTimeout(t);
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

      <dl className="facts">
        <div>
          <dt>Source</dt>
          <dd className="mono">{fullName(form.source)}</dd>
        </div>
        <div>
          <dt>Target</dt>
          <dd className="mono">{fullName(form.target)}</dd>
        </div>
        <div>
          <dt>Key</dt>
          <dd className="mono">{(config.join_keys as string[]).join(", ") || "none"}</dd>
        </div>
        <div>
          <dt>Compared columns</dt>
          <dd>{form.rows.filter((r) => r.source && (r.include || r.key)).length}</dd>
        </div>
        <div>
          <dt>Engine</dt>
          <dd>{report?.routing?.engine ?? "—"}</dd>
        </div>
      </dl>

      <h2>
        Checks before saving{" "}
        {checking && (
          <span className="hint inline">
            <span className="spinner" aria-hidden /> {checking}…
          </span>
        )}
      </h2>
      {report && <IssueList issues={report.issues} />}
      {report?.routing && (
        <p className="hint">Engine: {report.routing.reasons.join("; ")}</p>
      )}
      {form.columnCompare && (config.join_keys as string[]).length > 0 && (
        <button className="btn" disabled={checking !== null} onClick={() => check(true)}>
          {deepDone ? "Check the key again" : "Check the key against the data"}
        </button>
      )}

      <details className="config">
        <summary>Configuration (JSON)</summary>
        <pre>{JSON.stringify(report?.config ?? config, null, 2)}</pre>
      </details>

      {saveError && <p className="field-error">{saveError}</p>}
      <div className="actions">
        <button
          className="btn primary"
          disabled={saving || checking !== null || !report?.valid}
          onClick={save}
        >
          {saving ? "Saving…" : definitionId ? "Save new version" : "Save reconciliation"}
        </button>
        {report && !report.valid && <span className="hint">Fix the errors above to save.</span>}
      </div>
    </section>
  );
}

const SEVERITY_LABEL = { error: "Error", warning: "Warning", info: "Note" };

export function IssueList({ issues }: { issues: Issue[] }) {
  if (!issues.length) return <p className="ok-text">No problems found.</p>;
  const order = { error: 0, warning: 1, info: 2 };
  return (
    <ul className="issues">
      {[...issues]
        .sort((a, b) => order[a.severity] - order[b.severity])
        .map((i, n) => (
          <li key={n} className={`issue ${i.severity}`}>
            <span className={`badge ${i.severity === "error" ? "bad" : i.severity === "warning" ? "warn" : "muted"}`}>
              {SEVERITY_LABEL[i.severity]}
            </span>{" "}
            {i.field && <span className="mono small">{i.field}: </span>}
            {i.message}
          </li>
        ))}
    </ul>
  );
}
