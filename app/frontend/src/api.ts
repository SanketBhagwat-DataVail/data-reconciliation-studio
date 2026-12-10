export type RunStatus = "RUNNING" | "PASSED" | "FAILED" | "ERROR" | string;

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
  version: number;
}

export interface Definition {
  definition_id: string;
  name: string;
  description: string;
  created_by: string;
  created_at: string;
  version: number;
  version_created_at: string;
  config_version_id: string;
  source_table: string;
  source_system: string;
  target_table: string;
  engine: string;
  join_keys: string[];
}

export interface DefinitionListItem extends Definition {
  run_count: number;
  latest_run: RunRow | null;
}

export interface CheckRow {
  check_name: string;
  passed: boolean | null;
  observed: number | null;
  limit_value: number | null;
  unit: string | null;
  details: unknown;
}

export interface MismatchCount {
  mismatch_type: string;
  column_name: string | null;
  rows: number;
  sampled: boolean;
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
  };
  definition: Definition;
  checks: CheckRow[];
  stored_mismatches: MismatchCount[];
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
  key_profile: KeyProfile | null;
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
}

export interface VersionRow {
  config_version_id: string;
  version: number;
  config_hash: string;
  created_by: string;
  created_at: string;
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
      detail = (body as { detail?: string }).detail ?? detail;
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

export const api = {
  me: () => get<{ user: string }>("/api/me"),
  definitions: () =>
    get<{ definitions: DefinitionListItem[]; warnings: string[] }>("/api/definitions"),
  definition: (id: string) =>
    get<{
      definition: Definition & { config: Record<string, unknown> };
      versions: VersionRow[];
      runs: RunRow[];
      warnings: string[];
    }>(`/api/definitions/${encodeURIComponent(id)}`),
  run: (runId: string) => get<RunDetail>(`/api/runs/${encodeURIComponent(runId)}`),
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
