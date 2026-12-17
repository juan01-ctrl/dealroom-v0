import { useCallback, useEffect, useRef, useState } from "react";
import { categoryName, deliverableNames, usageCoverage, usd } from "./terms-display";
import type { Approval, ApprovalChoice, NegotiationApi } from "./api";

const reasonCopy: Record<string, string> = {
  dedicated_video: "Dedicated video requires creator approval.",
  below_floor: "The fee is below the configured floor.",
  short_lead_time: "The publication date has a short lead time.",
  content_language: "The requested language is outside the creator’s usual policy.",
  payment_terms: "The payment window exceeds the creator’s limit.",
  product_only: "Product-only deals need explicit approval.",
  single_story: "A standalone Story needs approval because the rate card prices Stories in sets.",
  dietary_supplement: "Dietary supplements require creator approval.",
  paid_usage_limit: "The usage period exceeds the creator’s limit.",
  exclusivity_limit: "The exclusivity period exceeds the creator’s limit.",
  category_review: "The product category could not be confirmed. Check the brand's message before approving.",
  adjacent_exclusivity: "The category is next to one under an active exclusive. Confirm it does not conflict.",
};

function guidanceAmount(text: string): number | null {
  const match = text.replace(/(\d)[,](\d{3})/g, "$1$2").match(/(?:usd|us\$|\$)?\s*(\d+(?:\.\d{1,2})?)/i);
  return match ? Number(match[1]) : null;
}

// Examples drawn from each creator's own rate card, so the hint never names a format they don't sell.
const guidanceExample: Record<string, string> = {
  lucia: "Offer USD 1,000 if they add a set of Stories",
  tomas: "Offer them USD 8,500 if the date moves a week later",
};

const expiryFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

export function ApprovalQueue({ creator, client, onOpen, onDecided, refreshKey = 0 }: {
  creator: string; client: NegotiationApi; onOpen: (id: string) => void; onDecided?: () => void;
  /** Changes when the inbox re-reads itself: the queue picks up new decisions in place. */
  refreshKey?: number;
}) {
  const [items, setItems] = useState<Approval[] | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [awaitingRevision, setAwaitingRevision] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const currentRead = useRef(0);
  const noticeRef = useRef<HTMLParagraphElement>(null);
  // The card that had focus is gone once a decision is sent; move focus to the confirmation.
  useEffect(() => { if (notice) noticeRef.current?.focus(); }, [notice]);

  // Keeps expiry reminders current while the queue stays open.
  useEffect(() => {
    const tick = window.setInterval(() => setNow(Date.now()), 60_000);
    return () => window.clearInterval(tick);
  }, []);
  const pendingWrite = useRef<{ signature: string; key: string }>();

  const refresh = useCallback(async () => {
    const read = ++currentRead.current;
    try {
      const rows = await client.approvals(creator);
      if (read === currentRead.current) {
        setItems(rows);
        if (rows.some((item) => item.conversation_id === awaitingRevision)) setAwaitingRevision(null);
      }
    } catch (failure) {
      if (read === currentRead.current) {
        setError(failure instanceof Error ? failure.message : "Could not load decisions.");
      }
    }
  }, [client, creator, awaitingRevision]);

  useEffect(() => {
    void refresh();
    return () => { currentRead.current += 1; };
  }, [refresh]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: Only an inbox refresh tick triggers this read.
  useEffect(() => {
    if (refreshKey && !busy) void refresh();
    // Only the inbox's tick re-reads here; a decision in flight re-reads when it ends.
  }, [refreshKey]);

  useEffect(() => {
    if (!awaitingRevision) return;
    const poll = window.setInterval(() => void refresh(), 2000);
    const timeout = window.setTimeout(() => setAwaitingRevision(null), 20000);
    return () => { window.clearInterval(poll); window.clearTimeout(timeout); };
  }, [awaitingRevision, refresh]);

  async function send(item: Approval, action: ApprovalChoice, instruction?: string) {
    if (busy) return;
    setBusy(item.id);
    setError("");
    setNotice("");
    const signature = JSON.stringify([item.id, action, instruction]);
    if (pendingWrite.current?.signature !== signature) pendingWrite.current = { signature, key: crypto.randomUUID() };
    try {
      await client.decide(creator, item, action, pendingWrite.current.key, instruction);
      pendingWrite.current = undefined;
      setItems((previous) => previous?.filter((row) => row.id !== item.id) ?? []);
      setNotice("Decision sent.");
      // The agent finishes the reply in the background: re-read the inbox now and once it has.
      onDecided?.();
      window.setTimeout(() => onDecided?.(), 3000);
      if (action === "instruct") setAwaitingRevision(item.conversation_id);
      await refresh();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Could not send the decision.");
      await refresh();
    } finally {
      setBusy(null);
    }
  }

  return <section aria-labelledby="creator-decisions" className="decisions">
    <div className="decisions-heading">
      <h2 id="creator-decisions">Decisions{!!items?.length && <span className="tab-count attention">{items.length}</span>}</h2>
      <button type="button" className="secondary" onClick={() => { setError(""); void refresh(); }}>Refresh decisions</button>
    </div>
    {notice && <p role="status" tabIndex={-1} ref={noticeRef} className="decision-notice">{notice}</p>}
    {error && <p role="alert">{error}</p>}
    {items === null && !error && <p role="status">Loading decisions…</p>}
    {items?.length === 0 && <p>No decisions need your review.</p>}
    {items?.map((item) => <ApprovalCard creator={creator} now={now} key={item.id} item={item} busy={busy !== null} send={send} onOpen={onOpen} />)}
  </section>;
}

const HOUR = 3_600_000;

/** A visible reminder once a pending decision has less than a day left. */
export function ExpiryReminder({ expiresAt, now }: { expiresAt: string; now: number }) {
  const left = Date.parse(expiresAt) - now;
  if (!Number.isFinite(left) || left > 24 * HOUR) return null;
  const text = left <= 0 ? "Expired. The brand will need a fresh offer."
    : left < HOUR ? "Expires in less than an hour."
    : `Expires in ${Math.floor(left / HOUR)} hour${Math.floor(left / HOUR) === 1 ? "" : "s"}.`;
  return <p className="expiry-reminder" role="status">{text}</p>;
}

function ApprovalCard({ creator, item, busy, send, onOpen, now }: {
  creator: string;
  item: Approval;
  now: number;
  busy: boolean;
  onOpen: (id: string) => void;
  send: (item: Approval, action: ApprovalChoice, instruction?: string) => Promise<void>;
}) {
  const [guidance, setGuidance] = useState("");
  const [confirmLow, setConfirmLow] = useState(false);
  const candidate = item.candidate;
  const terms = "terms" in candidate ? candidate.terms : {
    ...candidate, paid_usage_days: 0, exclusivity_days: 0, usage_channel: null, usage_territory: null,
    deliverables: [{ code: "youtube_dedicated_video", quantity: 1 }],
  };

  return <article className="approval-card">
    <div className="approval-heading"><h3>{item.brand_name}</h3><strong>{candidate.amount === "0.00" ? "Product only" : usd(candidate.amount)}</strong></div>
    <small>Pending · {item.action === "close" ? "Agreement approval" : "Offer approval"}
      {item.created_at && <> · <time dateTime={item.created_at}>{expiryFormat.format(new Date(item.created_at))}</time></>}
    </small>
    <blockquote>{item.source}</blockquote>
    <dl className="approval-terms">
      <div><dt>Deliverables</dt><dd>{terms.deliverables.map((line) => `${line.quantity} × ${deliverableNames[line.code] ?? line.code}`).join(", ")}</dd></div>
      <div><dt>Publication</dt><dd>{terms.publication_date} · {terms.content_language === "es" ? "Spanish" : "English"}</dd></div>
      <div><dt>Category</dt><dd>{categoryName(terms.category)}</dd></div>
      <div><dt>Rights and payment</dt><dd>
        {terms.paid_usage_days ? `${terms.paid_usage_days} days of paid usage (${terms.usage_channel}, ${terms.usage_territory})${usageCoverage(terms.usage_deliverables)}` : "Organic only"}
        {" · "}{terms.exclusivity_days ? `${terms.exclusivity_days} days of exclusivity` : "No exclusivity"} · Net {terms.payment_days}
      </dd></div>
    </dl>
    <ul>{item.reasons.map((reason) => <li key={reason}>{reasonCopy[reason] ?? reason}</li>)}</ul>
    <p>Expires {expiryFormat.format(new Date(item.expires_at))}. {item.action === "close"
      ? "Approval records this exact agreement."
      : "Approval also lets the brand close this offer at this price or higher. A lower price or any change comes back to you."}</p>
    <ExpiryReminder expiresAt={item.expires_at} now={now} />
    {item.guidance_prompt && <p>{item.guidance_prompt}</p>}
    <div className="approval-actions">
      <button type="button" className="secondary" onClick={() => onOpen(item.conversation_id)}>Open conversation</button>
      <button type="button" disabled={busy} onClick={() => void send(item, "approve")}>{item.action === "close" ? "Approve agreement" : "Approve offer"}</button>
      <button type="button" className="secondary" disabled={busy} onClick={() => void send(item, "reject")}>{item.action === "close" ? "Reject agreement" : "Reject offer"}</button>
    </div>
    {item.action === "offer" && <form onSubmit={(event) => {
      event.preventDefault();
      const amount = guidanceAmount(guidance);
      if (amount !== null && amount < Number(candidate.amount) && !confirmLow) {
        setConfirmLow(true);
        return;
      }
      setConfirmLow(false);
      if (guidance.trim()) void send(item, "instruct", guidance.trim());
    }}>
      <label>Guidance<textarea maxLength={1000} value={guidance} placeholder={guidanceExample[creator] ?? "Offer a counter amount, or say what to change"}
        onChange={(event) => { setGuidance(event.target.value); setConfirmLow(false); }} /></label>
      {confirmLow && <p role="alert" className="guidance-warning">
        This is below the {usd(candidate.amount)} on the table. Send it anyway?
      </p>}
      <button type="submit" className="secondary" disabled={busy || !guidance.trim()}>{confirmLow ? "Send anyway" : "Send guidance"}</button>
    </form>}
  </article>;
}
