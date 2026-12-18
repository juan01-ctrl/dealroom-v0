import type { components } from "./api.generated";

type Schema = components["schemas"];
export type Creator = Schema["Creator"];
type MessageKind = "message" | "holding" | "activity";
export type Message = { id: number; role: "brand" | "agent"; text: string; kind?: MessageKind; created_at?: string | null };

export type DealTerms = {
  deliverables: { code: string; quantity: number }[];
  publication_date: string | null;
  category: string | null;
  content_language: "en" | "es" | null;
  paid_usage_days: number | null;
  usage_territory?: string | null;
  usage_channel?: string | null;
  usage_deliverables?: string[] | null;
  exclusivity_days: number | null;
  payment_days: number | null;
  noncash_description?: string | null;
};
export type ScopeValue = string | number | DealTerms["deliverables"] | null;
export type Comparison = {
  status: "comparable" | "changed_scope" | "unknown_scope" | "missing_baseline" | "pending" | "product_only";
  first_amount: string | null;
  current_amount: string | null;
  delta: string | null;
  ratio: string | null;
  changes: { field: string; before: ScopeValue; after: ScopeValue }[];
  unknown_fields: string[];
};

export type Deal = {
  close_blocker?: string | null;
  policy_stale?: boolean;
  comparison?: Comparison | null;
  status: string;
  reschedule_after?: string | null;
  rejected_product?: { category?: string | null; words?: string | null } | null;
  offer_id?: string | null;
  revision_id?: string | null;
  unresolved?: string[];
  terms: DealTerms;
  brand: { first_amount: string | null; latest_amount: string | null; product_only: boolean };
  quote: {
    total: string;
    content_subtotal: string;
    paid_usage: string;
    exclusivity: string;
    lines?: { code: string; quantity: number; amount: string }[];
    bundle_discount_percentage?: string;
    negotiated_discount?: string;
    offer_terms?: DealTerms | null;
  } | null;
  scope_alternative?: { total: string; offer_terms?: DealTerms | null } | null;
  defaults: string[];
  valid_until: string | null;
  /** Content notes from the brief, in the brand's own words; never priced. */
  brief_notes?: string[] | null;
};

export type Agreement = {
  comparison?: Comparison | null;
  id: string;
  conversation_id: string;
  lineage_id: string;
  parent_agreement_id: string | null;
  terms: DealTerms;
  amount: string;
  currency: "USD";
  created_at: string;
};
/** The step a running turn is on (audit plan 4.3): the brand sees it while the reply is prepared. */
export type Phase = "reading" | "pricing" | "writing" | "checking";

export type Snapshot = {
  id: string;
  creator_id: string;
  brand_name: string;
  messages: Message[];
  last_event_id: number;
  pending_action_id: string | null;
  failed_action_id: string | null;
  phase?: Phase | null;
  waiting_for_creator?: boolean;
  approval_expires_at?: string | null;
  approval_expired?: boolean;
  deal?: Deal | null;
  agreement?: Agreement | null;
  parent_agreement?: Agreement | null;
  current_agreement_id?: string | null;
  current_agreement_conversation_id?: string | null;
  active_amendment_conversation_id?: string | null;
  confirmable?: boolean;
  firm_offer_available?: boolean;
};

export type Frame = { id: number; action_id: string } & (
  | { type: "reply.delta"; data: { message_id: number; offset: number; text: string; kind?: MessageKind } }
  | { type: "agreement.closed"; data: { agreement: Agreement } }
  | { type: "deal.updated"; data: Deal }
  | { type: "reply.done"; data: { message_id: number } }
  | { type: "approval.waiting"; data: { expires_at?: string } }
  | { type: "phase"; data: { phase: Phase } }
  | { type: "thinking" | "failed"; data: Record<string, never> }
);

export function applyFrame(state: Snapshot, frame: Frame): Snapshot {
  if (frame.id <= state.last_event_id) return state;
  const next = { ...state, last_event_id: frame.id };
  if (frame.type === "deal.updated") {
    const deal = frame.data;
    next.deal = deal;
    // A replay from an older server without an eligibility result must wait for the snapshot.
    const eligible = deal.close_blocker === null && !deal.policy_stale && !state.agreement;
    next.confirmable = eligible && deal.status === "quoted" && !!deal.offer_id
      && deal.offer_id === deal.revision_id && !!deal.valid_until && Date.parse(deal.valid_until) > Date.now();
    next.firm_offer_available = eligible && (next.confirmable || deal.status === "awaiting_review")
      && !!deal.revision_id && !!(deal.brand.latest_amount || deal.brand.product_only)
      && !deal.defaults.length && !deal.unresolved?.length;
  }
  if (frame.type === "agreement.closed") {
    next.agreement = frame.data.agreement;
    next.current_agreement_id = frame.data.agreement.id;
    next.current_agreement_conversation_id = frame.data.agreement.conversation_id;
    next.waiting_for_creator = false;
    next.approval_expires_at = null;
    next.approval_expired = false;
    next.confirmable = false;
    next.firm_offer_available = false;
  }
  if (frame.type === "reply.delta") {
    const { message_id, text, kind } = frame.data;
    const current = state.messages.find((message) => message.id === message_id);
    next.messages = current
      ? state.messages.map((message) => message.id === message_id
        ? { ...message, text: message.text + text }
        : message)
      : [...state.messages, { id: message_id, role: "agent", text, kind }];
  }
  if (frame.type === "thinking") {
    next.pending_action_id = frame.action_id;
    next.failed_action_id = null;
    next.phase = null;
    next.waiting_for_creator = false;
    next.approval_expires_at = null;
    next.approval_expired = false;
    next.confirmable = false;
    next.firm_offer_available = false;
  }
  if (frame.type === "approval.waiting") {
    next.waiting_for_creator = true;
    next.approval_expires_at = frame.data.expires_at;
    next.approval_expired = false;
  }
  if (frame.type === "phase" && frame.action_id === next.pending_action_id) next.phase = frame.data.phase;
  if (frame.action_id === state.pending_action_id) {
    if (frame.type === "failed") next.failed_action_id = frame.action_id;
    if (frame.type === "reply.done" || frame.type === "failed") {
      next.pending_action_id = null;
      next.phase = null;
    }
  }
  return next;
}
