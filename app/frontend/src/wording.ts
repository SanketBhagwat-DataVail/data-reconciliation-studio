// How results read in plain words. Shared by the run page, the overview, the issues list
// and the report, so the same finding is always said the same way.

import type { CheckRow, MeasureInfo, MigrationItem } from "./api";
import { toleranceNote } from "./measure_results";
import { num } from "./ui";

/** A reason as the runner stored it, without the verdict's words and with readable times. */
export const reason = (text: string) =>
  text
    .replace(/^couldn't compare:\s*/i, "")
    .replace(/(\d{4}-\d\d-\d\d)T(\d\d:\d\d)(:\d\d)?(\.\d+)?(Z|\+00:00)/g, "$1 $2 UTC");

/** A limit as the checks record it, in words for people. */
export const limitWords = (text: string) =>
  text.replace(/detail is a sample/g, "only a sample of the differing rows was saved");

/** The limits of the checks, once each; "at least N" stays with its check. */
export function limitsOf(checks: CheckRow[]): string[] {
  const parts = checks
    .filter((c) => c.verdict !== "NOT_COMPARED" && c.verdict_note)
    .flatMap((c) => c.verdict_note!.split("; "))
    .map((p) => (p.startsWith("count is at least") ? "detail is a sample" : p));
  return [...new Set(parts)].map(limitWords);
}

export const reasonsOf = (checks: CheckRow[]) => [
  ...new Set(
    checks
      .filter((c) => c.verdict === "NOT_COMPARED")
      .map((c) => reason(c.verdict_note || noteText(c) || "no reason was recorded")),
  ),
];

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

export function checkLabel(name: string) {
  if (CHECK_LABELS[name]) return CHECK_LABELS[name];
  if (name.startsWith("column:")) return `Column ${name.slice(7)}`;
  if (name.startsWith("aggregate:")) return `Total: ${name.slice(10).replace(/^(\w+)\((.*?)\)/, "$1 of $2")}`;
  return name;
}

export function detailsOf(c: CheckRow): Record<string, unknown> {
  return c.details && typeof c.details === "object" ? (c.details as Record<string, unknown>) : {};
}

export function observedText(c: CheckRow) {
  if (c.observed === null) return "—";
  if (c.unit === "pct") return `${num(c.observed)}% difference`;
  const unit = c.observed === 1 ? c.unit?.replace(/s$/, "") : c.unit;
  const pct = detailsOf(c).pct;
  const share = c.unit === "rows" && typeof pct === "number" && c.observed ? ` (${num(pct)}%)` : "";
  return `${num(c.observed)} ${unit ?? ""}${share}`;
}

export function limitText(c: CheckRow) {
  if (c.limit_value === null) return "—";
  // Row-based checks compare a percentage against the limit.
  const pct = c.unit === "pct" || c.unit === "rows" ? "%" : "";
  return c.limit_value ? `up to ${num(c.limit_value)}${pct}` : "none";
}

export function noteText(c: CheckRow): string {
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
export function notes(c: CheckRow, measure: MeasureInfo | null): string {
  if (c.verdict === "NOT_COMPARED") return reason(c.verdict_note || noteText(c));
  return [c.verdict_note && limitWords(c.verdict_note), noteText(c), measure && toleranceNote(c.check_name, measure)].filter(Boolean).join("; ");
}

/** What a set of checks found, one plain sentence per finding, the most serious first. */
export function findings(checks: CheckRow[]): string[] {
  const bad = checks.filter((c) => c.verdict === "FAILED");
  const get = (name: string) => bad.find((c) => c.check_name === name);
  const rows = (n: number) => `${num(n)} ${n === 1 ? "row" : "rows"}`;
  const pct = (c: CheckRow) => {
    const p = detailsOf(c).pct;
    return typeof p === "number" && p > 0 ? ` (${p < 0.01 ? "less than 0.01" : num(Math.round(p * 100) / 100)}%)` : "";
  };
  const out: string[] = [];
  const lost = get("missing_in_target");
  const extra = get("missing_in_source");
  const changed = get("rows_mismatched");
  const columns = bad.filter((c) => /^(column|measure):/.test(c.check_name)).map((c) => c.check_name.split(":")[1]);
  if (lost?.observed) out.push(`${rows(lost.observed)} from the source ${lost.observed === 1 ? "is" : "are"} missing in the target${pct(lost)}.`);
  if (extra?.observed) out.push(`${rows(extra.observed)} in the target ${extra.observed === 1 ? "doesn't" : "don't"} exist in the source${pct(extra)}.`);
  if (changed?.observed)
    out.push(
      `${rows(changed.observed)} ${changed.observed === 1 ? "has" : "have"} different values${pct(changed)}` +
        `${columns.length ? `, in ${columns.slice(0, 4).join(", ")}${columns.length > 4 ? ` and ${columns.length - 4} more` : ""}` : ""}.`,
    );
  const count = get("row_count");
  // The missing rows already explain a different row count.
  if (count && !lost && !extra) out.push(`The row counts differ: ${noteText(count)}.`);
  const said = new Set(["missing_in_target", "missing_in_source", "rows_mismatched", "row_count"]);
  for (const c of bad) {
    if (said.has(c.check_name) || /^(column|measure):/.test(c.check_name)) continue;
    const what = c.check_name === "schema" ? `The columns differ: ${noteText(c)}` : `${checkLabel(c.check_name)}: ${observedText(c)}`;
    out.push(`${what}.`);
  }
  for (const why of reasonsOf(checks)) out.push(`Couldn't compare: ${why}.`);
  return out;
}

/** Why a table in a migration needs attention. */
export function itemFindings(i: MigrationItem): string[] {
  if (i.last_run?.status === "ERROR") return ["The run stopped with an error, so there is no result."];
  return findings(i.issues);
}

/** A match rate that only says 100% when every row matched. */
export function matchPct(p: number): string {
  if (p >= 100) return "100%";
  return `${(Math.floor(p * 100) / 100).toFixed(2)}%`;
}
