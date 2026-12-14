import { Component, useEffect, useRef, useState, type ReactNode } from "react";

// ---------- data loading ----------

export type Load<T> =
  | { state: "loading" }
  | { state: "error"; message: string; status?: number }
  | { state: "ready"; data: T };

/** Load data; `retry` reloads with a spinner, `refresh` reloads quietly (polling). */
export function useLoad<T>(
  fn: () => Promise<T>,
  deps: unknown[],
): [Load<T>, () => void, (queue?: boolean) => void] {
  const [load, setLoad] = useState<Load<T>>({ state: "loading" });
  const [tick, setTick] = useState(0);
  const quietNext = useRef(false);
  const inFlight = useRef(false);
  const pending = useRef(false);
  useEffect(() => {
    let live = true;
    const quiet = quietNext.current;
    quietNext.current = false;
    if (!quiet) setLoad({ state: "loading" });
    inFlight.current = true;
    fn()
      .then(
        (data) => live && setLoad({ state: "ready", data }),
        (e: { message?: string; status?: number }) => {
          // A failed quiet refresh keeps the page as it was.
          if (live && !quiet)
            setLoad({ state: "error", message: e.message ?? String(e), status: e.status });
        },
      )
      .finally(() => {
        if (!live) return;
        inFlight.current = false;
        if (pending.current) {
          pending.current = false;
          quietNext.current = true;
          setTick((t) => t + 1);
        }
      });
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);
  const retry = () => setTick((t) => t + 1);
  /** Reload quietly. If a request is running, it must finish first (starting another
   * would discard its answer); `queue` then reloads right after it, else this is skipped. */
  const refresh = (queue = true) => {
    if (inFlight.current) {
      if (queue) pending.current = true;
      return;
    }
    quietNext.current = true;
    setTick((t) => t + 1);
  };
  return [load, retry, refresh];
}

/** Call `fn` every `ms` while `on` is true. Pass a poll that skips when busy. */
export function useInterval(fn: () => void, ms: number, on: boolean) {
  useEffect(() => {
    if (!on) return;
    const t = window.setInterval(fn, ms);
    return () => window.clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [on, ms]);
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div className="state" role="status">
      <span className="spinner" aria-hidden /> {label}…
    </div>
  );
}

export function ErrorState({
  message,
  status,
  retry,
}: {
  message: string;
  status?: number;
  retry?: () => void;
}) {
  // 403: missing access, which retrying won't fix. 502: the warehouse or Jobs API failed.
  const title =
    status === 403
      ? "You don't have access."
      : status === 502
        ? "A Databricks service did not answer as expected."
        : "Could not load this page.";
  return (
    <div className="state state-error" role="alert">
      <strong>{title}</strong>
      <span>{message}</span>
      {retry && status !== 403 && (
        <button className="btn" onClick={retry}>
          Try again
        </button>
      )}
    </div>
  );
}

/** Last line of defence: a rendering bug shows a message instead of a blank page. */
export class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null };
  static getDerivedStateFromError(error: Error) {
    return { error };
  }
  componentDidCatch(error: Error) {
    console.error(error);
  }
  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="state state-error" role="alert">
        <strong>Something went wrong on this page.</strong>
        <span className="mono small">{this.state.error.message}</span>
        <button className="btn" onClick={() => window.location.reload()}>
          Reload
        </button>
      </div>
    );
  }
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="state">
      <strong>{title}</strong>
      {children && <span>{children}</span>}
    </div>
  );
}

export function Warnings({ items }: { items: string[] | null | undefined }) {
  if (!items?.length) return null;
  return (
    <ul className="warnings">
      {items.map((w) => (
        <li key={w}>{w}</li>
      ))}
    </ul>
  );
}

let mePromise: Promise<string | null> | null = null;

/** The signed-in user's email (fetched once per page load). */
export function useMe(): string | null {
  const [me, setMe] = useState<string | null>(null);
  useEffect(() => {
    mePromise ??= fetch("/api/me")
      .then((r) => (r.ok ? r.json() : null))
      .then((b) => (b ? (b.user as string) : null), () => null);
    let live = true;
    mePromise.then((u) => live && setMe(u));
    return () => {
      live = false;
    };
  }, []);
  return me;
}

// ---------- status ----------

const STATUS_CLASS: Record<string, string> = {
  PASSED: "ok",
  FAILED: "bad",
  ERROR: "bad",
  PASSED_WITH_LIMITS: "ok limits",
  NOT_COMPARED: "warn",
  RUNNING: "info",
  STARTING: "info",
  QUEUED: "info",
  CANCELED: "muted",
};

export const ACTIVE_STATUSES = new Set(["QUEUED", "STARTING", "RUNNING"]);

export function StatusBadge({ status }: { status: string | null | undefined }) {
  if (!status) return <span className="badge muted">No runs</span>;
  return <span className={`badge ${STATUS_CLASS[status] ?? "muted"}`}>{label(status)}</span>;
}

/** A check's verdict (the four states of PLAN.md §2). */
export function VerdictBadge({ verdict }: { verdict: string }) {
  return <span className={`badge ${STATUS_CLASS[verdict] ?? "muted"}`}>{label(verdict)}</span>;
}

function label(s: string) {
  if (s === "CANCELED") return "Cancelled";
  if (s === "PASSED_WITH_LIMITS") return "Passed with limits";
  if (s === "NOT_COMPARED") return "Couldn't compare";
  return s.charAt(0) + s.slice(1).toLowerCase();
}

// ---------- formatting ----------

const nf = new Intl.NumberFormat();

export function num(n: number | null | undefined): string {
  if (n === null || n === undefined) return "—";
  return Number.isInteger(n) ? nf.format(n) : nf.format(Math.round(n * 1000) / 1000);
}

export function when(ts: string | null | undefined): string {
  if (!ts) return "—";
  const d = new Date(ts);
  return isNaN(d.getTime())
    ? ts
    : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function duration(start: string | null, end: string | null): string {
  if (!start || !end) return "—";
  const s = Math.round((new Date(end).getTime() - new Date(start).getTime()) / 1000);
  if (!isFinite(s) || s < 0) return "—";
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
}

export function Link({ to, children }: { to: string; children: ReactNode }) {
  return <a href={`#${to}`}>{children}</a>;
}
