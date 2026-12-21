// The results of one run: the verdict first, then the checks, the differences, the downloads
// and the evidence. Row checks and measure checks share the page.

import { useState, type ReactNode } from "react";
import {
  api,
  evidenceUrl,
  exportUrl,
  type CheckRow,
  type DifferenceFilter,
  type MeasureInfo,
  type RunDetail,
} from "./api";
import { RowDifferences, isFiltered } from "./investigate";
import { ConsumptionNotice, MeasureDifferences, SideFacts, measureCheckLabel, toleranceNote } from "./measure_results";
import { CancelButton, POLL_MS, RunError, useRunNow } from "./pages";
import {
  ACTIVE_STATUSES,
  Breakable,
  Button,
  ButtonLink,
  Card,
  Empty,
  ErrorState,
  Link,
  PageHeader,
  Skeleton,
  StatusBadge,
  VerdictBadge,
  Warnings,
  duration,
  num,
  useInterval,
  useLoad,
  when,
} from "./ui";

const EXPORT_MAX = 100_000;

export function RunPage({ runId }: { runId: string }) {
  const [load, retry, refresh] = useLoad(() => api.run(runId), [runId]);
  const [filter, setFilter] = useState<DifferenceFilter>({});
  const defId = load.state === "ready" ? load.data.definition.definition_id : "";
  const again = useRunNow(defId, () => {
    window.location.hash = `#/definitions/${defId}`;
  });
  const active =
    load.state === "ready" && (load.data.run.active || ACTIVE_STATUSES.has(load.data.run.status));
  useInterval(() => refresh(false), POLL_MS, active);

  if (load.state === "loading")
    return (
      <>
        <PageHeader crumbs={[{ label: "Reconciliations", to: "/" }, { label: `Run ${runId}` }]} title="Run results" />
        <Card>
          <Skeleton lines={3} />
        </Card>
        <Card>
          <Skeleton lines={8} />
        </Card>
      </>
    );
  if (load.state === "error")
    return load.status === 404 ? (
      <Empty title="Run not found" action={<Link to="/">Back to the list</Link>}>
        It doesn't exist, or you can't read the tables it compares.
      </Empty>
    ) : (
      <ErrorState message={load.message} status={load.status} retry={retry} />
    );

  const { run, definition: d, checks, differences, warnings, measure } = load.data;
  const passed = run.status === "PASSED" || run.status === "PASSED_WITH_LIMITS";
  const id = String(run.run_id);
  const views = { runId: id, differences, filter, setFilter };

  return (
    <>
      <PageHeader
        crumbs={[
          { label: "Reconciliations", to: "/" },
          { label: d.name, to: `/definitions/${d.definition_id}` },
          { label: `Run ${id}` },
        ]}
        title={d.name}
        description={
          <>
            Run {id} · {when(run.started_at)} ·{" "}
            {active ? "still running" : `took ${duration(run.started_at, run.ended_at)}`}
            {run.version !== null && ` · version ${run.version}`}
            {run.trigger === "schedule"
              ? " · started by the schedule"
              : run.requested_by
                ? ` · started by ${run.requested_by}`
                : ""}
          </>
        }
        actions={
          <>
            {run.active && <CancelButton runId={id} onDone={() => refresh()} />}
            {!active && !passed && (
              <Button
                disabled={again.busy}
                onClick={() => again.start(run.version ?? undefined)}
                title={`Runs version ${run.version} again`}
              >
                {again.busy ? "Checking…" : "Run again"}
              </Button>
            )}
          </>
        }
      />
      <RunError error={again.error} />
      <Warnings items={warnings} />
      <VerdictBanner detail={load.data} active={active} />
      {measure && <ConsumptionNotice m={measure} />}

      {checks.length > 0 && (
        <>
          <Tiles detail={load.data} />
          <Checks checks={checks} measure={measure} />
        </>
      )}

      {active ? null : differences.groups.length === 0 ? (
        <Card title="Differences">
          <p className="sub">{noDifferences(run.status, checks, measure)}</p>
        </Card>
      ) : measure ? (
        <MeasureDifferences {...views} m={measure} />
      ) : (
        <RowDifferences {...views} />
      )}
      {!active && (
        <Downloads
          runId={id}
          filter={filter}
          differences={differences.groups.length > 0}
          evidence={Boolean(run.evidence && typeof run.evidence === "object")}
        />
      )}
      <EvidencePanel detail={load.data} />
    </>
  );
}

// ---------- the verdict ----------

/** A reason as the runner stored it, without the verdict's words and with readable times. */
const reason = (text: string) =>
  text
    .replace(/^couldn't compare:\s*/i, "")
    .replace(/(\d{4}-\d\d-\d\d)T(\d\d:\d\d)(:\d\d)?(\.\d+)?(Z|\+00:00)/g, "$1 $2 UTC");

/** The limits of the checks, once each; "at least N" stays with its check. */
function limitsOf(checks: CheckRow[]): string[] {
  const parts = checks
    .filter((c) => c.verdict !== "NOT_COMPARED" && c.verdict_note)
    .flatMap((c) => c.verdict_note!.split("; "))
    .map((p) => (p.startsWith("count is at least") ? "detail is a sample" : p));
  return [...new Set(parts)];
}

const reasonsOf = (checks: CheckRow[]) => [
  ...new Set(
    checks
      .filter((c) => c.verdict === "NOT_COMPARED")
      .map((c) => reason(c.verdict_note || noteText(c) || "no reason was recorded")),
  ),
];

function headline(status: string, checks: CheckRow[], active: boolean): string {
  const count = (v: string) => checks.filter((c) => c.verdict === v).length;
  if (active) return "This run is still going. The page updates by itself.";
  switch (status) {
    case "PASSED":
      return checks.length === 1 ? "The check passed." : `All ${num(checks.length)} checks passed.`;
    case "PASSED_WITH_LIMITS":
      return "Everything is within the allowed differences, but the comparison had limits.";
    case "FAILED": {
      const stopped = count("NOT_COMPARED");
      return (
        `${num(count("FAILED"))} of ${num(checks.length)} checks failed.` +
        (stopped ? ` ${num(stopped)} couldn't be compared.` : "")
      );
    }
    case "NOT_COMPARED":
      return "The comparison stopped before it could give an answer.";
    case "ERROR":
      return "The run stopped with an error, so there is no verdict.";
    case "CANCELED":
      return "The run was cancelled, so there is no verdict.";
    default:
      return "";
  }
}

function VerdictBanner({ detail, active }: { detail: RunDetail; active: boolean }) {
  const { run, checks } = detail;
  const reasons = reasonsOf(checks);
  const limits = limitsOf(checks);
  return (
    <section className={`verdict verdict-${active ? "active" : run.status.toLowerCase()}`} aria-label="Verdict">
      <div className="verdict-head" role="status">
        <StatusBadge status={run.status} size="lg" />
        <strong>{headline(run.status, checks, active)}</strong>
      </div>
      <dl>
        {reasons.length > 0 && <Line label={run.status === "NOT_COMPARED" ? "Reason" : "Couldn't compare"}>{reasons.join("; ")}</Line>}
        {limits.length > 0 && <Line label="Limits">{limits.join("; ")}</Line>}
        {run.error_message && (
          <Line label="Error">
            <span className="mono small">{run.error_message}</span>
          </Line>
        )}
        {run.compared && <Line label="What was compared">{run.compared}</Line>}
      </dl>
    </section>
  );
}

function Line({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

// ---------- tiles ----------

function Tiles({ detail: { run, checks, measure } }: { detail: RunDetail }) {
  const failed = checks.filter((c) => c.verdict === "FAILED").length;
  const found = (name: string) => checks.find((c) => c.check_name === name)?.observed ?? 0;
  const compared = checks.find((c) => c.check_name === "rows_mismatched");
  const common = compared && detailsOf(compared).common_rows;
  const changed = found("rows_mismatched");
  const onlySource = found("missing_in_target");
  const onlyTarget = found("missing_in_source") + found("unmatched_in_model");
  const total = changed + onlySource + onlyTarget;
  const rows = measure ? "Grid rows" : "Rows";
  const parts = [
    changed > 0 && `${num(changed)} changed`,
    onlySource > 0 && `${num(onlySource)} only in the source`,
    onlyTarget > 0 && `${num(onlyTarget)} only in the target`,
  ].filter(Boolean);
  const version = (v: number | null) => (v === null ? undefined : `Delta version ${v}`);
  return (
    <section className="tiles" aria-label="Summary">
      <Tile label="Checks failed" value={`${num(failed)} of ${num(checks.length)}`} bad={failed > 0} />
      <Tile
        label={`${rows} with differences`}
        value={compared ? num(total) : "—"}
        hint={compared ? parts.join(", ") || "none" : "not compared"}
        bad={compared?.verdict === "FAILED" && total > 0}
      />
      <Tile
        label={`${rows} compared`}
        value={typeof common === "number" ? num(common) : "—"}
        hint={compared ? "found on both sides" : "not compared"}
      />
      <Tile
        label={`${rows} in the source`}
        value={num(run.source_rows)}
        hint={measure?.source ?? version(run.source_version)}
      />
      <Tile
        label={`${rows} in the target`}
        value={num(run.target_rows)}
        hint={measure?.target ?? version(run.target_version)}
      />
    </section>
  );
}

function Tile(props: { label: string; value: string; hint?: string; bad?: boolean }) {
  return (
    <div className={`tile${props.bad ? " bad" : ""}`}>
      <div className="tile-label">{props.label}</div>
      <div className="tile-value">{props.value}</div>
      {props.hint && <div className="hint"><Breakable text={props.hint} /></div>}
    </div>
  );
}

// ---------- checks ----------

const CHECK_LABELS: Record<string, string> = {
  row_count: "Row count",
  schema: "Schema",
  duplicate_keys_source: "Duplicate keys in the source",
  duplicate_keys_target: "Duplicate keys in the target",
  missing_in_target: "Rows missing in the target",
  missing_in_source: "Rows missing in the source",
  rows_mismatched: "Rows with different values",
  row_hash: "Row hash",
  column_compare: "Row-by-row comparison",
  measure_compare: "Measure comparison",
};

function checkLabel(name: string) {
  if (CHECK_LABELS[name]) return CHECK_LABELS[name];
  if (name.startsWith("column:")) return `Column ${name.slice(7)}`;
  if (name.startsWith("aggregate:")) return `Total: ${name.slice(10).replace(/^(\w+)\((.*?)\)/, "$1 of $2")}`;
  return name;
}

function detailsOf(c: CheckRow): Record<string, unknown> {
  return c.details && typeof c.details === "object" ? (c.details as Record<string, unknown>) : {};
}

function observedText(c: CheckRow) {
  if (c.observed === null) return "—";
  if (c.unit === "pct") return `${num(c.observed)}% difference`;
  const unit = c.observed === 1 ? c.unit?.replace(/s$/, "") : c.unit;
  const pct = detailsOf(c).pct;
  const share = c.unit === "rows" && typeof pct === "number" && c.observed ? ` (${num(pct)}%)` : "";
  return `${num(c.observed)} ${unit ?? ""}${share}`;
}

function limitText(c: CheckRow) {
  if (c.limit_value === null) return "—";
  // Row-based checks compare a percentage against the limit.
  const pct = c.unit === "pct" || c.unit === "rows" ? "%" : "";
  return c.limit_value ? `up to ${num(c.limit_value)}${pct}` : "none";
}

function noteText(c: CheckRow): string {
  const d = detailsOf(c);
  if (typeof d.skipped === "string") return d.skipped;
  if (c.check_name === "schema") {
    const list = (label: string, names?: string[]) => (names?.length ? [`${label}: ${names.join(", ")}`] : []);
    const types = d.type_mismatches as { column: string }[] | undefined;
    return [
      ...list("only in the source", d.only_in_source as string[] | undefined),
      ...list("only in the target", d.only_in_target as string[] | undefined),
      ...list("type differs", types?.map((x) => x.column)),
    ].join("; ");
  }
  if (c.check_name === "row_count")
    return `source ${num(d.source_rows as number)}, target ${num(d.target_rows as number)}`;
  return "";
}

/** The reason or limits; the details of the check when there is more to say. */
function notes(c: CheckRow, measure: MeasureInfo | null): string {
  if (c.verdict === "NOT_COMPARED") return reason(c.verdict_note || noteText(c));
  return [c.verdict_note, noteText(c), measure && toleranceNote(c.check_name, measure)].filter(Boolean).join("; ");
}

function Checks({ checks, measure }: { checks: CheckRow[]; measure: MeasureInfo | null }) {
  return (
    <Card title={measure ? "Measure checks" : "Checks"}>
      <table className="grid compact checks">
        <thead>
          <tr>
            <th>Check</th>
            <th>Verdict</th>
            <th>Found</th>
            <th>Allowed</th>
            <th>Notes</th>
          </tr>
        </thead>
        <tbody>
          {checks.map((c) => (
            <tr key={c.check_name} className={c.verdict === "FAILED" ? "row-bad" : undefined}>
              <td>{(measure && measureCheckLabel(c.check_name, measure)) || checkLabel(c.check_name)}</td>
              <td>
                <VerdictBadge verdict={c.verdict} />
              </td>
              <td className="tabular">{observedText(c)}</td>
              <td className="tabular">{limitText(c)}</td>
              <td className="small">{notes(c, measure)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}

function noDifferences(status: string, checks: CheckRow[], measure: MeasureInfo | null): string {
  if (status === "ERROR" || status === "CANCELED") return "The run didn't finish, so no differences were stored.";
  if (checks.some((c) => c.verdict === "NOT_COMPARED"))
    return `The ${measure ? "measures" : "rows"} weren't compared, so there are no differences to show.`;
  if (measure) return "Every cell of the grid matched.";
  return checks.some((c) => c.check_name === "rows_mismatched")
    ? "Every compared row matched."
    : "This check doesn't compare row by row, so no single rows are stored.";
}

// ---------- downloads and evidence ----------

function Downloads(props: { runId: string; filter: DifferenceFilter; differences: boolean; evidence: boolean }) {
  const { runId, filter, differences, evidence } = props;
  if (!differences && !evidence) return null;
  return (
    <Card title="Downloads">
      <div className="actions downloads">
        {differences && (
          <ButtonLink href={exportUrl(runId, {})} download>
            All differences (CSV)
          </ButtonLink>
        )}
        {differences && isFiltered(filter) && (
          <ButtonLink href={exportUrl(runId, filter)} download>
            Filtered differences (CSV)
          </ButtonLink>
        )}
        {evidence && (
          <ButtonLink href={evidenceUrl(runId)} download>
            Evidence (CSV)
          </ButtonLink>
        )}
      </div>
      <p className="hint">
        {differences && `Differences: up to ${num(EXPORT_MAX)} stored rows, with the values as you see them here. `}
        {evidence && "Evidence: how each side was read."}
      </p>
    </Card>
  );
}

/** How each side was read, the engine and the settings; closed until someone needs it. */
function EvidencePanel({ detail: { run, measure } }: { detail: RunDetail }) {
  const ev = run.evidence && typeof run.evidence === "object" ? run.evidence : null;
  const side = (title: string, table: string, version: number | null, rows: number | null) => (
    <div className="evidence-side">
      <h3>{title}</h3>
      <dl className="facts compact">
        <Line label="Table">
          <span className="mono">{table}</span>
        </Line>
        <Line label="Delta version read">{version ?? "—"}</Line>
        <Line label="Rows read">{num(rows)}</Line>
      </dl>
    </div>
  );
  return (
    <details className="panel evidence">
      <summary>
        <h2>Evidence</h2>
        <span className="hint">How each side was read and compared, and the settings of this run</span>
      </summary>
      {ev && (
        <p>
          The job ran as <span className="mono">{ev.run_as ?? "—"}</span>. Both sides were read in place; nothing was
          copied.
        </p>
      )}
      <div className="two">
        {ev && measure ? (
          <>
            {ev.source && <SideFacts title={`Source: ${measure.source}`} e={ev.source} />}
            {ev.target && <SideFacts title={`Target: ${measure.target}`} e={ev.target} />}
          </>
        ) : (
          <>
            {side("Source", run.source_table, run.source_version, run.source_rows)}
            {side("Target", run.target_table, run.target_version, run.target_rows)}
          </>
        )}
      </div>
      <h3>How it was compared</h3>
      <ul className="plain">
        {run.engine && (
          <li>
            Engine: <span className="mono">{[run.engine, run.engine_ref].filter(Boolean).join(", ")}</span>
          </li>
        )}
        {[...(run.routing_reasons ?? []), ...(run.warnings ?? [])].map((r) => (
          <li key={r}>{r}</li>
        ))}
      </ul>
      <details className="query">
        <summary>Settings used by this run (JSON)</summary>
        <pre>{JSON.stringify(run.config, null, 2)}</pre>
      </details>
    </details>
  );
}
