import { useEffect, useState, type ReactNode } from "react";
import type { Activity, NegotiationApi, Outcomes } from "./api";
import { fieldNames, ScopeComparison } from "./scope-comparison";
import { categoryName, clock, count, dayLabel, multiple, usd } from "./terms-display";

export function requestError(error: unknown) {
  return error instanceof Error ? error.message : "That didn't go through. Try again.";
}

export function CreatorData<T>({ creator, fetchData, label, children }: {
  creator: string; fetchData: (creator: string) => Promise<T>; label: string;
  children: (data: T, reload: () => void) => ReactNode;
}) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const reload = () => {
    setData(undefined);
    setError("");
    setAttempt((current) => current + 1);
  };
  // biome-ignore lint/correctness/useExhaustiveDependencies: A retry reruns the same fetch even when the creator stays the same.
  useEffect(() => {
    let active = true;
    fetchData(creator).then((value) => {
      if (active) setData(value);
    }).catch((failure) => {
      if (active) setError(requestError(failure));
    });
    return () => { active = false; };
  }, [creator, fetchData, attempt]);
  if (error) return <div className="notice" role="alert">{error}<button type="button" className="secondary" onClick={reload}>Retry</button></div>;
  if (data === undefined) return <p role="status">Loading {label}…</p>;
  return children(data, reload);
}

type ViewProps = { client: NegotiationApi; creator: string; onOpen: (id: string) => void };
type Deal = Outcomes["deals"][number];

/** "Offer USD 800.00 → closed USD 2,000.00 · 2.5×", the line the creator reads first. */
export function upliftLine(deal: Deal) {
  const comparison = deal.comparison;
  if (deal.terms?.noncash_description) return "Product-only collaboration";
  if (!comparison?.first_amount) return `Closed at ${usd(deal.amount)} · no opening cash offer recorded`;
  const ratio = comparison.ratio ? ` · ${multiple(comparison.ratio)}` : "";
  return `Offer ${usd(comparison.first_amount)} → closed ${usd(deal.amount)}${ratio}`;
}

function scopeNote(deal: Deal) {
  const comparison = deal.comparison;
  if (comparison?.status === "changed_scope" && comparison.changes.length) {
    return `Scope changed since the first offer: ${comparison.changes.map(({ field }) => (fieldNames[field] ?? field).toLowerCase()).join(", ")}.`;
  }
  if (comparison?.status === "unknown_scope") return "The first offer did not say enough about scope to compare like for like.";
  return null;
}

export function CreatorOutcomes({ client, creator, onOpen }: ViewProps) {
  return <>
    <h1>Deal outcomes</h1>
    <CreatorData creator={creator} fetchData={client.outcomes} label="outcomes">
      {({ summary, deals }) => deals.length === 0 ? <p>No closed agreements yet.</p> : <>
        <dl className="outcome-metrics">
          <div><dt>Contracted cash</dt><dd>{usd(summary.contracted_cash)}
            <small>{count(deals.length, "closed deal")}</small></dd></div>
          <div><dt>Median uplift over first offers</dt><dd>{summary.cash_uplift ? multiple(summary.cash_uplift) : "None yet"}
            <small>{count(summary.cash_uplift_count ?? 0, "deal")} with an opening cash offer</small></dd></div>
          <div><dt>Same-scope uplift</dt><dd>{summary.weighted_ratio ? multiple(summary.weighted_ratio) : "None yet"}
            <small>{summary.comparable_count} kept the opening scope · {summary.excluded_count} changed it</small></dd></div>
        </dl>
        <ul className="outcome-list">
          {deals.map((deal) => {
            const note = scopeNote(deal);
            return <li key={deal.id}>
              <div className="workspace-actions">
                <button className="inbox-link" type="button" onClick={() => onOpen(deal.conversation_id)}>{deal.brand_name}</button>
                <strong>{deal.terms?.noncash_description ? "Product only" : usd(deal.amount)}</strong>
              </div>
              <p className="uplift-line">{upliftLine(deal)}</p>
              {note && <p className="deal-footnote">{note}</p>}
              <ScopeComparison comparison={deal.comparison} />
            </li>;
          })}
        </ul>
      </>}
    </CreatorData>
  </>;
}

type Entry = { key: string; rows: Activity[]; text: string; conversation: string; brand: string; at: string | null };

function describe(row: Activity, repeats: number) {
  const amount = row.amount ? ` at ${usd(row.amount)}` : "";
  switch (row.type) {
    case "closed": return `Closed${amount}`;
    case "countered": return repeats > 1 ? `Countered ${repeats} times, latest${amount}` : `Countered${amount}`;
    case "escalated": return "Asked for your OK";
    case "cancel_requested": return "Asked to cancel the agreement";
    case "question": return `Noted a question for you: “${row.note ?? ""}”`;
    case "declined": return row.category ? `Declined, blocked category (${categoryName(row.category).toLowerCase()})` : "Declined";
    default: return "Filtered";
  }
}

/** Groups the log by day and folds repeats: one line per run of the same action on one brand,
 * and one line for a run of filtered messages. Rows arrive newest first. */
export function activityDays(rows: Activity[], now = new Date()) {
  const days: { label: string; entries: Entry[] }[] = [];
  for (const row of rows) {
    const label = row.created_at ? dayLabel(row.created_at, now) : "Earlier";
    let day = days.at(-1);
    if (!day || day.label !== label) {
      day = { label, entries: [] };
      days.push(day);
    }
    const last = day.entries.at(-1);
    // Each noted question is its own line: folding would hide all but one.
    const sameRun = last && last.rows[0].type === row.type && row.type !== "question"
      && (row.type === "filtered" || last.conversation === row.conversation_id);
    if (sameRun && last) last.rows.push(row);
    else day.entries.push({ key: String(row.id), rows: [row], text: "", conversation: row.conversation_id, brand: row.brand_name, at: row.created_at });
  }
  for (const day of days) for (const entry of day.entries) {
    const first = entry.rows[0];
    entry.text = first.type === "filtered" && entry.rows.length > 1
      ? `Filtered ${count(entry.rows.length, "message")} without replying`
      : describe(first, entry.rows.length);
  }
  return days;
}

export function CreatorActivity({ client, creator, onOpen }: ViewProps) {
  return <>
    <h1>Activity</h1>
    <p className="view-lead">What the agent did on your behalf, newest first.</p>
    <CreatorData creator={creator} fetchData={client.activity} label="activity">
      {(rows) => rows.length === 0 ? <p>No negotiation activity yet.</p> : activityDays(rows).map((day) =>
        <section key={day.label} className="activity-day" aria-label={day.label}>
          <h2>{day.label}</h2>
          <ul className="inbox">
            {day.entries.map((entry) => {
              const brands = [...new Set(entry.rows.map((row) => row.brand_name))];
              return <li key={entry.key}>
                <span>
                  <strong className={`activity-kind activity-${entry.rows[0].type}`}>{entry.text}</strong>
                  {" · "}
                  {brands.length > 1
                    ? <span>{brands.join(", ")}</span>
                    : <button className="inbox-link" type="button" onClick={() => onOpen(entry.conversation)}>{entry.brand}</button>}
                </span>
                {entry.at && <small><time dateTime={entry.at}>{clock(entry.at)}</time></small>}
              </li>;
            })}
          </ul>
        </section>)}
    </CreatorData>
  </>;
}
