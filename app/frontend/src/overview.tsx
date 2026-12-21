// The home page: how far a migration's validation got, and what needs attention first.

import { useEffect, useState } from "react";
import { api, type Migration, type MigrationItem } from "./api";
import { POLL_MS } from "./pages";
import { BucketBadge, Legend, ProgressBar, TrendChart, countBuckets, tables } from "./progress";
import {
  Button,
  ButtonLink,
  Card,
  EmptyState,
  ErrorState,
  Icon,
  Link,
  PageHeader,
  Select,
  Skeleton,
  Warnings,
  ago,
  num,
  useInterval,
  useLoad,
  when,
} from "./ui";
import { itemFindings, matchPct } from "./wording";

const LAST_KEY = "recon-migration";

/** The one-sentence answer to "how far are we?". Also opens the report. */
export function headline(m: Migration): string {
  const { total, validated, attention, counts } = m.summary;
  if (!total) return "No tables in scope yet.";
  if (validated === total) return `All ${tables(total)} are validated.`;
  const rest = [
    attention > 0 && `${attention} ${attention === 1 ? "needs" : "need"} attention`,
    counts.not_checked > 0 && `${counts.not_checked} ${counts.not_checked === 1 ? "is" : "are"} not checked yet`,
  ].filter(Boolean);
  return `${validated} of ${tables(total)} ${validated === 1 ? "is" : "are"} validated. ${capital(rest.join(" and "))}.`;
}

const capital = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

/** Largest problems first: most rows affected, then checks that gave no answer. */
export function needsAttention(items: MigrationItem[]): MigrationItem[] {
  return items
    .filter((i) => i.bucket === "failed" || i.bucket === "not_compared")
    .sort((a, b) => (b.rows?.different ?? 0) - (a.rows?.different ?? 0) || a.title.localeCompare(b.title));
}

export function resultLink(i: MigrationItem): string {
  if (i.last_run?.has_results) return `/runs/${i.last_run.run_id}`;
  return i.definition_id ? `/definitions/${i.definition_id}` : "/migrations";
}

/** Full screen without the menu, for a projector. Escape leaves it. */
export function PresentButton() {
  const [on, setOn] = useState(false);
  useEffect(() => {
    const root = document.documentElement;
    const sync = () => {
      setOn(Boolean(document.fullscreenElement));
      root.classList.toggle("presenting", Boolean(document.fullscreenElement));
    };
    document.addEventListener("fullscreenchange", sync);
    return () => {
      document.removeEventListener("fullscreenchange", sync);
      root.classList.remove("presenting");
      if (document.fullscreenElement) void document.exitFullscreen();
    };
  }, []);
  if (!document.fullscreenEnabled) return null;
  return (
    <Button onClick={() => void (on ? document.exitFullscreen() : document.documentElement.requestFullscreen())}>
      <Icon name="present" /> {on ? "Exit full screen" : "Present"}
    </Button>
  );
}

export function OverviewPage() {
  const [load, retry, refresh] = useLoad(api.migrations, []);
  const [picked, setPicked] = useState(() => localStorage.getItem(LAST_KEY) ?? "");
  const list = load.state === "ready" ? load.data.migrations : [];
  const largest = [...list].sort((a, b) => b.summary.total - a.summary.total)[0];
  const m = list.find((x) => x.migration_id === picked) ?? largest;
  useInterval(() => refresh(false), POLL_MS, Boolean(m?.summary.running));

  if (load.state === "loading")
    return (
      <>
        <PageHeader title="Overview" />
        <Card>
          <Skeleton lines={4} />
        </Card>
        <Card>
          <Skeleton lines={8} />
        </Card>
      </>
    );
  if (load.state === "error")
    return (
      <>
        <PageHeader title="Overview" />
        <ErrorState message={load.message} status={load.status} retry={retry} />
      </>
    );
  if (!m) return <Welcome />;
  return (
    <>
      <PageHeader
        title={m.name}
        description={
          <>
            {m.source_label} <Icon name="arrow" /> {m.target_label}
          </>
        }
        actions={
          <>
            {list.length > 1 && (
              <Select
                aria-label="Migration"
                value={m.migration_id}
                onChange={(e) => {
                  setPicked(e.target.value);
                  localStorage.setItem(LAST_KEY, e.target.value);
                }}
              >
                {list.map((x) => (
                  <option key={x.migration_id} value={x.migration_id}>
                    {x.name}
                  </option>
                ))}
              </Select>
            )}
            <PresentButton />
            <ButtonLink variant="primary" href={`#/migrations/${m.migration_id}`}>
              Open migration
            </ButtonLink>
          </>
        }
      />
      <Warnings items={load.data.warnings} />
      <Overview m={m} />
    </>
  );
}

function Welcome() {
  return (
    <>
      <PageHeader title="Overview" description="How far the validation of each migration has got." />
      <EmptyState
        title="Start with a migration"
        action={
          <ButtonLink variant="primary" href="#/migrations/new">
            New migration
          </ButtonLink>
        }
      >
        A migration groups the tables you are moving from one system to another. Add the tables, run
        their checks, and this page shows how far you are and what still needs work.
      </EmptyState>
    </>
  );
}

function Overview({ m }: { m: Migration }) {
  const s = m.summary;
  const attention = needsAttention(m.items);
  if (!s.total)
    return (
      <EmptyState
        title="No tables in this migration yet"
        action={
          <ButtonLink variant="primary" href={`#/migrations/${m.migration_id}/add`}>
            Add tables
          </ButtonLink>
        }
      >
        {m.hidden_items > 0
          ? "It has tables, but you can't read any of them. Ask their owner for access."
          : "Add a whole schema at once, or pick checks that already exist."}
      </EmptyState>
    );
  const every = s.rows_compared + m.items.reduce((n, i) => n + (counted(i) ? i.rows!.only_source + i.rows!.only_target : 0), 0);
  return (
    <>
      <section className="hero panel" aria-label="Progress">
        <div className="hero-top">
          <div className="hero-n">
            {Math.floor((100 * s.validated) / s.total)}
            <span>%</span>
          </div>
          <div>
            <p className="hero-line" role="status">
              {headline(m)}
            </p>
            <p className="hint">
              {s.running > 0 && (
                <>
                  <span className="live-dot" aria-hidden /> {tables(s.running)} being checked now ·{" "}
                </>
              )}
              {s.last_run_at ? `Last check ${ago(s.last_run_at)} (${when(s.last_run_at)})` : "No checks have run yet"}
            </p>
          </div>
        </div>
        <ProgressBar counts={s.counts} size="lg" />
        <Legend counts={s.counts} />
      </section>

      <section className="tiles" aria-label="Key numbers">
        <Kpi label="Rows compared one by one" value={num(s.rows_compared)} hint="latest check of each table" />
        <Kpi
          label="Rows that match exactly"
          value={every ? matchPct((100 * (every - s.rows_different)) / every) : "—"}
          hint="of all rows on either side"
        />
        <Kpi
          label="Rows with a difference"
          value={num(s.rows_different)}
          hint="changed, missing or extra, including accepted ones"
        />
        <Kpi
          label="Checked on a schedule"
          value={`${m.items.filter((i) => i.scheduled).length} of ${s.total}`}
          hint="tables that are checked again by themselves"
        />
      </section>

      <div className="split">
        <Card title="Needs attention" className="grow">
          {s.counts.not_checked === s.total ? (
            <p className="hint">Nothing to show until the first check has finished.</p>
          ) : attention.length === 0 ? (
            <p className="all-good">
              <Icon name="passed" />{" "}
              {s.counts.not_checked ? "Nothing failed in the tables checked so far." : "Nothing. Every table is validated."}
            </p>
          ) : (
            <ul className="attention">
              {attention.slice(0, 6).map((i) => (
                <li key={i.item_id}>
                  <a href={`#${resultLink(i)}`}>
                    <span className="attention-title">
                      <strong>{i.title}</strong> <BucketBadge item={i} />
                    </span>
                    <span className="attention-why">{itemFindings(i)[0] ?? "Open the run for the details."}</span>
                    <Icon name="chevron" />
                  </a>
                </li>
              ))}
            </ul>
          )}
          {attention.length > 6 && (
            <p>
              <Link to={`/migrations/${m.migration_id}?tab=issues`}>See all {attention.length}</Link>
            </p>
          )}
        </Card>
        <Card title="Tables by state over time" className="grow">
          <TrendChart trend={m.trend} total={s.total} />
        </Card>
      </div>

      <Card title="Progress by business area">
        <Areas items={m.items} />
      </Card>
      {m.hidden_items > 0 && <p className="hint">{hiddenNote(m.hidden_items)}</p>}
    </>
  );
}

const counted = (i: MigrationItem) => i.rows !== null && i.kind === "rows" && !i.outdated;

export const hiddenNote = (n: number) =>
  `${n === 1 ? "1 more table isn't" : `${n} more tables aren't`} shown or counted, because you can't read ${n === 1 ? "it" : "them"}.`;

function Kpi(props: { label: string; value: string; hint: string }) {
  return (
    <div className="tile">
      <div className="tile-label">{props.label}</div>
      <div className="tile-value">{props.value}</div>
      <div className="hint">{props.hint}</div>
    </div>
  );
}

export function groupByArea(items: MigrationItem[]): [string, MigrationItem[]][] {
  const by = new Map<string, MigrationItem[]>();
  for (const i of items) by.set(i.area || "Other", [...(by.get(i.area || "Other") ?? []), i]);
  return [...by].sort((a, b) => Number(a[0] === "Other") - Number(b[0] === "Other") || a[0].localeCompare(b[0]));
}

function Areas({ items }: { items: MigrationItem[] }) {
  return (
    <ul className="areas">
      {groupByArea(items).map(([area, list]) => {
        const n = countBuckets(list);
        return (
          <li key={area}>
            <span className="area-name">{area}</span>
            <ProgressBar counts={n} />
            <span className="area-n">
              {n.passed + n.limits} of {list.length} validated
            </span>
          </li>
        );
      })}
    </ul>
  );
}
