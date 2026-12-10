import { useEffect, useState, type ReactNode } from "react";

// ---------- data loading ----------

export type Load<T> =
  | { state: "loading" }
  | { state: "error"; message: string; status?: number }
  | { state: "ready"; data: T };

export function useLoad<T>(fn: () => Promise<T>, deps: unknown[]): [Load<T>, () => void] {
  const [load, setLoad] = useState<Load<T>>({ state: "loading" });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let live = true;
    setLoad({ state: "loading" });
    fn().then(
      (data) => live && setLoad({ state: "ready", data }),
      (e: { message?: string; status?: number }) =>
        live && setLoad({ state: "error", message: e.message ?? String(e), status: e.status }),
    );
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);
  return [load, () => setTick((t) => t + 1)];
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div className="state" role="status">
      <span className="spinner" aria-hidden /> {label}…
    </div>
  );
}

export function ErrorState({ message, retry }: { message: string; retry?: () => void }) {
  return (
    <div className="state state-error" role="alert">
      <strong>Could not load this page.</strong>
      <span>{message}</span>
      {retry && (
        <button className="btn" onClick={retry}>
          Try again
        </button>
      )}
    </div>
  );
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

// ---------- status ----------

const STATUS_CLASS: Record<string, string> = {
  PASSED: "ok",
  FAILED: "bad",
  ERROR: "bad",
  RUNNING: "info",
};

export function StatusBadge({ status }: { status: string | null | undefined }) {
  if (!status) return <span className="badge muted">No runs</span>;
  return <span className={`badge ${STATUS_CLASS[status] ?? "muted"}`}>{label(status)}</span>;
}

export function PassBadge({ passed }: { passed: boolean | null }) {
  if (passed === null) return <span className="badge muted">Skipped</span>;
  return passed ? <span className="badge ok">Pass</span> : <span className="badge bad">Fail</span>;
}

function label(s: string) {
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
