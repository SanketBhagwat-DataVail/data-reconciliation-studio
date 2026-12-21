// The validation report of a migration: made to be printed or saved as a PDF. It repeats
// what the latest run of each table found, with the evidence behind it. It is not a sign-off.

import type { Migration } from "./api";
import { groupByArea, headline, hiddenNote, needsAttention } from "./overview";
import { BucketBadge, Legend, ProgressBar } from "./progress";
import { Button, Icon, num, useMe, when } from "./ui";
import { itemFindings, limitWords, matchPct } from "./wording";

/** Print in the light theme, whatever the screen uses. */
function print() {
  const root = document.documentElement;
  const before = root.dataset.theme;
  root.dataset.theme = "light";
  const restore = () => {
    if (before) root.dataset.theme = before;
    else delete root.dataset.theme;
    window.removeEventListener("afterprint", restore);
  };
  window.addEventListener("afterprint", restore);
  window.print();
}

export function Report({ m }: { m: Migration }) {
  const me = useMe();
  const s = m.summary;
  const attention = needsAttention(m.items);
  const limited = m.items.filter((i) => i.limits.length > 0);
  return (
    <>
      <div className="toolbar spaced no-print">
        <p className="sub">Built from the latest run of each table. To save it as a PDF, choose “Save as PDF” when you print.</p>
        <Button variant="primary" className="push" onClick={print}>
          <Icon name="print" /> Print or save as PDF
        </Button>
      </div>
      <article className="report panel">
        <header>
          <p className="report-kind">Data validation report</p>
          <h1>{m.name}</h1>
          <p>
            {m.source_label} <Icon name="arrow" /> {m.target_label}
          </p>
          {m.description && <p>{m.description}</p>}
          <p className="hint">
            Prepared {when(new Date().toISOString())}
            {me && ` by ${me}`}
          </p>
        </header>

        <h2>Conclusion</h2>
        <p className="hero-line">{headline(m)}</p>
        <ProgressBar counts={s.counts} size="lg" />
        <Legend counts={s.counts} />
        <p>
          {num(s.rows_compared)} rows were compared one by one. {num(s.rows_different)} have a difference: changed, missing
          or extra, including differences within the agreed limits.
        </p>
        {m.hidden_items > 0 && <p>{hiddenNote(m.hidden_items)}</p>}

        {attention.length > 0 && (
          <>
            <h2>Open issues</h2>
            <ol>
              {attention.map((i) => (
                <li key={i.item_id}>
                  <strong>{i.title}.</strong> {itemFindings(i).join(" ")}
                </li>
              ))}
            </ol>
          </>
        )}

        <h2>Results by table</h2>
        <table className="grid compact">
          <thead>
            <tr>
              <th>Table</th>
              <th>Business area</th>
              <th className="num">Source rows</th>
              <th className="num">Target rows</th>
              <th className="num">Rows that match</th>
              <th>Result</th>
              <th>Checked</th>
            </tr>
          </thead>
          <tbody>
            {groupByArea(m.items).flatMap(([area, items]) =>
              items.map((i) => (
                <tr key={i.item_id}>
                  <td>{i.title}</td>
                  <td>{area}</td>
                  <td className="num">{num(i.last_run?.source_rows)}</td>
                  <td className="num">{num(i.last_run?.target_rows)}</td>
                  <td className="num">{i.rows ? matchPct(i.rows.match_pct) : "—"}</td>
                  <td>
                    <BucketBadge item={i} />
                  </td>
                  <td className="small">{i.last_run ? when(i.last_run.started_at) : "—"}</td>
                </tr>
              )),
            )}
          </tbody>
        </table>

        {limited.length > 0 && (
          <>
            <h2>Limits of the comparison</h2>
            <ul>
              {limited.map((i) => (
                <li key={i.item_id}>
                  <strong>{i.title}:</strong> {i.limits.map(limitWords).join("; ")}
                </li>
              ))}
            </ul>
          </>
        )}

        <h2>Evidence</h2>
        <p>Both sides were read where they are; nothing was copied to compare it. Each run and its settings stay in the app.</p>
        <table className="grid compact evidence-table">
          <thead>
            <tr>
              <th>Table</th>
              <th>Compared</th>
              <th>Key</th>
              <th>Table versions</th>
              <th>Run</th>
            </tr>
          </thead>
          <tbody>
            {m.items
              .filter((i) => i.last_run)
              .map((i) => (
                <tr key={i.item_id}>
                  <td>{i.title}</td>
                  <td className="mono small wrap-any">
                    {i.source_table}
                    <br />
                    {i.target_table}
                  </td>
                  <td className="mono small wrap-any">{i.join_keys.join(", ") || "—"}</td>
                  <td className="small">
                    {i.last_run!.source_version ?? "—"} / {i.last_run!.target_version ?? "—"}
                  </td>
                  <td className="mono small">{i.last_run!.run_id}</td>
                </tr>
              ))}
          </tbody>
        </table>

        <h2>How to read the results</h2>
        <dl className="meanings">
          <dt>Passed</dt>
          <dd>Compared fully, and any differences are within the agreed limits.</dd>
          <dt>Passed with limits</dt>
          <dd>Within the agreed limits, but the comparison itself had a limit, listed above.</dd>
          <dt>Failed</dt>
          <dd>More differences than the agreed limits allow.</dd>
          <dt>Couldn't compare</dt>
          <dd>The comparison stopped, so there is no answer yet.</dd>
          <dt>Not checked yet</dt>
          <dd>In scope, but not checked with its current settings.</dd>
        </dl>
      </article>
    </>
  );
}
