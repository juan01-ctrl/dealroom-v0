import type { components } from "./api.generated";
import type { Agreement, Creator, DealTerms, Frame, Snapshot } from "./chat-state";
import { ApiError, friendlyError } from "./errors.ts";

export { ApiError };

type Schema = components["schemas"];
type OptionalFields<T, K extends keyof T> = Omit<T, K> & Partial<Pick<T, K>>;
type Action = Schema["Action"];
type Outreach = Schema["NewChat"];

export type InboxItem = OptionalFields<Schema["InboxView"], "amount" | "product_only" | "score">;
/** Live stream state: connected, retrying after a drop, or still down after several retries. */
export type Connection = "live" | "reconnecting" | "lost";
export const LOST_AFTER = 5;

export type ApprovalChoice = Schema["DecisionInput"]["action"];
export type Approval = Omit<OptionalFields<Schema["PendingApproval"], "created_at">, "candidate"> & {
  candidate: (Omit<OptionalFields<Schema["ScopedOffer"], "reasons">, "terms"> & { terms: DealTerms }) | Schema["DedicatedOffer"];
};
export type Settings = OptionalFields<Schema["Settings"], "content_after_license">;
export type SettingsView = Omit<Schema["SettingsView"], "settings" | "blocked_category_options" | "approval_options"> & {
  settings: Settings;
  blocked_category_options: NonNullable<Schema["SettingsView"]["blocked_category_options"]>;
  approval_options: NonNullable<Schema["SettingsView"]["approval_options"]>;
};
export type Outcomes = {
  deals: (Agreement & Pick<Schema["DealOutcome"], "brand_name">)[];
  summary: OptionalFields<Schema["OutcomeSummary"], "cash_uplift_count">;
};
export type Activity = Schema["ActivityItem"];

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
    const response = await fetcher(`/api${path}`, { ...init, signal: controller.signal });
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
    `/creators/${creator}/approvals/${approval.id}/decision`, { action, revision: approval.revision, instruction } satisfies Schema["DecisionInput"], key, creator,
  ),
  snapshot: (id) => request(`/conversations/${id}`),
  start: (outreach, key) => request("/conversations", outreach, key),
  reply: (id, message, key) => request(`/conversations/${id}/messages`, { message } satisfies Schema["NewMessage"], key),
  confirm: (id, offer, key) => request(`/conversations/${id}/confirm`, { offer_id: offer } satisfies Schema["ConfirmInput"], key, "brand"),
  requestScope: (id, offer, key) => request(`/conversations/${id}/scope-alternative`, { offer_id: offer } satisfies Schema["ConfirmInput"], key, "brand"),
  firmOffer: (id, revision, key) => request(`/conversations/${id}/firm-offer`, { revision_id: revision } satisfies Schema["FirmOfferInput"], key, "brand"),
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
