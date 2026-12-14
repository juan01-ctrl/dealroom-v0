import type { Deal } from "./chat-state";
import { ScopeComparison } from "./scope-comparison";
import { ExtraBadge } from "./extras";
import { categoryName, deliverableNames, usageCoverage, usd } from "./terms-display";

const statusNames: Record<string, string> = {
  quoted: "Offer sent", awaiting_review: "Awaiting creator review", clarifying: "Clarifying",
  declined: "Declined", withdrawn: "Withdrawn", filtered: "Filtered",
};

function Term({ label, children }: { label: string; children: React.ReactNode }) {
  return <div><dt>{label}</dt><dd>{children}</dd></div>;
}

const endings: Record<string, string> = {
  declined: "The creator's agent declined this request, so nothing was offered.",
  withdrawn: "The brand withdrew from this negotiation.",
};

/** A finished conversation shows how it ended, not a sheet of terms that will never be filled. */
function Ended({ deal, viewer, onNewChat }: { deal: Deal; viewer: "brand" | "creator"; onNewChat?: () => void }) {
  const filtered = deal.status === "filtered";
  if (filtered && viewer === "brand") {
    // The sender of spam learns nothing about how it was classified.
    return <aside aria-label="Deal sheet" className="deal-sheet">
      <h2>Deal sheet</h2>
      <p className="deal-status">Message received</p>
      <p>Terms appear here once the creator's agent replies with an offer.</p>
    </aside>;
  }
  return <aside aria-label="Deal sheet" className="deal-sheet deal-ended">
    <h2>Deal sheet</h2>
    <p className="deal-status">{statusNames[deal.status] ?? deal.status}</p>
    <p>{filtered ? "The agent filtered this message as spam or nonsense and did not reply." : endings[deal.status]}</p>
    {deal.status === "declined" && deal.terms.category && viewer === "creator" &&
      <p className="deal-footnote">Blocked category: {categoryName(deal.terms.category)}.</p>}
    {onNewChat && <button type="button" onClick={onNewChat}>Start a new conversation</button>}
  </aside>;
}

export function DealSheet({ deal, onScopeRequest, requestDisabled, viewer = "brand", onNewChat }: {
  deal?: Deal | null;
  onScopeRequest?: () => void;
  requestDisabled?: boolean;
  viewer?: "brand" | "creator";
  onNewChat?: () => void;
}) {
  if (deal && ["declined", "withdrawn", "filtered"].includes(deal.status)) {
    return <Ended deal={deal} viewer={viewer} onNewChat={onNewChat} />;
  }
  const alternative = deal?.quote && !deal.policy_stale ? deal.scope_alternative : null;
  const scope = alternative?.offer_terms;
  const terms = deal?.quote?.offer_terms ?? deal?.terms;
  return <aside aria-label="Deal sheet" className="deal-sheet">
    <h2>Deal sheet</h2>
    {!deal || !terms ? <p>Terms will appear as the conversation develops.</p> : <div aria-live="polite">
      <p className="deal-status">{deal.policy_stale ? "Creator settings changed. A new offer is required." : statusNames[deal.status] ?? deal.status}</p>
      {deal.quote && <p className="deal-total">{usd(deal.quote.total)}</p>}
      <dl>
        <Term label="Brand offer">{deal.brand.product_only ? "Product only" : deal.brand.latest_amount ? usd(deal.brand.latest_amount) : "Pending"}</Term>
        {terms.deliverables.length > 0 && <Term label="Deliverables">
          <ul>{terms.deliverables.map((line) => {
            const priced = deal.quote?.lines?.find((item) => item.code === line.code);
            return <li key={line.code}>{line.quantity} × {deliverableNames[line.code] ?? line.code}
              {priced && <span className="deal-fee">{usd(priced.amount)}</span>}</li>;
          })}</ul>
        </Term>}
        {terms.publication_date && <Term label="Publication">{terms.publication_date}</Term>}
        {terms.content_language && <Term label="Content language">{terms.content_language === "es" ? "Spanish" : "English"}</Term>}
        {terms.category && <Term label="Category">{categoryName(terms.category)}</Term>}
        <Term label="Paid usage">
          {terms.paid_usage_days
            ? `${terms.paid_usage_days} days · ${terms.usage_territory ?? "territory pending"} · ${terms.usage_channel ?? "channel pending"}${usageCoverage(terms.usage_deliverables)}`
            : terms.paid_usage_days === 0 || deal.defaults.includes("paid_usage_days") ? "Organic only" : "Pending"}
          {deal.quote && deal.quote.paid_usage !== "0.00" && <span className="deal-fee">{usd(deal.quote.paid_usage)}</span>}
        </Term>
        <Term label="Exclusivity">
          {terms.exclusivity_days ? `${terms.exclusivity_days} days` : terms.exclusivity_days === 0 || deal.defaults.includes("exclusivity_days") ? "None" : "Pending"}
          {deal.quote && deal.quote.exclusivity !== "0.00" && <span className="deal-fee">{usd(deal.quote.exclusivity)}</span>}
        </Term>
        <Term label="Payment">
          {terms.payment_days !== null && terms.payment_days !== undefined ? `Net ${terms.payment_days}` : deal.defaults.includes("payment_days") ? "Net 30" : "Pending"}
        </Term>
        {deal.quote?.bundle_discount_percentage && deal.quote.bundle_discount_percentage !== "0" &&
          <Term label="Bundle discount">{deal.quote.bundle_discount_percentage}%</Term>}
        {deal.quote?.negotiated_discount && <Term label="Negotiated discount">−{usd(deal.quote.negotiated_discount)}</Term>}
        {deal.brief_notes && deal.brief_notes.length > 0 && <Term label="Content notes">
          <ul>{deal.brief_notes.map((note) => <li key={note}>“{note}”</li>)}</ul>
        </Term>}
      </dl>
      {deal.defaults.length > 0 && <p className="deal-footnote">Unspecified rights and payment terms are proposed defaults.</p>}
      {deal.valid_until && <p className="deal-footnote">Valid until {new Date(deal.valid_until).toLocaleString()}.</p>}
      {alternative && scope && <section aria-label="Alternative scope" className="scope-alternative">
        <h3>Alternative scope <ExtraBadge /></h3>
        <strong>{usd(alternative.total)}</strong>
        <ul>{scope.deliverables.map((line) => <li key={line.code}>
          {line.quantity} × {deliverableNames[line.code] ?? line.code}
        </li>)}</ul>
        <p>{scope.paid_usage_days
          ? `${scope.paid_usage_days} days of ${scope.usage_channel === "whitelisted" ? "whitelisting" : "paid usage"} · ${scope.usage_territory}`
          : "Organic use only"}</p>
        <p>{scope.exclusivity_days ? `${scope.exclusivity_days} days of exclusivity` : "No exclusivity"}</p>
        {onScopeRequest
          ? <button type="button" className="secondary" disabled={requestDisabled} onClick={onScopeRequest}>Request this scope</button>
          : <p className="deal-footnote">Send the revised scope in chat for a new offer.</p>}
      </section>}
      <ScopeComparison comparison={deal.comparison} />
    </div>}
  </aside>;
}
