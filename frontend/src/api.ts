import type { Agreement, Creator, DealTerms, Frame, Snapshot } from "./chat-state";
import { ApiError, friendlyError } from "./errors.ts";

export { ApiError };

type Action = { conversation_id: string; action_id: string };
export type InboxItem = {
  id: string; brand_name: string; state: string;
  amount?: string | null; amount_kind?: "agreed" | "offer" | "brand" | null; product_only?: boolean; score?: number;
  last_activity_at?: string | null;
  /** The failed turn the creator can retry from the inbox. */
  retry_action_id?: string | null;
};
type Outreach = { creator_id: string; brand_name: string; message: string };

/** Live stream state: connected, retrying after a drop, or still down after several retries. */
export type Connection = "live" | "reconnecting" | "lost";
export const LOST_AFTER = 5;

export type ApprovalChoice = "approve" | "reject" | "instruct";
export type Approval = {
  id: string;
  revision: number;
  conversation_id: string;
  brand_name: string;
  candidate: { amount: string; terms: DealTerms } | {
    publication_date: string;
    content_language: "es" | "en";
    category: string;
    product: string;
    amount: string;
    payment_days: number;
    organic_only: true;
    no_exclusivity: true;
  };
  source: string;
  reasons: string[];
  created_at?: string;
  expires_at: string;
  action: "offer" | "close";
  guidance_prompt: string | null;
};

type RightsPolicy = { percentage: number; maximum_days: number };

export type Settings = {
  rates: Record<string, [string, string]>;
  paid_usage: RightsPolicy;
  exclusivity: RightsPolicy;
  bundle: { minimum_units: number; maximum_discount_percentage: number } | null;
  maximum_net_days: number;
  content_languages: ("en" | "es")[];
  blocked_categories: string[];
  needs_approval: string[];
  minimum_lead_days: number;
  content_after_license?: string;
  voice: { tone: "warm" | "direct"; length: "concise" | "standard"; emoji: boolean; note: string };
};
export type SettingsView = {
  creator_id: string;
  version: number;
  settings: Settings;
  blocked_category_options: string[];
  approval_options: string[];
  active_deals?: { category: string; brand: string; start_date?: string | null; end_date?: string | null }[];
};
export type Outcomes = {
  deals: (Agreement & { brand_name: string })[];
  summary: {
    contracted_cash: string; comparable_count: number; excluded_count: number; weighted_ratio: string | null;
    cash_uplift?: string | null; cash_uplift_count?: number;
  };
};
export type Activity = {
  id: number;
  type: "filtered" | "countered" | "escalated" | "closed" | "declined" | "cancel_requested" | "question";
  conversation_id: string;
  brand_name: string;
  created_at: string | null;
  amount?: string | null;
  category?: string | null;
  /** A brand question the agent could not answer and noted for the creator. */
  note?: string | null;
};

export type NegotiationApi = {
  creators: () => Promise<Creator[]>;
  inbox: (creator: string, filtered?: boolean) => Promise<InboxItem[]>;
  approvals: (creator: string) => Promise<Approval[]>;
  settings: (creator: string) => Promise<SettingsView>;
  saveSettings: (creator: string, version: number, settings: Settings) => Promise<SettingsView>;
  outcomes: (creator: string) => Promise<Outcomes>;
  activity: (creator: string) => Promise<Activity[]>;
  decide: (creator: string, approval: Approval, action: ApprovalChoice, key: string, instruction?: string) => Promise<Action>;
  snapshot: (id: string) => Promise<Snapshot>;
  start: (outreach: Outreach, key: string) => Promise<Action>;
  reply: (id: string, message: string, key: string) => Promise<Action>;
  retry: (id: string, action: string, key: string) => Promise<Action>;
  confirm: (id: string, offer: string, key: string) => Promise<Action>;
  requestScope: (id: string, offer: string, key: string) => Promise<Action>;
  firmOffer: (id: string, revision: string, key: string) => Promise<Action>;
  watch: (snapshot: Snapshot, publish: (event: Frame) => void, status: (value: Connection) => void) => () => void;
};


/** Ordinary requests give up after this long; the event stream is not bounded by it. */
export const REQUEST_DEADLINE_MS = 15_000;

type Fetcher = (input: string, init: RequestInit) => Promise<Response>;
type SendOptions = { fetcher?: Fetcher; deadline?: number };

class Timeout extends Error {}

async function within<T>(fetcher: Fetcher, path: string, init: RequestInit, deadline: number): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), deadline);
  try {
    const response = await fetcher("/api" + path, { ...init, signal: controller.signal });
    // Headers can arrive long before the body. Keep the signal live through decoding.
    if (!response.ok) {
      const problem = await response.json().catch((error) => {
        if (controller.signal.aborted) throw error;
        return null;
      });
      throw new ApiError(friendlyError(response.status, problem?.error?.message), response.status);
    }
    return await response.json() as T;
  } catch (error) {
    if (controller.signal.aborted) throw new Timeout();
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

/**
 * One API call, bounded by ``deadline``. A write that times out may still have committed: it is
 * sent once more with the same idempotency key, which returns the committed result instead of
 * acting twice. Only then does the caller see an error, so a busy state always clears.
 */
export async function send<T>(
  path: string, body?: object, key?: string, actor?: string, method = key ? "POST" : "GET",
  { fetcher = fetch, deadline = REQUEST_DEADLINE_MS }: SendOptions = {},
): Promise<T> {
  const headers = new Headers();
  const csrf = typeof document === "undefined" ? undefined : document.cookie
    .split("; ").find((cookie) => cookie.startsWith("__Host-dealroom-csrf="))?.split("=")[1];
  if (csrf && !["GET", "HEAD", "OPTIONS"].includes(method)) headers.set("X-CSRF-Token", csrf);
  if (body) headers.set("Content-Type", "application/json");
  if (key) headers.set("Idempotency-Key", key);
  if (actor) headers.set("X-Dealroom-Actor", actor);
  const init: RequestInit = { method, headers, body: body ? JSON.stringify(body) : undefined };
  for (let attempt = 0; ; attempt++) {
    try {
      return await within<T>(fetcher, path, init, deadline);
    } catch (error) {
      if (error instanceof ApiError) throw error;
      if (error instanceof Timeout && key && attempt === 0) continue;
      throw new ApiError(friendlyError(0), 0);
    }
  }
}

const request = <T>(path: string, body?: object, key?: string, actor?: string, method?: string) =>
  send<T>(path, body, key, actor, method);

export const api: NegotiationApi = {
  creators: () => request("/creators"),
  inbox: (creator, filtered) => request(`/creators/${creator}/inbox?filtered=${!!filtered}`, undefined, undefined, creator),
  approvals: (creator) => request(`/creators/${creator}/approvals`, undefined, undefined, creator),
  settings: (creator) => request(`/creators/${creator}/settings`, undefined, undefined, creator),
  saveSettings: (creator, version, settings) =>
    request(`/creators/${creator}/settings`, { version, settings }, undefined, creator, "PUT"),
  outcomes: (creator) => request(`/creators/${creator}/outcomes`, undefined, undefined, creator),
  activity: (creator) => request(`/creators/${creator}/activity`, undefined, undefined, creator),
  decide: (creator, approval, action, key, instruction) => request(
    `/creators/${creator}/approvals/${approval.id}/decision`, { action, revision: approval.revision, instruction }, key, creator,
  ),
  snapshot: (id) => request(`/conversations/${id}`),
  start: (outreach, key) => request("/conversations", outreach, key),
  reply: (id, message, key) => request(`/conversations/${id}/messages`, { message }, key),
  confirm: (id, offer, key) => request(`/conversations/${id}/confirm`, { offer_id: offer }, key, "brand"),
  requestScope: (id, offer, key) => request(`/conversations/${id}/scope-alternative`, { offer_id: offer }, key, "brand"),
  firmOffer: (id, revision, key) => request(`/conversations/${id}/firm-offer`, { revision_id: revision }, key, "brand"),
  retry: (id, action, key) => request(`/conversations/${id}/actions/${action}/retry`, undefined, key),
  watch: (snapshot, publish, status) => {
    const target = snapshot.pending_action_id;
    let last = snapshot.last_event_id;
    let source: EventSource | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;
    let failures = 0;
    const stop = () => {
      stopped = true;
      clearTimeout(retry);
      source?.close();
    };
    // Reconnects itself from the last frame seen, so resuming never depends on the
    // browser or a proxy carrying the Last-Event-ID header.
    const open = () => {
      const query = new URLSearchParams({ after: String(last) });
      if (target) query.set("action_id", target);
      source = new EventSource(`/api/conversations/${snapshot.id}/events?${query}`);
      source.onopen = () => {
        failures = 0;
        status("live");
      };
      // Backs off from 0.5 s to 8 s and keeps trying. After LOST_AFTER failures in a row the
      // page says the connection is lost, so a brand is not left watching "Reconnecting…".
      source.onerror = () => {
        source?.close();
        if (stopped) return;
        failures += 1;
        status(failures >= LOST_AFTER ? "lost" : "reconnecting");
        retry = setTimeout(open, Math.min(500 * 2 ** (failures - 1), 8000));
      };
      source.onmessage = (message) => {
        const frame = JSON.parse(message.data) as Frame;
        last = Math.max(last, frame.id);
        publish(frame);
        if (frame.action_id === target && (frame.type === "reply.done" || frame.type === "failed")) {
          stop();
          status("live");
        }
      };
    };
    open();
    return stop;
  },
};
