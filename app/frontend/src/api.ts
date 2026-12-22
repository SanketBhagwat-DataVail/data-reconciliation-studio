export type RunStatus =
  | "QUEUED"
  | "STARTING"
  | "RUNNING"
  | "PASSED"
  | "FAILED"
  | "ERROR"
  | "CANCELED"
  | string;

export interface RunRow {
  run_id: string;
  config_name: string;
  config_version_id: string;
  config_hash: string;
  engine: string | null;
  status: RunStatus;
  error_message: string | null;
  source_rows: number | null;
  target_rows: number | null;
  detail_complete: boolean | null;
  started_at: string | null;
  ended_at: string | null;
  checks_total: number | null;
  checks_failed: number | null;
  definition_id: string;
  version: number | null;
  // Live state from the runner job (M5). Runs without results yet have has_results false.
  has_results: boolean;
  active: boolean;
  requested_by: string | null;
  trigger: "manual" | "schedule" | null;
}

export interface Schedule {
  definition_id: string;
  job_id: number;
  cron: string;
  timezone: string;
  paused: boolean;
  notify: string[];
  version: number;
  created_by: string;
  updated_by: string;
  updated_at: string;
}

export interface Definition {
  definition_id: string;
  /** The identifier; `title` is what people read. */
  name: string;
  title: string;
  migration_id: string | null;
  migration_name: string | null;
  description: string;
  created_by: string;
  created_at: string;
  version: number;
  version_created_at: string;
  config_version_id: string;
  source_table: string;
  source_system: string;
  target_table: string;
  target_system: string;
  /** "measure": a measure check (Power BI); "rows": two tables row by row. */
  kind: "rows" | "measure";
  engine: string;
  join_keys: string[];
}

export interface PowerBIConnection {
  connection: string;
  comment: string;
}

export interface NamedId {
  id: string;
  name: string;
}

export interface ModelColumn {
  name: string;
  type: string | null;
  hidden: boolean;
}

export interface ModelMeasure {
  name: string;
  table: string | null;
  type: string | null;
  hidden: boolean;
  format: string | null;
  /** e.g. "year to date", from the DAX or the name; null for a plain measure. */
  time_intelligence: string | null;
}

export interface ModelMeta {
  tables: { name: string; hidden: boolean; columns: ModelColumn[] }[];
  measures: ModelMeasure[];
}

export interface DefinitionListItem extends Definition {
  run_count: number;
  latest_run: RunRow | null;
  active_runs: number;
  schedule: Schedule | null;
}

// ---------- migrations ----------

export type Bucket = "passed" | "limits" | "not_compared" | "failed" | "not_checked";
export type BucketCounts = Record<Bucket, number>;

/** One table (or measure) in scope of a migration, and its latest result. */
export interface MigrationItem {
  item_id: string;
  title: string;
  area: string;
  source_table: string;
  target_table: string;
  source_system: string | null;
  target_system: string | null;
  definition_id: string | null;
  name: string | null;
  kind: "rows" | "measure";
  join_keys: string[];
  bucket: Bucket;
  /** The settings changed after the last run, so its result no longer counts. */
  outdated: boolean;
  running: boolean;
  scheduled: boolean;
  last_run:
    | (Pick<
        RunRow,
        | "run_id"
        | "status"
        | "started_at"
        | "ended_at"
        | "source_rows"
        | "target_rows"
        | "version"
        | "has_results"
        | "error_message"
      > & { source_version: number | null; target_version: number | null })
    | null;
  /** Null when the rows weren't compared one by one. */
  rows: {
    common: number;
    changed: number;
    only_source: number;
    only_target: number;
    different: number;
    match_pct: number;
  } | null;
  checks_total: number;
  issues: CheckRow[];
  limits: string[];
}

export interface MigrationFields {
  name: string;
  description: string;
  source_label: string;
  target_label: string;
}

export interface Trend {
  unit: "hour" | "day";
  points: ({ at: string } & BucketCounts)[];
}

export interface Migration extends MigrationFields {
  migration_id: string;
  created_by: string;
  created_at: string;
  items: MigrationItem[];
  /** Tables in scope that this user can't read. */
  hidden_items: number;
  summary: {
    total: number;
    counts: BucketCounts;
    validated: number;
    attention: number;
    running: number;
    rows_compared: number;
    rows_different: number;
    last_run_at: string | null;
  };
  trend: Trend;
}

export interface NewItem {
  title: string;
  area: string;
  source_table?: string;
  target_table?: string;
  definition_id?: string | null;
}

/** A run in the activity list, with the reconciliation it belongs to. */
export interface ActivityRun extends RunRow {
  title: string;
  name: string;
  kind: "rows" | "measure";
  migration_id: string | null;
  migration_name: string | null;
}

export interface CheckRow {
  check_name: string;
  passed: boolean | null;
  observed: number | null;
  limit_value: number | null;
  unit: string | null;
  details: unknown;
  /** PASSED | FAILED | NOT_COMPARED | PASSED_WITH_LIMITS */
  verdict: string;
  /** Reason (couldn't compare) or limits, if any. */
  verdict_note: string | null;
}

export interface DifferenceGroup {
  mismatch_type: string;
  column_name: string | null;
  stored: number;
  /** Full count from the checks; null if unknown. */
  total: number | null;
  total_is_lower_bound: boolean;
  pct: number | null;
  /** Every difference of this group is stored (null: unknown). */
  complete: boolean | null;
}

export interface Differences {
  groups: DifferenceGroup[];
  note: string;
  complete: boolean | null;
  masked_columns: string[];
  /** What the column mask shows to users outside the investigators group. */
  hidden_value: string;
  investigators_group: string;
}

export interface DifferenceRow {
  mismatch_type: string;
  column_name: string | null;
  key_json: string | null;
  source_value: string | null;
  target_value: string | null;
  is_sampled: boolean;
  /** Measure checks: target − source and its % of |source|, computed by the app. */
  difference?: number | null;
  difference_pct?: number | null;
}

export interface DifferenceFilter {
  type?: string;
  column?: string;
  key?: string;
}

export function differencesQuery(f: DifferenceFilter, extra: Record<string, number> = {}) {
  const q = new URLSearchParams();
  if (f.type) q.set("type", f.type);
  if (f.column) q.set("column", f.column);
  if (f.key?.trim()) q.set("key", f.key.trim());
  for (const [k, v] of Object.entries(extra)) q.set(k, String(v));
  const s = q.toString();
  return s ? `?${s}` : "";
}

export function exportUrl(runId: string, f: DifferenceFilter) {
  return `/api/runs/${encodeURIComponent(runId)}/differences.csv${differencesQuery(f)}`;
}

export const evidenceUrl = (runId: string) =>
  `/api/runs/${encodeURIComponent(runId)}/evidence.csv`;

/** A measure check's grain and measures (PB5). */
export interface MeasureInfo {
  layer: "consumption";
  source: string;
  target: string;
  dimensions: string[];
  measures: { alias: string; source: string; target: string; abs_tol: number; rel_tol: number }[];
  blank_equals_zero: boolean;
}

export interface Hotspots {
  dimensions: {
    dimension: string;
    values: { value: string | null; cells: number; abs_difference: number | null }[];
  }[];
}

/** How each side was read (runner evidence, PB3). Free-form beyond these fields. */
export interface SideEvidence {
  connector?: string;
  table?: string;
  query?: string;
  queries?: string[];
  connection?: string;
  workspace_id?: string;
  dataset_id?: string;
  service_principal?: string | null;
  model_refresh?: { end_time?: string; refresh_type?: string; later_refresh_failed?: boolean } | null;
  delta_version?: number | null;
  version_at_refresh?: number | null;
  pinned_to_model_refresh?: string | null;
  same_data_as_refresh_via?: string[];
  pages?: number;
  requests?: number;
  rows?: number;
  started_at?: string;
  finished_at?: string;
}

export interface Evidence {
  run_as?: string;
  source?: SideEvidence;
  target?: SideEvidence;
}

export interface RunDetail {
  run: RunRow & {
    routing_reasons: string[] | null;
    warnings: string[] | null;
    source_table: string;
    target_table: string;
    source_version: number | null;
    target_version: number | null;
    engine_ref: string | null;
    config: unknown;
    /** One line: tables, rows, key, filters, Delta versions, read time, engine. */
    compared: string | null;
    evidence: Evidence | string | null;
  };
  definition: Definition;
  measure: MeasureInfo | null;
  checks: CheckRow[];
  differences: Differences;
  warnings: string[];
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public body: unknown = null,
  ) {
    super(message);
  }
}

// ---------- wizard ----------

export interface Column {
  name: string;
  type: string;
}

export interface MappingRow {
  target: string;
  target_type: string;
  source: string | null;
  source_type: string | null;
  match: "name" | "similar" | null;
  compatible: boolean | null;
}

export interface KeyProfile {
  rows: number;
  columns: {
    column: string;
    distinct: number;
    nulls: number;
    exact: boolean;
    unique: boolean;
    unique_pct: number | null;
  }[];
}

export interface Suggestion {
  source_columns: Column[];
  target_columns: Column[];
  mapping: MappingRow[];
  unmatched_source: string[];
  key_candidates: string[];
  /** Two columns that are unique together, when asked for and no single one is. */
  key_pair: string[] | null;
  key_profile: KeyProfile | null;
  /** The name asked for (default: the target table's), or the next one no reconciliation
   * uses, hidden ones included. */
  name: string;
}

export interface Issue {
  severity: "error" | "warning" | "info";
  message: string;
  field: string | null;
}

export interface ValidationReport {
  valid: boolean;
  issues: Issue[];
  routing: { engine: string; reasons: string[] } | null;
  config: Record<string, unknown> | null;
}

export interface SaveResult extends ValidationReport {
  definition_id: string;
  version: number;
  created: boolean;
  schedule_warning?: string | null;
}

export interface VersionRow {
  config_version_id: string;
  version: number;
  config_hash: string;
  created_by: string;
  created_at: string;
}

// ---------- connections (Phase 1b) ----------

export interface ConnectionField {
  key: string;
  label: string;
  kind: "text" | "number" | "guid" | "secret" | "choice" | "boolean";
  required: boolean;
  help: string;
  default?: string;
  choices?: { value: string; label: string }[];
  show_if?: { field: string; equals: string };
}

export interface ConnectionTypeSchema {
  key: string;
  label: string;
  description: string;
  fields: ConnectionField[];
  foreign_catalog: boolean;
  test: string;
  wizard: string;
}

export interface ConnectionView {
  name: string;
  type: string | null;
  type_label: string;
  managed: boolean;
  owner: string | null;
  comment: string | null;
  created_at: number | null;
  updated_at: number | null;
  /** Non-secret values only; secrets are never sent back. */
  values: Record<string, string>;
  archived_at: string | null;
  last_test: { at: string; ok: boolean; message: string } | null;
  catalog?: string | null;
}

export interface ConnectionAccessRow {
  principal: string;
  privileges: { connection: string[]; catalog?: string[] };
  /** Holds every "can compare" privilege. */
  complete: boolean;
  missing: string[];
  owner: boolean;
}

export interface ConnectionAccess {
  owner: string | null;
  catalog: string | null;
  items: ConnectionAccessRow[];
}

/** A connection the user can pick source tables from (its foreign catalog). */
export interface WizardSource {
  connection: string;
  catalog: string;
  type: string;
  label: string;
}

export interface ConnectionTestResult {
  ok: boolean;
  message: string;
  /** What the test got through, in order, e.g. "Host name found". */
  steps: string[];
  seconds: number;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: { Accept: "application/json", "Content-Type": "application/json" },
  });
  if (!res.ok) {
    let detail = res.statusText;
    let body: unknown = null;
    try {
      body = await res.json();
      const d = (body as { detail?: unknown }).detail;
      if (typeof d === "string") detail = d;
      else if (d && typeof d === "object") {
        // Structured errors: { message, issues } (e.g. a run refused by validation).
        detail = (d as { message?: string }).message ?? detail;
        body = d;
      }
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, detail, body);
  }
  return res.json() as Promise<T>;
}

const get = <T,>(path: string) => request<T>(path);
const post = <T,>(path: string, body: unknown) =>
  request<T>(path, { method: "POST", body: JSON.stringify(body) });
const put = <T,>(path: string, body: unknown) =>
  request<T>(path, { method: "PUT", body: JSON.stringify(body) });
const del = <T,>(path: string) => request<T>(path, { method: "DELETE" });
const migPath = (id: string) => `/api/migrations/${encodeURIComponent(id)}`;
const defPath = (id: string) => `/api/definitions/${encodeURIComponent(id)}`;

export interface ScheduleIn {
  cron: string;
  timezone: string;
  paused: boolean;
  notify: string[];
}

export const api = {
  me: () => get<{ user: string }>("/api/me"),
  connectionsAccess: () => get<{ admin: boolean }>("/api/connections/access"),
  connectionTypes: () => get<ConnectionTypeSchema[]>("/api/connection-types"),
  connections: (archived: boolean) =>
    get<{ items: ConnectionView[] }>(`/api/connections${archived ? "?archived=true" : ""}`),
  connection: (name: string) =>
    get<ConnectionView>(`/api/connections/${encodeURIComponent(name)}`),
  createConnection: (body: { type: string; name: string; values: Record<string, unknown> }) =>
    post<ConnectionView>("/api/connections", body),
  updateConnection: (name: string, values: Record<string, unknown>) =>
    put<ConnectionView>(`/api/connections/${encodeURIComponent(name)}`, { values }),
  archiveConnection: (name: string, restore: boolean) =>
    post<ConnectionView>(
      `/api/connections/${encodeURIComponent(name)}/archive${restore ? "?restore=true" : ""}`,
      {},
    ),
  connectionAccess: (name: string) =>
    get<ConnectionAccess>(`/api/connections/${encodeURIComponent(name)}/access`),
  changeConnectionAccess: (name: string, principal: string, grant: boolean) =>
    post<ConnectionAccess>(`/api/connections/${encodeURIComponent(name)}/access`, {
      principal,
      grant,
    }),
  wizardSources: () => get<{ items: WizardSource[] }>("/api/wizard/sources"),
  testConnection: (name: string) =>
    post<ConnectionTestResult>(`/api/connections/${encodeURIComponent(name)}/test`, {}),
  definitions: (archived = false) =>
    get<{ definitions: DefinitionListItem[]; warnings: string[] }>(
      `/api/definitions${archived ? "?archived=true" : ""}`,
    ),
  archiveDefinition: (id: string, restore = false) =>
    post<{ archived: boolean }>(`${defPath(id)}/archive${restore ? "?restore=true" : ""}`, {}),
  activity: () => get<{ runs: ActivityRun[]; warnings: string[] }>("/api/runs"),
  migrations: () => get<{ migrations: Migration[]; warnings: string[] }>("/api/migrations"),
  migration: (id: string) => get<{ migration: Migration; warnings: string[] }>(migPath(id)),
  createMigration: (body: MigrationFields) => post<{ migration_id: string }>("/api/migrations", body),
  updateMigration: (id: string, body: MigrationFields) => put<{ migration_id: string }>(migPath(id), body),
  archiveMigration: (id: string) => post<{ archived: boolean }>(`${migPath(id)}/archive`, {}),
  addItems: (id: string, items: NewItem[]) => post<{ added: number }>(`${migPath(id)}/items`, { items }),
  updateItem: (id: string, item: string, body: { title: string; area: string; definition_id?: string }) =>
    put<{ item_id: string }>(`${migPath(id)}/items/${encodeURIComponent(item)}`, body),
  removeItem: (id: string, item: string) =>
    del<{ removed: boolean }>(`${migPath(id)}/items/${encodeURIComponent(item)}`),
  definition: (id: string) =>
    get<{
      definition: Definition & { config: Record<string, unknown> };
      versions: VersionRow[];
      runs: RunRow[];
      schedule: Schedule | null;
      can_run: boolean;
      warnings: string[];
    }>(defPath(id)),
  runNow: (id: string, body: { version?: number; request_key: string }) =>
    post<{ run_id: string; version: number }>(`${defPath(id)}/runs`, body),
  cancelRun: (runId: string) =>
    post<{ run_id: string }>(`/api/runs/${encodeURIComponent(runId)}/cancel`, {}),
  putSchedule: (id: string, body: ScheduleIn) =>
    put<{ schedule: Schedule; warning?: string | null }>(`${defPath(id)}/schedule`, body),
  deleteSchedule: (id: string) => del<{ schedule: null }>(`${defPath(id)}/schedule`),
  run: (runId: string) => get<RunDetail>(`/api/runs/${encodeURIComponent(runId)}`),
  hotspots: (runId: string, f: DifferenceFilter) =>
    get<Hotspots>(`/api/runs/${encodeURIComponent(runId)}/hotspots${differencesQuery(f)}`),
  differences: (runId: string, f: DifferenceFilter, offset: number, limit: number) =>
    get<{ rows: DifferenceRow[]; total: number | null; offset: number; limit: number }>(
      `/api/runs/${encodeURIComponent(runId)}/differences${differencesQuery(f, { offset, limit })}`,
    ),
  powerbiConnections: () => get<{ items: PowerBIConnection[] }>("/api/powerbi/connections"),
  powerbiWorkspaces: (conn: string) =>
    get<{ items: NamedId[] }>(`/api/powerbi/${encodeURIComponent(conn)}/workspaces`),
  powerbiModels: (conn: string, ws: string) =>
    get<{ items: NamedId[] }>(
      `/api/powerbi/${encodeURIComponent(conn)}/workspaces/${encodeURIComponent(ws)}/models`,
    ),
  powerbiMeta: (conn: string, ws: string, ds: string) =>
    get<ModelMeta>(
      `/api/powerbi/${encodeURIComponent(conn)}/workspaces/${encodeURIComponent(ws)}` +
        `/models/${encodeURIComponent(ds)}/meta`,
    ),
  columns: (table: string) =>
    get<{ items: { name: string; type: string }[] }>(
      `/api/uc/columns?table=${encodeURIComponent(table)}`,
    ),
  catalogs: () => get<{ items: string[] }>("/api/uc/catalogs"),
  schemas: (catalog: string) =>
    get<{ items: string[] }>(`/api/uc/schemas?catalog=${encodeURIComponent(catalog)}`),
  tables: (catalog: string, schema: string) =>
    get<{ items: string[] }>(
      `/api/uc/tables?catalog=${encodeURIComponent(catalog)}&schema=${encodeURIComponent(schema)}`,
    ),
  suggest: (body: {
    source_table: string;
    target_table: string;
    target_filter?: string | null;
    profile?: boolean;
    pairs?: boolean;
    /** The name wanted; the answer's `name` is it or the next free one. */
    name_base?: string;
  }) => post<Suggestion>("/api/wizard/suggest", body),
  validate: (config: unknown, deep: boolean, definitionId?: string) =>
    post<ValidationReport>(
      "/api/wizard/validate" +
        (definitionId ? `?definition_id=${encodeURIComponent(definitionId)}` : ""),
      { config, deep },
    ),
  save: (config: unknown, definitionId?: string) =>
    post<SaveResult>(
      definitionId
        ? `/api/definitions/${encodeURIComponent(definitionId)}/versions`
        : "/api/definitions",
      { config },
    ),
};
