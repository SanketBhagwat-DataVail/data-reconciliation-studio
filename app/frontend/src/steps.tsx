// What the two wizards (rows, measures) share: stepper, footer, validation shown next to
// the fields, and the review page's building blocks. Look and flow only; each wizard
// keeps its own form and config.

import { useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError, api, type Issue, type ValidationReport } from "./api";
import { Button, Card, Icon, Notice, Spinner } from "./ui";

// ---------- stepper and footer ----------

export function Stepper({
  steps,
  current,
  reached,
  attention = [],
  locked = () => false,
  onGo,
}: {
  steps: string[];
  current: number;
  /** The furthest step visited so far; steps up to it can be opened directly. */
  reached: number;
  /** Steps with a problem to fix. */
  attention?: number[];
  locked?: (step: number) => boolean;
  onGo: (step: number) => void;
}) {
  return (
    <nav aria-label="Steps">
      <ol className="stepper">
        {steps.map((label, i) => {
          const bad = attention.includes(i) && i !== current;
          const done = i < reached && i !== current && !bad;
          return (
            <li key={label} className={i === current ? "current" : bad ? "attention" : done ? "done" : ""}>
              <button
                type="button"
                disabled={i > reached || locked(i)}
                aria-current={i === current ? "step" : undefined}
                onClick={() => onGo(i)}
              >
                <span className="step-n">
                  {bad ? <Icon name="notCompared" /> : done ? <Icon name="check" /> : i + 1}
                </span>
                {label}
                {bad && <span className="sr-only"> (needs attention)</span>}
                {done && <span className="sr-only"> (done)</span>}
              </button>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

/** Back, Next and Save: stays at the bottom of the window. */
export function StepFooter({ children, hint }: { children: ReactNode; hint?: ReactNode }) {
  return (
    <div className="step-footer">
      <span className="step-footer-hint" role="status">
        {hint}
      </span>
      {children}
    </div>
  );
}

/** Start each step at its top, with the keyboard focus on its title. */
export function useStepFocus(step: number) {
  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    window.scrollTo(0, 0);
    document.getElementById("step-title")?.focus({ preventScroll: true });
  }, [step]);
}

export function StepTitle({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="step-title">
      <h2 id="step-title" tabIndex={-1}>
        {title}
      </h2>
      {children && <p className="sub">{children}</p>}
    </div>
  );
}

// ---------- validation ----------

type Config = Record<string, unknown>;

/** Where an issue belongs: the step, a slot (one field or row), and the config values it
 * was about. An issue is shown next to its field until those values change. */
export interface Place {
  step: number;
  slot: string;
  value: unknown;
}
export type Locate = (field: string | null, config: Config) => Place | null;

export interface Validation {
  report: ValidationReport | null;
  /** The report is about the config as it is now. */
  fresh: boolean;
  checking: boolean;
  deepDone: boolean;
  /** Issues of one slot, still about the current values. */
  at: (slot: string) => Issue[];
  /** Steps with an error that hasn't been worked on yet. */
  stepsWithErrors: number[];
  check: (deep?: boolean) => void;
  setReport: (r: ValidationReport) => void;
}

/** Validate on the server while `active` (the review step), after a pause in typing. */
export function useValidation(
  config: Config,
  definitionId: string | undefined,
  active: boolean,
  locate: Locate,
): Validation {
  const key = JSON.stringify(config);
  const [result, setResult] = useState<{
    report: ValidationReport;
    config: Config;
    key: string;
    deep: boolean;
  } | null>(null);
  const [checking, setChecking] = useState(false);
  const seq = useRef(0);

  async function check(deep = false) {
    const mine = ++seq.current;
    setChecking(true);
    let report: ValidationReport;
    try {
      report = await api.validate(config, deep, definitionId);
    } catch (e) {
      report = {
        valid: false,
        issues: [{ severity: "error", message: (e as Error).message, field: null }],
        routing: null,
        config: null,
      };
    }
    // A newer check, or leaving the step, makes this answer out of date.
    if (mine !== seq.current) return;
    setResult({ report, config, key, deep });
    setChecking(false);
  }

  useEffect(() => {
    if (!active) return;
    const t = setTimeout(() => check(), 400);
    return () => {
      clearTimeout(t);
      seq.current++;
      setChecking(false);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, active]);

  const placed = (result?.report.issues ?? []).flatMap((issue) => {
    const was = locate(issue.field, result!.config);
    if (!was) return [];
    const now = locate(issue.field, config);
    const same = now && JSON.stringify(now.value) === JSON.stringify(was.value);
    return same ? [{ issue, ...was }] : [];
  });
  return {
    report: result?.report ?? null,
    fresh: result?.key === key,
    checking,
    deepDone: Boolean(result?.deep),
    at: (slot) => placed.filter((p) => p.slot === slot).map((p) => p.issue),
    stepsWithErrors: [...new Set(placed.filter((p) => p.issue.severity === "error").map((p) => p.step))],
    check,
    setReport: (report) => setResult({ report, config, key, deep: false }),
  };
}

export function useSave(config: Config, definitionId: string | undefined, validation: Validation) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function save() {
    setSaving(true);
    setError(null);
    try {
      const r = await api.save(config, definitionId);
      if (r.schedule_warning) sessionStorage.setItem("recon.notice", r.schedule_warning);
      window.location.hash = `#/definitions/${r.definition_id}?saved=${r.created ? r.version : 0}`;
    } catch (e) {
      const body = e instanceof ApiError ? (e.body as ValidationReport | null) : null;
      if (body?.issues) validation.setReport({ ...body, valid: false });
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }
  return { saving, error, save };
}

const SEVERITY = {
  error: { label: "Error", tone: "bad", icon: "failed" },
  warning: { label: "Warning", tone: "warn", icon: "notCompared" },
  info: { label: "Note", tone: "muted", icon: "info" },
} as const;

/** Issues under the field they are about. */
export function FieldIssues({ issues }: { issues: Issue[] }) {
  return issues.map((i, n) => (
    <span key={n} className={`field-issue ${SEVERITY[i.severity].tone}`} role={i.severity === "error" ? "alert" : undefined}>
      <Icon name={SEVERITY[i.severity].icon} /> {i.message}
    </span>
  ));
}

/** A problem found in the form itself, under its field. */
export function Problem({ children }: { children: ReactNode }) {
  return (
    <span className="field-issue bad" role="alert">
      <Icon name="failed" /> {children}
    </span>
  );
}

export function IssueList({ issues, action }: { issues: Issue[]; action?: (i: Issue) => ReactNode }) {
  if (!issues.length)
    return (
      <p className="ok-text">
        <Icon name="passed" /> No problems found.
      </p>
    );
  const order = { error: 0, warning: 1, info: 2 };
  return (
    <ul className="issues">
      {[...issues]
        .sort((a, b) => order[a.severity] - order[b.severity])
        .map((i, n) => (
          <li key={n} className={`issue ${i.severity}`}>
            <span className={`badge ${SEVERITY[i.severity].tone}`}>
              <Icon name={SEVERITY[i.severity].icon} /> {SEVERITY[i.severity].label}
            </span>
            <span className="issue-text">
              {i.field && !["source", "target", "name"].includes(i.field) && !i.message.startsWith(`${i.field}:`) && (
                <span className="mono small">{i.field}: </span>
              )}
              {i.message}
            </span>
            {action?.(i)}
          </li>
        ))}
    </ul>
  );
}

/** Text of a number field that isn't a number the config accepts; empty means the default. */
export function numberProblem(text: string, max?: number): string | null {
  const t = text.trim();
  if (!t) return null;
  const n = Number(t);
  if (!isFinite(n)) return "Enter a number, for example 0.5.";
  if (n < 0) return "Enter 0 or more.";
  if (max !== undefined && n > max) return `Enter ${max} or less.`;
  return null;
}

/** Rules for a new check's name, checked while typing. */
export function nameProblem(name: string): string | null {
  const n = name.trim();
  if (!n) return "Give the check a name.";
  if (/^[0-9]/.test(n)) return "Start with a letter or an underscore.";
  if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(n)) return "Use only letters, digits and underscores.";
  return null;
}

// ---------- review ----------

/** One part of the summary, with a way back to the step that sets it. */
export function SummaryPart({
  title,
  onEdit,
  children,
}: {
  title: string;
  onEdit?: () => void;
  children: ReactNode;
}) {
  return (
    <div className="summary-part">
      <h3>{title}</h3>
      <div className="summary-body">{children}</div>
      {onEdit && (
        <Button variant="quiet" size="small" onClick={onEdit} aria-label={`Change ${title.toLowerCase()}`}>
          Change
        </Button>
      )}
    </div>
  );
}

export function NameCard({
  name,
  description,
  fixed,
  issues,
  onChange,
}: {
  name: string;
  description: string;
  /** An existing check keeps its name. */
  fixed: boolean;
  issues: Issue[];
  onChange: (p: { name?: string; description?: string }) => void;
}) {
  const problem = fixed ? null : nameProblem(name);
  return (
    <Card title="Name">
      <div className="two">
        <label className={`field${problem || issues.length ? " has-error" : ""}`}>
          <span>Name</span>
          <input
            className="mono"
            value={name}
            disabled={fixed}
            aria-invalid={Boolean(problem || issues.length)}
            onChange={(e) => onChange({ name: e.target.value })}
          />
          {problem ? (
            <Problem>{problem}</Problem>
          ) : issues.length ? (
            <FieldIssues issues={issues} />
          ) : (
            <span className="hint">
              {fixed ? "The name of an existing check can't change." : "Letters, digits and underscores. Can't be changed later."}
            </span>
          )}
        </label>
        <label className="field">
          <span>Description (optional)</span>
          <input value={description} onChange={(e) => onChange({ description: e.target.value })} />
        </label>
      </div>
    </Card>
  );
}

export function ReviewChecks({
  validation: v,
  config,
  locate,
  steps,
  canGo,
  onGo,
  hint,
  saveError,
  children,
}: {
  validation: Validation;
  config: Config;
  locate: Locate;
  steps: string[];
  canGo: (step: number) => boolean;
  onGo: (step: number) => void;
  hint?: ReactNode;
  saveError: string | null;
  children?: ReactNode;
}) {
  const here = steps.length - 1;
  return (
    <>
      <Card title="Checks before saving">
        {hint && <p className="hint">{hint}</p>}
        {(v.checking || !v.report) && (
          <p className="hint" role="status">
            <Spinner /> Checking both sides…
          </p>
        )}
        {v.report && (
          <div className={v.checking || !v.fresh ? "is-loading" : undefined}>
            <IssueList
              issues={v.report.issues}
              action={(i) => {
                const step = i.severity === "info" ? undefined : locate(i.field, config)?.step;
                return (
                  step !== undefined &&
                  step !== here &&
                  canGo(step) && (
                    <Button variant="quiet" size="small" onClick={() => onGo(step)}>
                      Go to {steps[step]}
                    </Button>
                  )
                );
              }}
            />
          </div>
        )}
        {children}
        {saveError && (
          <Notice tone="error" title="The check wasn't saved.">
            {saveError}
          </Notice>
        )}
      </Card>
      <details className="config">
        <summary>Technical details</summary>
        {v.report?.routing && <p className="hint">Compared with: {v.report.routing.reasons.join("; ")}</p>}
        <pre>{JSON.stringify(v.report?.config ?? config, null, 2)}</pre>
      </details>
    </>
  );
}
