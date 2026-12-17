import { useState } from "react";
import { api, ApiError, type Schedule } from "./api";
import { when } from "./ui";

// ---------- cron <-> simple form ----------

type Freq = "hourly" | "daily" | "weekdays" | "weekly" | "custom";

interface CronForm {
  freq: Freq;
  minute: number;
  hour: number;
  day: string; // MON..SUN
  custom: string;
}

const DAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"];
const DAY_NAMES: Record<string, string> = {
  MON: "Monday",
  TUE: "Tuesday",
  WED: "Wednesday",
  THU: "Thursday",
  FRI: "Friday",
  SAT: "Saturday",
  SUN: "Sunday",
};

export function toCron(f: CronForm): string {
  switch (f.freq) {
    case "hourly":
      return `0 ${f.minute} * * * ?`;
    case "daily":
      return `0 ${f.minute} ${f.hour} * * ?`;
    case "weekdays":
      return `0 ${f.minute} ${f.hour} ? * MON-FRI`;
    case "weekly":
      return `0 ${f.minute} ${f.hour} ? * ${f.day}`;
    default:
      return f.custom.trim();
  }
}

export function fromCron(cron: string): CronForm {
  const base: CronForm = { freq: "custom", minute: 0, hour: 6, day: "MON", custom: cron };
  const p = cron.trim().split(/\s+/);
  if (p.length !== 6 || p[0] !== "0" || !/^\d+$/.test(p[1])) return base;
  const minute = Number(p[1]);
  if (p[2] === "*" && p[3] === "*" && p[4] === "*" && p[5] === "?")
    return { ...base, freq: "hourly", minute };
  if (!/^\d+$/.test(p[2])) return base;
  const hour = Number(p[2]);
  if (p[3] === "*" && p[4] === "*" && p[5] === "?") return { ...base, freq: "daily", minute, hour };
  if (p[3] === "?" && p[4] === "*" && p[5] === "MON-FRI")
    return { ...base, freq: "weekdays", minute, hour };
  if (p[3] === "?" && p[4] === "*" && DAYS.includes(p[5]))
    return { ...base, freq: "weekly", minute, hour, day: p[5] };
  return base;
}

const pad = (n: number) => String(n).padStart(2, "0");

export function describeCron(cron: string, tz: string): string {
  const f = fromCron(cron);
  const at = `${pad(f.hour)}:${pad(f.minute)}`;
  switch (f.freq) {
    case "hourly":
      return `Every hour at :${pad(f.minute)} (${tz})`;
    case "daily":
      return `Every day at ${at} (${tz})`;
    case "weekdays":
      return `Monday to Friday at ${at} (${tz})`;
    case "weekly":
      return `Every ${DAY_NAMES[f.day]} at ${at} (${tz})`;
    default:
      return `Cron ${cron} (${tz})`;
  }
}

function timeZones(): string[] {
  const local = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const all: string[] =
    (Intl as unknown as { supportedValuesOf?: (k: string) => string[] }).supportedValuesOf?.(
      "timeZone",
    ) ?? [];
  return [...new Set(["UTC", local, ...all].filter(Boolean))];
}

// ---------- panel ----------

export function SchedulePanel(props: {
  definitionId: string;
  schedule: Schedule | null;
  latestVersion: number;
  user: string | null;
  onChange: () => void;
}) {
  const { schedule: s } = props;
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Advice from the last save, e.g. too many Power BI requests at one start time (PB6).
  const [warning, setWarning] = useState<string | null>(null);

  async function act(fn: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    setWarning(null);
    try {
      const r = await fn();
      setWarning((r as { warning?: string | null } | null)?.warning ?? null);
      setEditing(false);
      props.onChange();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  if (editing)
    return (
      <ScheduleForm
        initial={s}
        user={props.user}
        busy={busy}
        error={error}
        onCancel={() => {
          setEditing(false);
          setError(null);
        }}
        onSave={(body) => act(() => api.putSchedule(props.definitionId, body))}
      />
    );

  if (!s)
    return (
      <div className="panel">
        <p>
          Not scheduled. A schedule runs the latest version automatically and emails the people you
          choose when a run fails a check or stops with an error.
        </p>
        <button className="btn" onClick={() => setEditing(true)}>
          Set a schedule
        </button>
      </div>
    );

  return (
    <div className="panel">
      <dl className="facts compact">
        <div>
          <dt>When</dt>
          <dd>
            {describeCron(s.cron, s.timezone)}{" "}
            {s.paused && <span className="badge warn">Paused</span>}
          </dd>
        </div>
        <div>
          <dt>Runs</dt>
          <dd>
            v{s.version}
            {s.version !== props.latestVersion && (
              <span className="hint inline">
                {" "}
                (not the latest; save the schedule again to use v{props.latestVersion})
              </span>
            )}
          </dd>
        </div>
        <div>
          <dt>Emails on failure</dt>
          <dd>{s.notify.join(", ")}</dd>
        </div>
        <div>
          <dt>Last changed</dt>
          <dd>
            {when(s.updated_at)} by {s.updated_by}
          </dd>
        </div>
      </dl>
      {warning && (
        <p className="notice warn-notice" role="status">
          {warning}
        </p>
      )}
      {error && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
      <div className="actions">
        <button className="btn" disabled={busy} onClick={() => setEditing(true)}>
          Change
        </button>
        <button
          className="btn"
          disabled={busy}
          onClick={() =>
            act(() =>
              api.putSchedule(props.definitionId, {
                cron: s.cron,
                timezone: s.timezone,
                notify: s.notify,
                paused: !s.paused,
              }),
            )
          }
        >
          {s.paused ? "Resume" : "Pause"}
        </button>
        <button
          className="btn"
          disabled={busy}
          onClick={() => {
            if (window.confirm("Remove this schedule? Past runs stay in the history."))
              act(() => api.deleteSchedule(props.definitionId));
          }}
        >
          Remove
        </button>
      </div>
    </div>
  );
}

function ScheduleForm(props: {
  initial: Schedule | null;
  user: string | null;
  busy: boolean;
  error: string | null;
  onCancel: () => void;
  onSave: (body: { cron: string; timezone: string; paused: boolean; notify: string[] }) => void;
}) {
  const init = props.initial;
  const [f, setF] = useState<CronForm>(
    init ? fromCron(init.cron) : { freq: "daily", minute: 0, hour: 6, day: "MON", custom: "" },
  );
  const [tz, setTz] = useState(init?.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone);
  const [notify, setNotify] = useState((init?.notify ?? (props.user ? [props.user] : [])).join(", "));
  const zones = timeZones();
  const set = (patch: Partial<CronForm>) => setF({ ...f, ...patch });
  const cron = toCron(f);
  const timeInput = (
    <input
      type="time"
      value={`${pad(f.hour)}:${pad(f.minute)}`}
      onChange={(e) => {
        const [h, m] = e.target.value.split(":").map(Number);
        if (!isNaN(h) && !isNaN(m)) set({ hour: h, minute: m });
      }}
    />
  );

  return (
    <form
      className="panel form"
      onSubmit={(e) => {
        e.preventDefault();
        props.onSave({
          cron,
          timezone: tz,
          paused: init?.paused ?? false,
          notify: notify.split(/[,;\s]+/).filter(Boolean),
        });
      }}
    >
      <label>
        Repeat
        <select value={f.freq} onChange={(e) => set({ freq: e.target.value as Freq })}>
          <option value="hourly">Every hour</option>
          <option value="daily">Every day</option>
          <option value="weekdays">Monday to Friday</option>
          <option value="weekly">Once a week</option>
          <option value="custom">Custom (Quartz cron)</option>
        </select>
      </label>
      {f.freq === "hourly" && (
        <label>
          Minute past the hour
          <input
            type="number"
            min={0}
            max={59}
            value={f.minute}
            onChange={(e) => set({ minute: Math.max(0, Math.min(59, Number(e.target.value))) })}
          />
        </label>
      )}
      {f.freq === "weekly" && (
        <label>
          Day
          <select value={f.day} onChange={(e) => set({ day: e.target.value })}>
            {DAYS.map((d) => (
              <option key={d} value={d}>
                {DAY_NAMES[d]}
              </option>
            ))}
          </select>
        </label>
      )}
      {(f.freq === "daily" || f.freq === "weekdays" || f.freq === "weekly") && (
        <label>Time {timeInput}</label>
      )}
      {f.freq === "custom" && (
        <label>
          Quartz cron expression
          <input
            className="mono"
            value={f.custom}
            placeholder="0 0 6 * * ?"
            onChange={(e) => set({ custom: e.target.value })}
          />
          <span className="hint">
            Six fields: seconds, minutes, hours, day of month, month, day of week.
          </span>
        </label>
      )}
      <label>
        Time zone
        <select value={tz} onChange={(e) => setTz(e.target.value)}>
          {zones.map((z) => (
            <option key={z} value={z}>
              {z}
            </option>
          ))}
        </select>
      </label>
      <label>
        Email when a run fails
        <input value={notify} onChange={(e) => setNotify(e.target.value)} />
        <span className="hint">
          Separate addresses with commas. Sent when a check fails or the run stops with an error.
        </span>
      </label>
      {props.error && (
        <p className="error-text" role="alert">
          {props.error}
        </p>
      )}
      <div className="actions">
        <button className="btn primary" type="submit" disabled={props.busy || !cron}>
          {props.busy ? "Saving…" : "Save schedule"}
        </button>
        <button className="btn" type="button" onClick={props.onCancel} disabled={props.busy}>
          Cancel
        </button>
      </div>
      <p className="hint">
        The schedule runs the latest version. Before saving, the app checks again that you can read
        both tables.
      </p>
    </form>
  );
}

export function apiErrorIssues(e: unknown) {
  if (e instanceof ApiError && e.body && typeof e.body === "object" && "issues" in e.body)
    return (e.body as { issues: import("./api").Issue[] }).issues;
  return null;
}
