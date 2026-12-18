import { useEffect, useRef, useState } from "react";
import type { InboxItem, NegotiationApi } from "./api";
import { ApprovalQueue } from "./approval-queue";
import { requestError } from "./creator-views";
import { ago, count, usd } from "./terms-display";

const amountKinds: Record<string, string> = { agreed: "Agreed", offer: "Offer", brand: "Brand offer" };
const states: Record<string, string> = {
  queued: "Queued", running: "Agent replying", waiting: "Needs your decision", done: "Replied", failed: "Reply failed",
  quoted: "Offer sent", clarifying: "Asking for details", declined: "Declined", withdrawn: "Withdrawn",
  filtered: "Filtered", closed: "Closed",
};
const INBOX_REFRESH_MS = 10_000;
const needsYou = new Set(["waiting", "failed"]);
const finished = new Set(["closed", "declined", "withdrawn"]);

function tone(state: string) {
  if (needsYou.has(state)) return "attention";
  if (state === "closed") return "done";
  if (finished.has(state) || state === "filtered") return "ended";
  return "active";
}

function Row({ item, onOpen, onRetry, retrying, now }: {
  item: InboxItem; onOpen: (id: string) => void; onRetry: (item: InboxItem) => void; retrying: boolean; now: number;
}) {
  const attention = needsYou.has(item.state);
  return <li className={attention ? "inbox-row needs-you" : "inbox-row"}>
    <span className="inbox-main">
      <button className="inbox-link" type="button" onClick={() => onOpen(item.id)}>{item.brand_name}</button>
      {item.amount && <small className="inbox-amount">{amountKinds[item.amount_kind ?? "brand"]} {usd(item.amount)}</small>}
      {item.product_only && <small> · Product only</small>}
    </span>
    <span className="inbox-meta">
      <span className={`status-chip status-${tone(item.state)}`}>{states[item.state] ?? item.state}</span>
      {item.last_activity_at && <small><time dateTime={item.last_activity_at}>{ago(item.last_activity_at, now)}</time></small>}
      {item.state === "failed" && item.retry_action_id && <button className="secondary" type="button"
        disabled={retrying} aria-label={`Retry the reply to ${item.brand_name}`} onClick={() => onRetry(item)}>
        {retrying ? "Retrying…" : "Retry reply"}</button>}
    </span>
  </li>;
}

/** The creator's queue: decisions first, then open negotiations, finished deals folded away. */
export function CreatorInbox({ client, creator, onOpen }: {
  client: NegotiationApi; creator: string; onOpen: (id: string) => void;
}) {
  const [filtered, setFiltered] = useState(false);
  const [rows, setRows] = useState<InboxItem[] | null>(null);
  const [filteredCount, setFilteredCount] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  // A decision changes a row's status: re-read the list in place, without the loading state.
  const [revision, setRevision] = useState(0);
  const silent = useRef(false);
  const [now, setNow] = useState(() => Date.now());
  const [retrying, setRetrying] = useState<string | null>(null);
  const retryKeys = useRef(new Map<string, string>());

  // A failed turn is the creator's to restart too (audit plan 4.4, R6); the key makes a double
  // click or a retried request one retry.
  const retry = (item: InboxItem) => {
    const action = item.retry_action_id;
    if (!action || retrying) return;
    const key = retryKeys.current.get(action) ?? crypto.randomUUID();
    retryKeys.current.set(action, key);
    setRetrying(item.id);
    setError("");
    client.retry(item.id, action, key).then(() => {
      retryKeys.current.delete(action);
      silent.current = true;
      setRevision((value) => value + 1);
    }).catch((failure) => setError(requestError(failure))).finally(() => setRetrying(null));
  };

  useEffect(() => {
    const tick = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => window.clearInterval(tick);
  }, []);

  // The inbox keeps itself current (audit plan 4.4, R6): new brands, finished turns and new
  // decisions appear without a reload. It re-reads in place, and only while the tab is visible.
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const reread = () => {
      if (document.visibilityState !== "visible") return;
      silent.current = true;
      setRevision((value) => value + 1);
      setTick((value) => value + 1);
    };
    const timer = window.setInterval(reread, INBOX_REFRESH_MS);
    document.addEventListener("visibilitychange", reread);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", reread);
    };
  }, []);

  // biome-ignore lint/correctness/useExhaustiveDependencies: The refresh triggers are explicit so a decision does not start a duplicate fetch.
  useEffect(() => {
    let active = true;
    // A background re-read keeps the rows on screen and stays quiet if it fails: the next one
    // tries again, and a failed retry's message is not wiped while the creator reads it.
    const background = silent.current;
    if (!background) {
      setRows(null);
      setError("");
    }
    silent.current = false;
    client.inbox(creator, filtered).then((items) => {
      if (!active) return;
      setRows(items);
      if (filtered) setFilteredCount(items.length);
    }).catch((failure) => {
      if (active && !background) setError(requestError(failure));
    });
    if (!filtered) client.inbox(creator, true).then((items) => {
      if (active) setFilteredCount(items.length);
    }).catch(() => undefined);
    return () => { active = false; };
  }, [client, creator, filtered, attempt, revision]);

  const open = rows?.filter((item) => filtered || !finished.has(item.state)) ?? [];
  const done = filtered ? [] : rows?.filter((item) => finished.has(item.state)) ?? [];
  const waiting = open.filter((item) => needsYou.has(item.state)).length;

  return <>
    <h1>Creator inbox</h1>
    <ApprovalQueue client={client} creator={creator} onOpen={onOpen} refreshKey={tick} onDecided={() => {
      silent.current = true;
      setRevision((value) => value + 1);
    }} />
    <div className="inbox-toolbar">
      {/* biome-ignore lint/a11y/useSemanticElements: This is a named group of filter buttons in a toolbar. */}
      <div className="inbox-tabs" role="group" aria-label="Inbox filter">
        <button className="secondary" type="button" aria-pressed={!filtered} onClick={() => {
          // Clear the list in the same render, so the other tab's rows never show under this one.
          if (filtered) { setRows(null); setFiltered(false); }
        }}>
          Active{!filtered && rows && <span className="tab-count">{open.length}</span>}
        </button>
        <button className="secondary" type="button" aria-pressed={filtered} onClick={() => {
          if (!filtered) { setRows(null); setFiltered(true); }
        }}>
          Filtered{filteredCount !== null && <span className="tab-count">{filteredCount}</span>}
        </button>
      </div>
      <small>{filtered
        ? "Spam and nonsense the agent did not answer."
        : waiting ? `${count(waiting, "conversation")} need${waiting === 1 ? "s" : ""} you. Sorted by what needs action, then by offer strength.`
        : "Sorted by what needs action, then by offer strength."}</small>
    </div>
    {error && <div className="notice" role="alert"><span>{error}</span>
      <button className="secondary" type="button" onClick={() => setAttempt((value) => value + 1)}>Retry</button></div>}
    {!rows && !error && <p role="status">Loading inbox…</p>}
    {rows && open.length === 0 && <p>{filtered ? "No filtered conversations." : done.length ? "Nothing open right now." : "No brand conversations yet."}</p>}
    {open.length > 0 && <ul className="inbox">{open.map((item) => <Row key={item.id} item={item} onOpen={onOpen} onRetry={retry} retrying={retrying === item.id} now={now} />)}</ul>}
    {done.length > 0 && <details className="inbox-finished">
      <summary>Finished <span className="tab-count">{done.length}</span></summary>
      <ul className="inbox">{done.map((item) => <Row key={item.id} item={item} onOpen={onOpen} onRetry={retry} retrying={retrying === item.id} now={now} />)}</ul>
    </details>}
  </>;
}
