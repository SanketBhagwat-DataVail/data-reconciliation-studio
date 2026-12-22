import {
  Component,
  Fragment,
  useEffect,
  useId,
  useRef,
  useState,
  type AnchorHTMLAttributes,
  type ButtonHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
} from "react";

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
/** Ask before the tab closes or reloads while the page is still sending work. */
export function useLeaveWarning(on: boolean) {
  useEffect(() => {
    if (!on) return;
    const ask = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [on]);
}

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
    <p className="hint" role="status">
      <Spinner /> {label}…
    </p>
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
        <Button onClick={retry}>Try again</Button>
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
        <Button onClick={() => window.location.reload()}>Reload</Button>
      </div>
    );
  }
}

export function Empty({
  title,
  children,
  action,
}: {
  title: string;
  children?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="state empty">
      <strong>{title}</strong>
      {children && <span>{children}</span>}
      {action}
    </div>
  );
}

export const EmptyState = Empty;

export function Warnings({ items }: { items: string[] | null | undefined }) {
  if (!items?.length) return null;
  return (
    <Notice tone="warning">
      {items.map((w) => (
        <div key={w}>{w}</div>
      ))}
    </Notice>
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

type Tone = "ok" | "bad" | "warn" | "limits" | "info" | "muted";

/** Tone, icon and words for every run status and check verdict. Colour is never the only cue. */
const STATUS: Record<string, { tone: Tone; icon: IconName; label: string }> = {
  PASSED: { tone: "ok", icon: "passed", label: "Passed" },
  FAILED: { tone: "bad", icon: "failed", label: "Failed" },
  ERROR: { tone: "bad", icon: "error", label: "Error" },
  PASSED_WITH_LIMITS: { tone: "limits", icon: "limits", label: "Passed with limits" },
  NOT_COMPARED: { tone: "warn", icon: "notCompared", label: "Couldn't compare" },
  RUNNING: { tone: "info", icon: "running", label: "Running" },
  STARTING: { tone: "info", icon: "running", label: "Starting" },
  QUEUED: { tone: "info", icon: "queued", label: "Queued" },
  CANCELED: { tone: "muted", icon: "canceled", label: "Cancelled" },
};

export const ACTIVE_STATUSES = new Set(["QUEUED", "STARTING", "RUNNING"]);

function statusInfo(s: string) {
  return STATUS[s] ?? { tone: "muted" as Tone, icon: "none" as IconName, label: label(s) };
}

/** The words for a run status or verdict, as shown in its badge. */
export const statusLabel = (s: string) => statusInfo(s).label;

export function StatusBadge({
  status,
  size,
}: {
  status: string | null | undefined;
  size?: "lg";
}) {
  if (!status)
    return (
      <span className="badge muted">
        <Icon name="none" /> No runs
      </span>
    );
  const s = statusInfo(status);
  return (
    <span className={`badge ${s.tone}${size ? ` ${size}` : ""}`}>
      <Icon name={s.icon} /> {s.label}
    </span>
  );
}

/** A check's verdict (the four states of PLAN.md §2): always a word plus an icon. */
export function VerdictBadge({ verdict, size }: { verdict: string; size?: "lg" }) {
  return <StatusBadge status={verdict} size={size} />;
}

function label(s: string) {
  return s.charAt(0) + s.slice(1).toLowerCase().replace(/_/g, " ");
}

// ---------- icons ----------

const ICONS = {
  passed: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="m8 12.5 2.8 2.8L16.5 9.5" />
    </>
  ),
  failed: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="m9 9 6 6m0-6-6 6" />
    </>
  ),
  error: (
    <>
      <path d="M8.3 3h7.4L21 8.3v7.4L15.7 21H8.3L3 15.7V8.3z" />
      <path d="M12 8v5m0 3h.01" />
    </>
  ),
  limits: (
    <>
      <circle cx="12" cy="12" r="9" strokeDasharray="3.2 2.4" />
      <path d="m8 12.5 2.8 2.8L16.5 9.5" />
    </>
  ),
  notCompared: (
    <>
      <path d="M12 3.5 2.8 19.5h18.4z" />
      <path d="M12 10v4m0 3h.01" />
    </>
  ),
  running: <path d="M21 12a9 9 0 1 1-6.2-8.6" />,
  queued: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7v5l3 2" />
    </>
  ),
  canceled: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="m5.6 5.6 12.8 12.8" />
    </>
  ),
  none: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M8 12h8" />
    </>
  ),
  info: (
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 11v5m0-8h.01" />
    </>
  ),
  list: <path d="M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01" />,
  plug: (
    <>
      <path d="M9 3v5m6-5v5M6.5 8h11v3a5.5 5.5 0 0 1-11 0z" />
      <path d="M12 16.5V21" />
    </>
  ),
  sun: (
    <>
      <circle cx="12" cy="12" r="4" />
      <path d="M12 2.5v2m0 15v2M4.6 4.6 6 6m12 12 1.4 1.4M2.5 12h2m15 0h2M4.6 19.4 6 18M18 6l1.4-1.4" />
    </>
  ),
  moon: <path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z" />,
  monitor: (
    <>
      <rect x="3" y="4" width="18" height="12" rx="2" />
      <path d="M8 20h8m-4-4v4" />
    </>
  ),
  arrow: <path d="M4 12h15m-5-5 5 5-5 5" />,
  play: <path d="M7.5 5v14l11-7z" />,
  present: (
    <>
      <path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" />
    </>
  ),
  download: <path d="M12 4v11m-4.5-4.5L12 15l4.5-4.5M5 19.5h14" />,
  print: (
    <>
      <path d="M7 9V3.5h10V9M7 17H4V9h16v8h-3" />
      <path d="M7 14h10v6.5H7z" />
    </>
  ),
  overview: (
    <>
      <path d="M4 4h7v8H4zM13 4h7v5h-7zM13 11h7v9h-7zM4 14h7v6H4z" />
    </>
  ),
  migration: (
    <>
      <rect x="3" y="5" width="7" height="14" rx="1.5" />
      <path d="M13 12h8m-3.5-3.5L21 12l-3.5 3.5" />
    </>
  ),
  activity: <path d="M3 12h4l3-7 4 14 3-7h4" />,
  database: (
    <>
      <ellipse cx="12" cy="5.5" rx="7.5" ry="2.8" />
      <path d="M4.5 5.5v13c0 1.5 3.4 2.8 7.5 2.8s7.5-1.3 7.5-2.8v-13M4.5 12c0 1.5 3.4 2.8 7.5 2.8s7.5-1.3 7.5-2.8" />
    </>
  ),
  chart: <path d="M4 20h16M7 16v-5m5 5V5m5 11V9" />,
  file: (
    <>
      <path d="M6 3h8l4 4v14H6z" />
      <path d="M14 3v4h4" />
    </>
  ),
  search: (
    <>
      <circle cx="11" cy="11" r="6.5" />
      <path d="m16 16 4.5 4.5" />
    </>
  ),
  check: <path d="m5 12.5 4.5 4.5L19 7.5" />,
  chevron: <path d="m9 6 6 6-6 6" />,
  sortUp: <path d="m7 14 5-5 5 5" />,
  sortDown: <path d="m7 10 5 5 5-5" />,
  sort: <path d="m8 9 4-4 4 4M8 15l4 4 4-4" />,
  mark: (
    <>
      <path d="M4 7.5 12 3l8 4.5-8 4.5z" />
      <path d="m4 12 8 4.5 8-4.5M4 16.5 12 21l8-4.5" />
    </>
  ),
} as const;

export type IconName = keyof typeof ICONS;

/** Decorative stroke icon; the text next to it carries the meaning. */
export function Icon({ name, className }: { name: IconName; className?: string }) {
  return (
    <svg
      className={`icon icon-${name}${className ? ` ${className}` : ""}`}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {ICONS[name]}
    </svg>
  );
}

const SYSTEMS: Record<string, { icon: IconName; label: string }> = {
  databricks: { icon: "mark", label: "Databricks" },
  sqlserver: { icon: "database", label: "SQL Server" },
  powerbi: { icon: "chart", label: "Power BI" },
};

/** A system's name in words: "SQL Server". */
export const systemLabel = (system: string | null) =>
  SYSTEMS[system ?? "databricks"]?.label ?? system ?? "";

/** The kind of system a side lives in; its name shows on hover and to screen readers. */
export function SystemIcon({ system }: { system: string | null }) {
  const s = SYSTEMS[system ?? "databricks"] ?? { icon: "database" as IconName, label: system ?? "" };
  return (
    <span className="system" title={s.label}>
      <Icon name={s.icon} />
      <span className="sr-only">{s.label}: </span>
    </span>
  );
}

// ---------- layout and building blocks ----------

export type Crumb = { label: ReactNode; to?: string };

/** The one header pattern for every page: breadcrumbs, title, description, actions. */
export function PageHeader({
  crumbs,
  title,
  description,
  actions,
}: {
  crumbs?: Crumb[];
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
}) {
  useEffect(() => {
    if (typeof title === "string") document.title = `${title} · Data Reconciliation Studio`;
  }, [title]);
  return (
    <header className="page-head">
      {crumbs && crumbs.length > 0 && (
        <nav className="crumbs" aria-label="Breadcrumb">
          <ol>
            {crumbs.map((c, i) => (
              <li key={i}>
                {c.to ? <a href={`#${c.to}`}>{c.label}</a> : <span aria-current="page">{c.label}</span>}
              </li>
            ))}
          </ol>
        </nav>
      )}
      <div className="page-head-row">
        <div className="page-head-text">
          <h1>{title}</h1>
          {description && <p className="sub">{description}</p>}
        </div>
        {actions && <div className="actions">{actions}</div>}
      </div>
    </header>
  );
}

type Variant = "primary" | "secondary" | "danger" | "quiet";

function btnClass(variant: Variant = "secondary", size?: "small", extra?: string) {
  return ["btn", variant !== "secondary" && variant, size, extra].filter(Boolean).join(" ");
}

export function Button({
  variant,
  size,
  className,
  type = "button",
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: "small" }) {
  return <button type={type} className={btnClass(variant, size, className)} {...rest} />;
}

/** A link that looks like a button (navigation, downloads). */
export function ButtonLink({
  variant,
  size,
  className,
  ...rest
}: AnchorHTMLAttributes<HTMLAnchorElement> & { variant?: Variant; size?: "small" }) {
  return <a className={btnClass(variant, size, className)} {...rest} />;
}

export function Card({
  title,
  actions,
  className,
  children,
}: {
  title?: ReactNode;
  actions?: ReactNode;
  className?: string;
  children: ReactNode;
}) {
  return (
    <section className={`panel${className ? ` ${className}` : ""}`}>
      {(title || actions) && (
        <div className="panel-head">
          {title && <h2>{title}</h2>}
          {actions && <div className="actions">{actions}</div>}
        </div>
      )}
      {children}
    </section>
  );
}

export function Notice({
  tone = "info",
  title,
  children,
}: {
  tone?: "info" | "success" | "warning" | "error";
  title?: ReactNode;
  children?: ReactNode;
}) {
  const icon: IconName =
    tone === "success" ? "passed" : tone === "warning" ? "notCompared" : tone === "error" ? "error" : "info";
  return (
    <div className={`callout ${tone}`} role={tone === "error" ? "alert" : "status"}>
      <Icon name={icon} />
      <div>
        {title && <strong>{title}</strong>}
        {children && <div>{children}</div>}
      </div>
    </div>
  );
}

export function Field({
  label: text,
  help,
  error,
  children,
}: {
  label: ReactNode;
  help?: ReactNode;
  error?: ReactNode;
  children: ReactNode;
}) {
  return (
    <label className={`field${error ? " has-error" : ""}`}>
      <span>{text}</span>
      {children}
      {error ? <span className="field-error">{error}</span> : help && <span className="hint">{help}</span>}
    </label>
  );
}

export function Select({ className, ...rest }: SelectHTMLAttributes<HTMLSelectElement>) {
  return <select className={`select${className ? ` ${className}` : ""}`} {...rest} />;
}

export type Option = { value: string; label: string; hint?: string };

const SHOWN_MAX = 200;

/** A text box that filters a list of options (combobox pattern; arrows, Enter and Escape). */
export function SearchPicker({
  options,
  value,
  onChange,
  placeholder = "Search…",
  label: aria,
  disabled,
  invalid,
  mono,
}: {
  options: Option[];
  value: string | null;
  onChange: (value: string) => void;
  placeholder?: string;
  label: string;
  disabled?: boolean;
  invalid?: boolean;
  mono?: boolean;
}) {
  const id = useId();
  const box = useRef<HTMLDivElement>(null);
  const current = options.find((o) => o.value === value);
  const [query, setQuery] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [up, setUp] = useState(false);
  const [active, setActive] = useState(0);
  const q = (query ?? "").trim().toLowerCase();
  const found = q ? options.filter((o) => o.label.toLowerCase().includes(q)) : options;
  const shown = found.slice(0, SHOWN_MAX);
  const show = () => {
    if (open) return;
    const r = box.current?.getBoundingClientRect();
    // Open upwards when there is no room below (the wizard's footer covers the last 70 px).
    if (r) setUp(window.innerHeight - r.bottom < 360 && r.top > 340);
    setActive(Math.max(0, shown.findIndex((o) => o.value === value)));
    setOpen(true);
  };
  const close = () => {
    setOpen(false);
    setQuery(null);
  };
  const pick = (o: Option) => {
    if (o.value !== value) onChange(o.value);
    close();
  };
  useEffect(() => {
    if (open) document.getElementById(`${id}-${active}`)?.scrollIntoView({ block: "nearest" });
  }, [open, active, id]);
  return (
    <div className="picker-box" ref={box}>
      <Icon name="search" />
      <input
        role="combobox"
        className={mono ? "mono" : undefined}
        autoComplete="off"
        spellCheck={false}
        aria-label={aria}
        aria-expanded={open}
        aria-controls={`${id}-list`}
        aria-autocomplete="list"
        aria-invalid={invalid || undefined}
        aria-activedescendant={open && shown[active] ? `${id}-${active}` : undefined}
        placeholder={placeholder}
        title={current?.label}
        disabled={disabled}
        value={query ?? current?.label ?? ""}
        onChange={(e) => {
          show();
          setQuery(e.target.value);
          setActive(0);
        }}
        onFocus={(e) => {
          e.target.select();
          show();
        }}
        onClick={show}
        onBlur={close}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown") {
            e.preventDefault();
            if (!open) show();
            else setActive((a) => Math.min(a + 1, shown.length - 1));
          } else if (e.key === "ArrowUp") {
            e.preventDefault();
            setActive((a) => Math.max(a - 1, 0));
          } else if (e.key === "Enter" && open) {
            e.preventDefault();
            if (shown[active]) pick(shown[active]);
          } else if (e.key === "Escape") {
            close();
          }
        }}
      />
      {open && (
        <ul className={`picker-list${up ? " up" : ""}`} role="listbox" id={`${id}-list`} aria-label={aria}>
          {shown.length === 0 && (
            <li className="picker-none" role="presentation">
              {options.length ? "No matches" : "Nothing to choose from"}
            </li>
          )}
          {shown.map((o, i) => (
            <li
              key={o.value}
              id={`${id}-${i}`}
              role="option"
              aria-selected={o.value === value}
              className={i === active ? "active" : undefined}
              onMouseDown={(e) => {
                e.preventDefault();
                pick(o);
              }}
            >
              <span className={mono ? "mono" : undefined}>{o.label}</span>
              {o.hint && <span className="hint">{o.hint}</span>}
            </li>
          ))}
          {found.length > shown.length && (
            <li className="picker-none" role="presentation">
              {num(found.length - shown.length)} more. Type to narrow the list.
            </li>
          )}
        </ul>
      )}
    </div>
  );
}

/** A table in a scrolling frame with a sticky header. */
export function Table({
  className,
  page,
  children,
}: {
  className?: string;
  /** Scroll with the page (header sticks under the top bar) instead of inside the frame. */
  page?: boolean;
  children: ReactNode;
}) {
  return (
    <div className={`table-frame${page ? " page" : ""}`}>
      <table className={`grid${className ? ` ${className}` : ""}`}>{children}</table>
    </div>
  );
}

export type Sort<K extends string> = { key: K; dir: "asc" | "desc" };

/** A sortable column header: click toggles ascending/descending. */
export function SortHeader<K extends string>({
  label: text,
  col,
  sort,
  onSort,
  first = "asc",
  className,
}: {
  label: ReactNode;
  /** Direction of the first click. */
  first?: "asc" | "desc";
  col: K;
  sort: Sort<K>;
  onSort: (s: Sort<K>) => void;
  className?: string;
}) {
  const on = sort.key === col;
  return (
    <th className={className} aria-sort={on ? (sort.dir === "asc" ? "ascending" : "descending") : "none"}>
      <button
        type="button"
        className="sort"
        onClick={() => onSort({ key: col, dir: on ? (sort.dir === "asc" ? "desc" : "asc") : first })}
      >
        {text}
        <Icon name={on ? (sort.dir === "asc" ? "sortUp" : "sortDown") : "sort"} />
      </button>
    </th>
  );
}

export function Tabs<K extends string>({
  tabs,
  value,
  onChange,
  label: aria,
}: {
  tabs: { key: K; label: ReactNode }[];
  value: K;
  onChange: (k: K) => void;
  label: string;
}) {
  return (
    <div className="tabs" role="tablist" aria-label={aria}>
      {tabs.map((t, i) => (
        <button
          key={t.key}
          type="button"
          role="tab"
          aria-selected={t.key === value}
          tabIndex={t.key === value ? 0 : -1}
          onClick={() => onChange(t.key)}
          onKeyDown={(e) => {
            const d = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
            if (!d) return;
            const next = tabs[(i + d + tabs.length) % tabs.length];
            onChange(next.key);
            (e.currentTarget.parentElement?.children[tabs.indexOf(next)] as HTMLElement)?.focus();
          }}
        >
          {t.label}
        </button>
      ))}
    </div>
  );
}

export function Spinner() {
  return <span className="spinner" aria-hidden />;
}

/** Placeholder lines while content loads. */
export function Skeleton({ lines = 3 }: { lines?: number }) {
  return (
    <div className="skeleton" role="status" aria-label="Loading">
      {Array.from({ length: lines }, (_, i) => (
        <span key={i} style={{ width: `${100 - ((i * 17) % 40)}%` }} />
      ))}
    </div>
  );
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

const rtf = new Intl.RelativeTimeFormat("en", { numeric: "auto" });

/** "3 hours ago"; empty without a time. */
export function ago(ts: string | null | undefined, now = Date.now()): string {
  const s = ts ? (Date.parse(ts) - now) / 1000 : NaN;
  if (isNaN(s)) return "";
  const abs = Math.abs(s);
  if (abs < 60) return "just now";
  if (abs < 3600) return rtf.format(Math.round(s / 60), "minute");
  if (abs < 86400) return rtf.format(Math.round(s / 3600), "hour");
  return rtf.format(Math.round(s / 86400), "day");
}

export function duration(start: string | null, end: string | null): string {
  if (!start || !end) return "—";
  const s = Math.round((new Date(end).getTime() - new Date(start).getTime()) / 1000);
  if (!isFinite(s) || s < 0) return "—";
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
}

/** A table name that wraps after its dots and underscores, not inside a word. */
export function Breakable({ text }: { text: string }) {
  return text.split(/(?<=[._])/).map((part, i) => (
    <Fragment key={i}>
      {i > 0 && <wbr />}
      {part}
    </Fragment>
  ));
}

export function Link({ to, children }: { to: string; children: ReactNode }) {
  return <a href={`#${to}`}>{children}</a>;
}
