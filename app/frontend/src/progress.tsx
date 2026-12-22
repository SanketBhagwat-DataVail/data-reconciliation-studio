// Progress of a migration: the five states a table can be in, and the marks that show them
// (stacked bar, legend, trend). Colour is never the only cue: every state has an icon and
// a word, and every chart has its numbers in text or in a table for screen readers.

import { useState } from "react";
import type { Bucket, BucketCounts, MigrationItem, Trend } from "./api";
import { Icon, type IconName } from "./ui";

export const BUCKETS: { key: Bucket; label: string; icon: IconName; tone: string }[] = [
  { key: "passed", label: "Passed", icon: "passed", tone: "ok" },
  { key: "limits", label: "Passed with limits", icon: "limits", tone: "limits" },
  { key: "not_compared", label: "Couldn't compare", icon: "notCompared", tone: "warn" },
  { key: "failed", label: "Failed", icon: "failed", tone: "bad" },
  { key: "not_checked", label: "Not checked yet", icon: "none", tone: "muted" },
];

const info = (b: Bucket) => BUCKETS.find((x) => x.key === b)!;

export function countBuckets(items: MigrationItem[]): BucketCounts {
  const n: BucketCounts = { passed: 0, limits: 0, not_compared: 0, failed: 0, not_checked: 0 };
  for (const i of items) n[i.bucket] += 1;
  return n;
}

export const tables = (n: number) => `${n} ${n === 1 ? "table" : "tables"}`;

/** The state of a table in words, as its badge says it. */
export const bucketLabel = (item: MigrationItem) =>
  item.last_run?.status === "ERROR" ? "Error" : info(item.bucket).label;

export function BucketBadge({ item }: { item: MigrationItem }) {
  const b = info(item.bucket);
  return (
    <span className={`badge ${b.tone}`}>
      <Icon name={b.icon} /> {bucketLabel(item)}
    </span>
  );
}

const inWords = (counts: BucketCounts) =>
  BUCKETS.filter((b) => counts[b.key])
    .map((b) => `${counts[b.key]} ${b.label.toLowerCase()}`)
    .join(", ") || "no tables";

/** One bar split by state. The words are its accessible name; hover shows each part. */
export function ProgressBar({ counts, size }: { counts: BucketCounts; size?: "lg" }) {
  const total = Object.values(counts).reduce((a, b) => a + b, 0);
  return (
    <div className={`progress${size ? ` ${size}` : ""}`} role="img" aria-label={inWords(counts)}>
      {total > 0 &&
        BUCKETS.filter((b) => counts[b.key]).map((b) => (
          <span
            key={b.key}
            className={`seg ${b.key}`}
            style={{ flexGrow: counts[b.key] }}
            title={`${b.label}: ${counts[b.key]} of ${total}`}
          />
        ))}
    </div>
  );
}

export function Legend({ counts }: { counts: BucketCounts }) {
  return (
    <ul className="legend">
      {BUCKETS.filter((b) => counts[b.key]).map((b) => (
        <li key={b.key}>
          <span className={`swatch ${b.key}`} aria-hidden />
          <strong>{counts[b.key]}</strong> {b.label}
        </li>
      ))}
    </ul>
  );
}

/** Tables per state over time, as stacked columns. Always starts at zero. */
export function TrendChart({ trend, total }: { trend: Trend; total: number }) {
  const [on, setOn] = useState<number | null>(null);
  const { points, unit } = trend;
  const label = (at: string, long = false) =>
    new Date(at).toLocaleString(
      undefined,
      unit === "hour"
        ? { hour: "numeric", minute: "2-digit", ...(long && { day: "numeric", month: "short" }) }
        : { day: "numeric", month: "short" },
    );
  if (points.length < 2)
    return (
      <p className="sub trend-empty">
        The trend starts with the second {unit} of runs. Schedule the checks to build it up by itself.
      </p>
    );
  const shown = on === null ? null : points[on];
  // At most about six labels, always with the first and the last.
  const every = Math.ceil(points.length / 6);
  const labelled = (i: number) => i === points.length - 1 || (i % every === 0 && points.length - 1 - i >= every);
  return (
    <div className="trend">
      <div className="trend-plot" onMouseLeave={() => setOn(null)}>
        <span className="trend-max">{total}</span>
        <span className="trend-min">0</span>
        {points.map((p, i) => (
          <button
            key={p.at}
            type="button"
            className={`trend-col${on === i ? " on" : ""}`}
            aria-label={`${label(p.at, true)}: ${inWords(p)}`}
            onMouseEnter={() => setOn(i)}
            onFocus={() => setOn(i)}
            onBlur={() => setOn(null)}
          >
            <span className="trend-bar">
              {[...BUCKETS].reverse().map((b) =>
                p[b.key] ? <span key={b.key} className={`seg ${b.key}`} style={{ flexGrow: p[b.key] }} /> : null,
              )}
            </span>
          </button>
        ))}
        {shown && on !== null && (
          <div
            className="trend-tip"
            aria-hidden
            style={on < points.length / 2 ? { left: `${(100 * (on + 1)) / points.length}%` } : { right: `${(100 * (points.length - on)) / points.length}%` }}
          >
            <div className="hint">{label(shown.at, true)}</div>
            {BUCKETS.filter((b) => shown[b.key]).map((b) => (
              <div key={b.key}>
                <span className={`swatch line ${b.key}`} /> <strong>{shown[b.key]}</strong>{" "}
                <span className="hint">{b.label}</span>
              </div>
            ))}
          </div>
        )}
      </div>
      <div className="trend-axis" aria-hidden>
        {points.map((p, i) => (
          <span key={p.at}>{labelled(i) && <span>{label(p.at)}</span>}</span>
        ))}
      </div>
    </div>
  );
}
