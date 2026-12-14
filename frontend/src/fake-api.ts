// In-memory NegotiationApi for unit tests and for running the UI without a backend
// (open the app with ?fake). It follows the same contract as the HTTP client: actions are
// accepted first, then replies and deal updates arrive as frames.
import type { NegotiationApi, Outcomes, SettingsView } from "./api.ts";
import { ApiError } from "./errors.ts";
import { applyFrame, type Agreement, type Deal, type Frame, type Snapshot } from "./chat-state.ts";

type Conversation = Snapshot & { frames: Frame[] };

const creators = [{ id: "lucia", name: "Lucía Ferraro" }, { id: "tomas", name: "Tomás Ibarra" }];

function quoteDeal(id: string, total: string, budget: string | null): Deal {
  const terms = {
    deliverables: [{ code: "instagram_reel", quantity: 1 }], publication_date: "2027-02-10",
    category: "fitness_apparel", content_language: "en" as const, paid_usage_days: 0,
    usage_territory: null, usage_channel: null, exclusivity_days: 0, payment_days: 30,
    brand_amount: budget, noncash_description: null,
  };
  return {
    status: "quoted", close_blocker: null, terms, unresolved: [], defaults: [],
    brand: { first_amount: budget, latest_amount: budget, product_only: false },
    evidence: {}, reply_language: "en", offer_id: id, revision_id: id,
    valid_until: new Date(Date.now() + 7 * 86400000).toISOString(),
    quote: {
      total, content_subtotal: total, paid_usage: "0.00", exclusivity: "0.00",
      bundle_discount_percentage: "0", offer_terms: terms,
    },
  } as unknown as Deal;
}

export function createFakeApi(): NegotiationApi & { conversations: Map<string, Conversation> } {
  const conversations = new Map<string, Conversation>();
  const agreements: (Agreement & { brand_name: string })[] = [];
  let sequence = 0;
  const next = () => String(++sequence);

  // Frames are stored for watch() and applied to the stored state, as the server persists them.
  function publishFrames(conversation: Conversation, frames: Frame[]) {
    let state: Snapshot = conversation;
    for (const frame of frames) state = applyFrame(state, frame);
    Object.assign(conversation, state, { frames: [...conversation.frames, ...frames] });
  }

  function emit(conversation: Conversation, action: string, text: string, extra: Frame[] = []) {
    const messageId = conversation.messages.length + 1;
    let id = conversation.last_event_id;
    publishFrames(conversation, [
      ...extra.map((frame) => ({ ...frame, id: ++id })),
      { id: ++id, action_id: action, type: "reply.delta", data: { message_id: messageId, offset: 0, text } },
      { id: ++id, action_id: action, type: "reply.done", data: { message_id: messageId } },
    ]);
  }

  function brandSays(conversation: Conversation, text: string) {
    conversation.messages = [...conversation.messages, { id: conversation.messages.length + 1, role: "brand", text }];
  }

  const settings: SettingsView = {
    creator_id: "lucia", version: 1, blocked_category_options: [], approval_options: [],
    settings: {
      rates: { instagram_reel: ["1200.00", "950.00"] }, paid_usage: { percentage: 30, maximum_days: 90 },
      exclusivity: { percentage: 25, maximum_days: 60 }, bundle: null, maximum_net_days: 30,
      content_languages: ["es", "en"], blocked_categories: [], needs_approval: [], minimum_lead_days: 0,
      voice: { tone: "warm", length: "concise", emoji: true, note: "" },
    },
  };

  return {
    conversations,
    creators: async () => creators,
    inbox: async (creator, filtered) => filtered ? [] : [...conversations.values()]
      .filter((conversation) => conversation.creator_id === creator)
      .map((conversation) => ({
        id: conversation.id, brand_name: conversation.brand_name, state: conversation.agreement ? "closed" : "quoted",
        amount: conversation.agreement?.amount ?? conversation.deal?.quote?.total ?? conversation.deal?.brand.latest_amount ?? null,
        amount_kind: conversation.agreement ? "agreed" as const : conversation.deal?.quote ? "offer" as const : "brand" as const,
        product_only: false, score: 100,
      })),
    approvals: async () => [],
    settings: async () => settings,
    saveSettings: async (_creator, version, values) => ({ ...settings, version: version + 1, settings: values }),
    outcomes: async (creator): Promise<Outcomes> => ({
      deals: agreements.filter((deal) => conversations.get(deal.conversation_id)?.creator_id === creator),
      summary: { contracted_cash: "0.00", comparable_count: 0, excluded_count: 0, weighted_ratio: null },
    }),
    activity: async () => [],
    decide: async (_creator, approval) => ({ conversation_id: approval.conversation_id, action_id: next() }),
    snapshot: async (id) => {
      const conversation = conversations.get(id);
      if (!conversation) throw new ApiError("Resource not found.", 404);
      const { frames, ...snapshot } = conversation;
      void frames;
      return structuredClone(snapshot);
    },
    start: async (outreach) => {
      const id = `conversation-${next()}`;
      const action = next();
      const budget = outreach.message.match(/USD\s*([\d,]+)/i)?.[1]?.replace(/,/g, "") ?? null;
      const conversation: Conversation = {
        id, creator_id: outreach.creator_id, brand_name: outreach.brand_name, messages: [], frames: [],
        last_event_id: 0, pending_action_id: action, failed_action_id: null, confirmable: false,
      };
      brandSays(conversation, outreach.message);
      conversations.set(id, conversation);
      emit(conversation, action, "Lucía's rate for an Instagram Reel is USD 1,200.", [{
        id: 0, action_id: action, type: "deal.updated", data: quoteDeal(action, "1200.00", budget ? `${budget}.00` : null),
      }]);
      return { conversation_id: id, action_id: action };
    },
    reply: async (id, message) => {
      const conversation = conversations.get(id)!;
      const action = next();
      brandSays(conversation, message);
      conversation.pending_action_id = action;
      emit(conversation, action, "Lucía's rate stays at USD 1,200 for this scope.");
      return { conversation_id: id, action_id: action };
    },
    retry: async (id) => ({ conversation_id: id, action_id: next() }),
    confirm: async (id, offer) => {
      const conversation = conversations.get(id)!;
      if (conversation.deal?.offer_id !== offer || conversation.agreement) throw new Error("This offer is no longer current.");
      const action = next();
      const agreement = {
        id: `agreement-${action}`, conversation_id: id, lineage_id: id, parent_agreement_id: null,
        terms: conversation.deal!.quote!.offer_terms!, amount: conversation.deal!.quote!.total, currency: "USD" as const,
        created_at: new Date().toISOString(),
      };
      agreements.push({ ...agreement, brand_name: conversation.brand_name });
      conversation.pending_action_id = action;
      emit(conversation, action, "Done, it's a deal! Final terms recorded.", [
        { id: 0, action_id: action, type: "agreement.closed", data: { agreement } },
      ]);
      return { conversation_id: id, action_id: action };
    },
    requestScope: async (id) => ({ conversation_id: id, action_id: next() }),
    firmOffer: async (id) => ({ conversation_id: id, action_id: next() }),
    watch: (snapshot, publish, status) => {
      const conversation = conversations.get(snapshot.id);
      const timer = setTimeout(() => {
        status("live");
        for (const frame of conversation?.frames ?? []) if (frame.id > snapshot.last_event_id) publish(frame);
      }, 0);
      return () => clearTimeout(timer);
    },
  };
}
