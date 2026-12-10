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
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function get<T>(path: string): Promise<T> {
  const res = await fetch(path, { headers: { Accept: "application/json" } });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, detail);
  }
  return res.json() as Promise<T>;
}

export const api = {
  me: () => get<{ user: string }>("/api/me"),
  definitions: () =>
    get<{ definitions: DefinitionListItem[]; warnings: string[] }>("/api/definitions"),
  definition: (id: string) =>
    get<{ definition: Definition & { config: unknown }; runs: RunRow[]; warnings: string[] }>(
      `/api/definitions/${encodeURIComponent(id)}`,
    ),
  run: (runId: string) => get<RunDetail>(`/api/runs/${encodeURIComponent(runId)}`),
};
