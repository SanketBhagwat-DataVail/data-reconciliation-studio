// Wizard form state <-> ReconConfig JSON. All column references in a config use TARGET
// names; column_mapping says which source column feeds each target column.

import type { MappingRow, Suggestion } from "./api";

export interface TableSel {
  catalog: string;
  schema: string;
  table: string;
  /** Set when the table is read through a connection (its foreign catalog). */
  connection?: string;
  system?: string;
}

export interface ColRow extends MappingRow {
  include: boolean;
  key: boolean;
  mask: boolean;
  absTol: string;
  relTol: string;
  sourceTransform: string;
  targetTransform: string;
}

export interface Aggregate {
  function: "sum" | "count" | "min" | "max" | "avg";
  column: string;
  groupBy: string; // comma-separated target columns
}

export interface Form {
  name: string;
  description: string;
  source: TableSel;
  target: TableSel;
  rows: ColRow[];
  /** Saved exclusions of columns that exist on one side only; the schema check needs them. */
  oneSidedExclusions: string[];
  sourceFilter: string;
  targetFilter: string;
  rowCount: boolean;
  schema: boolean;
  columnCompare: boolean;
  aggregates: Aggregate[];
  ignoreCase: boolean;
  ignoreSpaces: boolean;
  maxMismatchPct: string;
  maxMissingPct: string;
  maxRowCountDiffPct: string;
  engine: "auto" | "lakebridge" | "datacompy";
  fullDetail: boolean;
  sampleCap: string;
}

export const emptyTable: TableSel = { catalog: "", schema: "", table: "" };

export function emptyForm(): Form {
  return {
    name: "",
    description: "",
    source: { ...emptyTable },
    target: { ...emptyTable },
    rows: [],
    oneSidedExclusions: [],
    sourceFilter: "",
    targetFilter: "",
    rowCount: true,
    schema: true,
    columnCompare: true,
    aggregates: [],
    ignoreCase: false,
    ignoreSpaces: false,
    maxMismatchPct: "0",
    maxMissingPct: "0",
    maxRowCountDiffPct: "0",
    engine: "auto",
    fullDetail: false,
    sampleCap: "10000",
  };
}

export const fullName = (t: TableSel) => `${t.catalog}.${t.schema}.${t.table}`;
export const tableChosen = (t: TableSel) => Boolean(t.catalog && t.schema && t.table);

/** Rows from a fresh column suggestion; incompatible columns start excluded. */
export function rowsFromSuggestion(s: Suggestion, keys?: string[]): ColRow[] {
  const best = keys ?? pickKey(s);
  return s.mapping.map((m) => ({
    ...m,
    include: Boolean(m.source) && m.compatible !== false,
    key: best.includes(m.target),
    mask: false,
    absTol: "",
    relTol: "",
    sourceTransform: "",
    targetTransform: "",
  }));
}

/** The first candidate counted exactly as unique with no NULLs, if any. */
function pickKey(s: Suggestion): string[] {
  const unique = s.key_profile?.columns.find((c) => c.unique);
  return unique ? [unique.column] : [];
}

const num = (v: string, fallback = 0) => {
  const n = Number(v);
  return v.trim() === "" || !isFinite(n) ? fallback : n;
};

const ref = (t: TableSel) => ({
  ...(t.connection && { system: t.system, connection: t.connection }),
  catalog: t.catalog,
  schema: t.schema,
  table: t.table,
});

export function toConfig(f: Form): Record<string, unknown> {
  const compared = f.rows.filter((r) => r.source);
  const lower = (x: string | null) => (x ?? "").toLowerCase();
  const config: Record<string, unknown> = {
    name: f.name.trim(),
    description: f.description.trim(),
    source: ref(f.source),
    target: ref(f.target),
    join_keys: f.rows.filter((r) => r.key && r.source).map((r) => r.target),
    column_mapping: compared
      .filter(
        (r) =>
          lower(r.source) !== lower(r.target) || r.sourceTransform.trim() || r.targetTransform.trim(),
      )
      .map((r) => ({
        source: r.source,
        target: r.target,
        ...(r.sourceTransform.trim() && { source_transform: r.sourceTransform.trim() }),
        ...(r.targetTransform.trim() && { target_transform: r.targetTransform.trim() }),
      })),
    exclude_columns: [
      ...compared.filter((r) => !r.include && !r.key).map((r) => r.target),
      ...keptExclusions(f),
    ],
    checks: {
      row_count: f.rowCount,
      schema: f.schema,
      column_compare: f.columnCompare,
      aggregates: f.aggregates
        .filter((a) => a.column)
        .map((a) => ({
          function: a.function,
          columns: [a.column],
          group_by: a.groupBy
            .split(",")
            .map((g) => g.trim())
            .filter(Boolean),
        })),
    },
    options: { ignore_case: f.ignoreCase, ignore_spaces: f.ignoreSpaces },
    tolerances: compared
      .filter((r) => r.include && (num(r.absTol) > 0 || num(r.relTol) > 0))
      .map((r) => ({ column: r.target, abs_tol: num(r.absTol), rel_tol: num(r.relTol) })),
    thresholds: {
      max_mismatch_pct: num(f.maxMismatchPct),
      max_missing_pct: num(f.maxMissingPct),
      max_row_count_diff_pct: num(f.maxRowCountDiffPct),
    },
    masked_columns: compared.filter((r) => r.include && r.mask).map((r) => r.target),
    engine: f.engine,
    mismatch_sample_cap: Math.max(0, Math.round(num(f.sampleCap, 10000))),
    full_detail: f.fullDetail,
  };
  if (f.sourceFilter.trim()) config.source_filter = f.sourceFilter.trim();
  if (f.targetFilter.trim()) config.target_filter = f.targetFilter.trim();
  return config;
}

/** Saved one-sided exclusions that still apply: not since matched to a column. */
export function keptExclusions(f: Form): string[] {
  const used = new Set(f.rows.filter((r) => r.source).flatMap((r) => [r.target.toLowerCase(), r.source!.toLowerCase()]));
  return f.oneSidedExclusions.filter((c) => !used.has(c.toLowerCase()));
}

/* eslint-disable @typescript-eslint/no-explicit-any */
/** Load a saved config into the form, using a fresh suggestion for column details. */
export function fromConfig(c: any, s: Suggestion): Form {
  const f = emptyForm();
  const sel = (t: any): TableSel => ({
    catalog: t.catalog,
    schema: t.schema,
    table: t.table,
    ...(t.connection && { connection: t.connection, system: t.system }),
  });
  const eq = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();
  const has = (list: string[] | undefined, col: string) => (list ?? []).some((x) => eq(x, col));
  const srcType = new Map(s.source_columns.map((x) => [x.name.toLowerCase(), x.type]));

  f.name = c.name ?? "";
  f.description = c.description ?? "";
  f.source = sel(c.source);
  f.target = sel(c.target);
  f.rows = rowsFromSuggestion(s, []).map((r) => {
    const m = (c.column_mapping ?? []).find((x: any) => eq(x.target, r.target));
    const source = m ? (s.source_columns.find((x) => eq(x.name, m.source))?.name ?? null) : r.source;
    const tol = (c.tolerances ?? []).find((t: any) => eq(t.column, r.target));
    const key = has(c.join_keys, r.target);
    return {
      ...r,
      source,
      source_type: source ? (srcType.get(source.toLowerCase()) ?? null) : null,
      include: Boolean(source) && !has(c.exclude_columns, r.target),
      key,
      mask: has(c.masked_columns, r.target),
      absTol: tol?.abs_tol ? String(tol.abs_tol) : "",
      relTol: tol?.rel_tol ? String(tol.rel_tol) : "",
      sourceTransform: m?.source_transform ?? "",
      targetTransform: m?.target_transform ?? "",
    };
  });
  f.oneSidedExclusions = (c.exclude_columns ?? []).filter(
    (x: string) => !f.rows.some((r) => r.source && eq(r.target, x)),
  );
  f.sourceFilter = c.source_filter ?? "";
  f.targetFilter = c.target_filter ?? "";
  f.rowCount = c.checks?.row_count ?? true;
  f.schema = c.checks?.schema ?? true;
  f.columnCompare = c.checks?.column_compare ?? true;
  // One wizard row per aggregated column; same checks as one multi-column aggregate.
  f.aggregates = (c.checks?.aggregates ?? []).flatMap((a: any) =>
    (a.columns ?? []).map((col: string) => ({
      function: a.function,
      column: col,
      groupBy: (a.group_by ?? []).join(", "),
    })),
  );
  f.ignoreCase = Boolean(c.options?.ignore_case);
  f.ignoreSpaces = Boolean(c.options?.ignore_spaces);
  f.maxMismatchPct = String(c.thresholds?.max_mismatch_pct ?? 0);
  f.maxMissingPct = String(c.thresholds?.max_missing_pct ?? 0);
  f.maxRowCountDiffPct = String(c.thresholds?.max_row_count_diff_pct ?? 0);
  // Not a user choice (PLAN §2): kept so an older pinned engine survives an edit unchanged.
  f.engine = c.engine ?? "auto";
  f.fullDetail = Boolean(c.full_detail);
  f.sampleCap = String(c.mismatch_sample_cap ?? 10000);
  return f;
}
