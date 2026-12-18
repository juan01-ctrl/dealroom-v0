import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { AgreementSummary } from "./agreement-summary";
import { DealSheet } from "./deal-sheet";
import { CreatorSettings } from "./creator-settings";
import { CreatorActivity, CreatorOutcomes } from "./creator-views";
import { CreatorInbox } from "./creator-inbox";
import { api, ApiError, send, type Connection, type NegotiationApi } from "./api";
import { ExtrasPanel } from "./extras";
import { Conversation } from "./conversation";
import { createFakeApi } from "./fake-api";
import { applyFrame, type Creator, type Snapshot } from "./chat-state";
import { NotFound, type Missing } from "./not-found";
import { parseRoute, routeHref, sameRoute, sections, type Route, type Section } from "./routes";
import "./styles.css";

// Enter sends; Shift+Enter inserts a newline. Clicking the submit button keeps its disabled guard.
function submitOnEnter(event: KeyboardEvent<HTMLTextAreaElement>) {
  if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
  event.preventDefault();
  const button = event.currentTarget.form?.querySelector<HTMLButtonElement>("button:not([type=button])");
  if (button && !button.disabled) button.click();
}

function messageOf(error: unknown) {
  return error instanceof Error ? error.message : "That didn't go through. Try again.";
}

/** The route in the address bar, with the tab a chat was opened from (kept in history state). */
function currentRoute(): Route {
  const route = parseRoute(location.pathname, location.search);
  const from = (history.state as { from?: Section } | null)?.from;
  return route.name === "chat" && from && sections.includes(from) ? { ...route, from } : route;
}

const missingChat = (failure: unknown) => failure instanceof ApiError && (failure.status === 404 || failure.status === 422);

function App({ client }: { client: NegotiationApi }) {
  const [creators, setCreators] = useState<Creator[]>([]);
  const [load, setLoad] = useState(0);
  const [loadingCreators, setLoadingCreators] = useState(true);
  const [route, setRoute] = useState(currentRoute);
  const [creator, setCreator] = useState("");
  const [brand, setBrand] = useState("");
  const [message, setMessage] = useState("");
  const [chat, setChat] = useState<Snapshot | null>(null);
  const [busy, setBusy] = useState(false);
  // A conversation being read, from a shared link or the creator's inbox: say so instead of
  // showing the start form or a page that seems not to react (audit plan 4.4).
  const [opening, setOpening] = useState(() => route.name === "chat");
  // The chat id the server said does not exist, so its route shows the not-found view.
  const [absent, setAbsent] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [needsSignIn, setNeedsSignIn] = useState(false);
  const [sessionRole, setSessionRole] = useState<string | null>(null);
  const signedIn = document.cookie.split("; ").some((cookie) =>
    cookie.startsWith("__Host-dealroom-csrf="));
  const [connection, setConnection] = useState<Connection>("live");
  const [reconnectNonce, setReconnectNonce] = useState(0);
  const pendingWrite = useRef<{ fingerprint: string; key: string }>();
  const requestId = useRef(0);
  const stream = useRef<Snapshot | null>(null);
  const routeRef = useRef(route);
  routeRef.current = route;

  // The view is derived from the URL: who is looking, which creator tab, which chat.
  const role = sessionRole ?? (route.name === "creator" ? route.slug : route.name === "chat" && route.as ? route.as : "brand");
  const section: Section = route.name === "creator" ? route.section : route.name === "chat" ? route.from ?? "Inbox" : "Inbox";
  const creatorViewing = route.name === "chat" && (sessionRole ? sessionRole !== "brand" : !!route.as);
  const routeChat = route.name === "chat" ? route.id : null;

  // Leaving a view abandons its in-flight reads and its messages.
  function enter(next: Route) {
    ++requestId.current;
    // Drop the chat on screen now, not in an effect, so a quick Back never mistakes it for the next one.
    if (next.name !== "chat" || next.id !== stream.current?.id) {
      stream.current = null;
      setChat(null);
    }
    setRoute(next);
    setBusy(false);
    setOpening(false);
    setError("");
    setConnection("live");
  }

  function navigate(next: Route, { replace = false } = {}) {
    const href = routeHref(next, location.search);
    const state = next.name === "chat" && next.from ? { from: next.from } : null;
    if (replace || href === location.pathname + location.search) history.replaceState(state, "", href);
    else history.pushState(state, "", href);
    if (sameRoute(next, routeRef.current)) setRoute(next);
    else enter(next);
  }

  // biome-ignore lint/correctness/useExhaustiveDependencies: The route and explicit refresh state control when this effect runs.
  useEffect(() => {
    // Shared before routes existed: /?conversation=<id> becomes /chat/<id>.
    if (route.name === "chat" && route.legacy) history.replaceState(null, "", routeHref(route, location.search));
    const back = () => enter(currentRoute());
    window.addEventListener("popstate", back);
    return () => window.removeEventListener("popstate", back);
  }, []);

  // biome-ignore lint/correctness/useExhaustiveDependencies: The route and explicit refresh state control when this effect runs.
  useEffect(() => {
    if (!signedIn) return;
    let active = true;
    void send<{ role: "brand" | "creator"; creator_id: string | null }>("/auth/me").then((principal) => {
      if (!active) return;
      const viewer = principal.creator_id ?? "brand";
      setSessionRole(viewer);
      if (viewer !== "brand" && routeRef.current.name === "start") {
        navigate({ name: "creator", slug: viewer, section: "Inbox" }, { replace: true });
      }
    }).catch((failure) => {
      if (!active) return;
      if (failure instanceof ApiError && failure.status === 401) setNeedsSignIn(true);
      else setError(messageOf(failure));
    });
    return () => { active = false; };
  }, [signedIn]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: The route and explicit refresh state control when this effect runs.
  useEffect(() => {
    let active = true;
    client.creators().then((people) => {
      if (!active) return;
      setCreators(people);
      setCreator((previous) => previous || people[0]?.id || "");
    }).catch((failure) => {
      if (!active) return;
      if (failure instanceof ApiError && failure.status === 401) setNeedsSignIn(true);
      else setError(messageOf(failure));
    }).finally(() => {
      if (active) setLoadingCreators(false);
    });
    return () => { active = false; };
  }, [client, load]);

  const viewer = route.name === "chat" ? route.as ?? null : null;
  // biome-ignore lint/correctness/useExhaustiveDependencies: The route and explicit refresh state control when this effect runs.
  useEffect(() => {
    if (!routeChat) return;
    // Already on screen: just written, or opened from a link inside the chat.
    if (stream.current?.id === routeChat) return;
    let active = true;
    const id = ++requestId.current;
    setChat(null);
    setOpening(true);
    client.snapshot(routeChat).then((snapshot) => {
      if (!active || requestId.current !== id) return;
      // A creator only reads their own conversations.
      if (viewer && snapshot.creator_id !== viewer) setAbsent(routeChat);
      else setChat(snapshot);
    }).catch((failure) => {
      if (!active || requestId.current !== id) return;
      if (missingChat(failure)) setAbsent(routeChat);
      else setError(messageOf(failure));
    }).finally(() => {
      if (requestId.current === id) setOpening(false);
    });
    return () => { active = false; };
  }, [client, load, routeChat, viewer]);

  const action = chat?.pending_action_id;
  const previousAgreement = !!(chat?.agreement && chat.current_agreement_id
    && chat.agreement.id !== chat.current_agreement_id);
  const canReschedule = chat?.deal?.status === "declined" && !!chat.deal.reschedule_after;
  // The creator passed on a product: the brand can still offer another one in this chat.
  const canOfferAnother = chat?.deal?.status === "declined" && !!chat.deal.rejected_product;
  const ended = !!chat?.active_amendment_conversation_id || previousAgreement
    || (chat?.deal?.status === "declined" && !canReschedule && !canOfferAnother)
    || chat?.deal?.status === "withdrawn";
  const amendmentComposer = role === "brand" && !!chat?.agreement && !ended;
  const chatId = chat?.id;
  const subscription = action || (chat?.waiting_for_creator ? "waiting" : null);
  stream.current = chat;
  // biome-ignore lint/correctness/useExhaustiveDependencies: The route and explicit refresh state control when this effect runs.
  useEffect(() => {
    if (!stream.current || !chatId || !subscription) return;
    setConnection("live");
    let active = true;
    let retry: ReturnType<typeof setTimeout>;
    const generation = requestId.current;
    const refresh = async () => {
      try {
        const latest = await client.snapshot(chatId);
        if (active && requestId.current === generation) {
          setConnection("live");
          setChat(latest);
        }
      } catch {
        if (active && requestId.current === generation) {
          setConnection("reconnecting");
          retry = setTimeout(refresh, 1000);
        }
      }
    };
    const stop = client.watch(stream.current, (frame) => {
      if (frame.action_id === action && frame.type === "reply.done") {
        setChat((current) => current?.id === chatId ? { ...current, confirmable: false, firm_offer_available: false } : current);
        void refresh();
        return;
      }
      setChat((current) => current?.id === chatId ? applyFrame(current, frame) : current);
    }, setConnection);
    return () => {
      active = false;
      clearTimeout(retry);
      stop();
    };
  }, [subscription, chatId, client, reconnectNonce]);

  const offerDeadline = chat?.deal?.status === "quoted" ? chat.deal.valid_until : null;
  useEffect(() => {
    if (!chatId || !offerDeadline) return;
    const deadline = Date.parse(offerDeadline);
    if (!Number.isFinite(deadline)) return;
    const timer = window.setTimeout(() => {
      setChat((current) => current?.id === chatId && current.deal?.status === "quoted"
        && current.deal.valid_until === offerDeadline
        ? { ...current, confirmable: false, firm_offer_available: false,
            deal: { ...current.deal, close_blocker: "expired" } }
        : current);
    }, Math.max(0, deadline - Date.now()));
    return () => window.clearTimeout(timer);
  }, [chatId, offerDeadline]);

  const approvalDeadline = chat?.waiting_for_creator ? chat.approval_expires_at : null;
  useEffect(() => {
    if (!chatId || !approvalDeadline) return;
    const deadline = Date.parse(approvalDeadline);
    if (!Number.isFinite(deadline)) return;
    const timer = window.setTimeout(() => {
      setChat((current) => current?.id === chatId && current.waiting_for_creator
        && current.approval_expires_at === approvalDeadline
        ? { ...current, waiting_for_creator: false, approval_expired: true, firm_offer_available: false }
        : current);
    }, Math.max(0, deadline - Date.now()));
    return () => window.clearTimeout(timer);
  }, [chatId, approvalDeadline]);

  // After starting a conversation, keyboard and screen-reader users land on it, not on a form that vanished.
  const focusConversation = useRef(false);
  useEffect(() => {
    if (!focusConversation.current || !chatId) return;
    focusConversation.current = false;
    document.getElementById("conversation-top")?.focus();
  }, [chatId]);

  function open(snapshot: Snapshot) {
    const current = routeRef.current;
    const same = current.name === "chat" && current.id === snapshot.id;
    setChat(snapshot);
    stream.current = snapshot;
    navigate(same ? current : { name: "chat", id: snapshot.id }, { replace: same });
  }

  async function write(operation: (key: string) => Promise<{ conversation_id: string }>, fingerprint: string, refreshOnConflict?: string) {
    if (busy) return;
    setBusy(true);
    setError("");
    const id = ++requestId.current;
    if (pendingWrite.current?.fingerprint !== fingerprint) {
      pendingWrite.current = { fingerprint, key: crypto.randomUUID() };
    }
    try {
      const result = await operation(pendingWrite.current.key);
      const snapshot = await client.snapshot(result.conversation_id);
      pendingWrite.current = undefined;
      if (requestId.current === id) {
        setMessage("");
        open(snapshot);
      }
    } catch (failure) {
      if (refreshOnConflict && failure instanceof ApiError && failure.status === 409 && requestId.current === id) {
        pendingWrite.current = undefined;
        const latest = await client.snapshot(refreshOnConflict).catch(() => null);
        if (latest && requestId.current === id) open(latest);
      }
      if (requestId.current === id) setError(messageOf(failure));
    } finally {
      if (requestId.current === id) setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const text = message.trim();
    if (!text || action || ended) return;
    if (chat) {
      void write((key) => client.reply(chat.id, text, key), JSON.stringify([chat.id, text]),
        amendmentComposer ? chat.id : undefined);
    } else if (creator && brand.trim()) {
      const outreach = { creator_id: creator, brand_name: brand.trim(), message: text };
      focusConversation.current = true;
      void write((key) => client.start(outreach, key), JSON.stringify(outreach));
    }
  }

  // Switching back to the brand returns to the brand's last page, as before routes existed.
  const brandRoute = useRef<Route>({ name: "start" });
  if (route.name === "start" || (route.name === "chat" && !route.as)) brandRoute.current = route;

  function changeRole(next: string) {
    navigate(next === "brand" ? brandRoute.current : { name: "creator", slug: next, section: "Inbox" });
  }

  function viewConversation(id: string) {
    navigate(role === "brand" ? { name: "chat", id } : { name: "chat", id, as: role, from: section });
  }

  function newChat() {
    setMessage("");
    setBrand("");
    navigate({ name: "start" });
  }

  // Not found: an unknown path, a creator slug that isn't listed, or a chat the server doesn't have.
  const slug = route.name === "creator" ? route.slug : viewer;
  const knownCreator = !slug || creators.some((person) => person.id === slug);
  const missing: Missing | null = route.name === "not-found" ? "page"
    : !loadingCreators && creators.length > 0 && !knownCreator ? "creator"
    : routeChat && absent === routeChat ? "chat"
    : null;
  const waitingForCreators = !!slug && loadingCreators;
  const creatorName = (id: string) => creators.find((person) => person.id === id)?.name;

  useEffect(() => {
    const name = role === "brand" ? null : creatorName(role);
    document.title = missing ? "Not found · Dealroom"
      : chat && routeChat ? `${chat.brand_name} · Dealroom`
      : route.name === "creator" && name ? `${name}: ${section} · Dealroom`
      : route.name === "start" ? "New conversation · Dealroom"
      : "Dealroom";
  });

  let content: ReactNode;
  if (missing) {
    const home = missing !== "creator" && slug && knownCreator;
    content = <NotFound kind={missing} detail={missing === "creator" ? slug ?? undefined : missing === "chat" ? routeChat ?? undefined : undefined}
      backLabel={home ? "Back to inbox" : "Back to start"}
      onBack={() => navigate(home ? { name: "creator", slug: slug!, section: "Inbox" } : { name: "start" })} />;
  } else if (waitingForCreators) {
    content = <p className="chat-status" role="status">Loading workspace…</p>;
  } else if (opening) {
    content = <p className="chat-status" role="status">Opening conversation…</p>;
  } else if (route.name === "creator" && section === "Settings") {
    content = <CreatorSettings key={role} client={client} creator={role} />;
  } else if (route.name === "creator" && section === "Outcomes") {
    content = <CreatorOutcomes key={role} client={client} creator={role} onOpen={viewConversation} />;
  } else if (route.name === "creator" && section === "Activity") {
    content = <CreatorActivity key={role} client={client} creator={role} onOpen={viewConversation} />;
  } else if (route.name === "creator") {
    content = <CreatorInbox key={role} client={client} creator={role} onOpen={viewConversation} />;
  } else if (chat) {
    const recipient = creatorName(chat.creator_id) ?? "creator";
    content = <>
      <div className="chat-heading" id="conversation-top" tabIndex={-1}>
        <div className="chat-identity">
          <span className="avatar brand-avatar" aria-hidden="true">{chat.brand_name.trim().slice(0, 1).toUpperCase()}</span>
          <div>
            <h1>{chat.brand_name}</h1>
            <p>To {recipient}</p>
          </div>
        </div>
        <div className="chat-actions">
          <a className="mobile-terms secondary-link" href="#conversation-terms">{chat.agreement ? "Agreement" : "Deal sheet"}</a>
          {creatorViewing
            ? <button className="secondary" type="button" onClick={() => navigate({ name: "creator", slug: role, section })}>{section === "Inbox" ? "Back to inbox" : `Back to ${section.toLowerCase()}`}</button>
            : <button className="secondary" type="button" disabled={busy} onClick={newChat}>New chat</button>}
        </div>
      </div>
      <div className="chat-body">
        {chat.parent_agreement && <div className="notice">
          <span>Amendment to a recorded agreement</span>
          <button className="secondary" type="button" onClick={() => void viewConversation(chat.parent_agreement!.conversation_id)}>
            {chat.parent_agreement.parent_agreement_id ? "Open previous agreement" : "Open original agreement"}
          </button>
        </div>}
        {previousAgreement && !!chat.current_agreement_conversation_id && <div className="notice">
          <span>This agreement has a newer recorded revision.</span>
          <button className="secondary" type="button" onClick={() => void viewConversation(chat.current_agreement_conversation_id!)}>
            Open current agreement
          </button>
        </div>}
        {chat.active_amendment_conversation_id && <div className="notice">
          <span>An amendment is open.</span>
          <button className="secondary" type="button" onClick={() => void viewConversation(chat.active_amendment_conversation_id!)}>
            Continue amendment
          </button>
        </div>}
        {chat.messages.length === 0 && <p className="chat-status" role="status">No messages yet. The conversation appears here as soon as it starts.</p>}
        <Conversation id={chat.id} messages={chat.messages} thinking={!!action && connection === "live"}
          phase={chat.phase ?? null} agentLabel={`${recipient.split(" ")[0]}'s agent`} />
        {!action && canReschedule &&
          <p className="chat-status" role="status">Send a publication date after {chat.deal?.reschedule_after} to continue.</p>}
        {!action && canOfferAnother && role === "brand" &&
          <p className="chat-status" role="status">Tell us about another product to continue.</p>}
        {!action && !canReschedule && !canOfferAnother && (chat.deal?.status === "declined" || chat.deal?.status === "withdrawn") && !chat.agreement &&
          <p className="chat-status" role="status">This conversation has ended.</p>}
        {!action && chat.waiting_for_creator && <p className="chat-status" role="status">Waiting for creator review.</p>}
        {!action && chat.approval_expired && <p className="chat-status" role="status">Creator review expired. Send a message to request a fresh offer.</p>}
        {subscription && connection === "reconnecting" && <p className="chat-status" role="status">Reconnecting…</p>}
        {subscription && connection === "lost" && <div className="notice" role="alert">
          <span>{action
            ? "Connection lost. Nothing you sent is lost: the reply is saved and appears when the connection returns."
            : "Connection lost. Updates appear here when the connection returns."}</span>
          <button type="button" className="secondary" onClick={() => {
            setConnection("reconnecting");
            setReconnectNonce((value) => value + 1);
          }}>Reconnect now</button>
        </div>}
        {chat.failed_action_id && <div className="notice">
          <span>Reply couldn’t be generated.</span>
          <button type="button" className="secondary" disabled={busy} onClick={() => {
            const id = chat.failed_action_id;
            if (id) void write((key) => client.retry(chat.id, id, key), JSON.stringify([chat.id, id]));
          }}>Retry reply</button>
        </div>}
        {role === "brand" && !ended && !chat.agreement && chat.deal?.close_blocker && <div className="notice">
          {chat.deal.close_blocker === "approval" ? "Waiting for your team's approval before confirmation."
            : chat.deal.close_blocker === "expired" ? "This offer expired. Ask for a fresh quote in chat."
            : "Resolve the open terms in chat before confirming."}
        </div>}
        {role === "brand" && !action && !ended && !chat.agreement && (chat.confirmable || chat.firm_offer_available) && <div className="confirmation-controls">
          {chat.confirmable && <button type="button" disabled={busy || !!message.trim()} onClick={() => {
            const offer = chat.deal?.offer_id;
            if (offer) void write((key) => client.confirm(chat.id, offer, key), JSON.stringify([chat.id, "confirm", offer]));
          }}>Confirm terms</button>}
          {chat.firm_offer_available && <button type="button" className="secondary" disabled={busy || !!message.trim()} onClick={() => {
            const revision = chat.deal?.revision_id;
            if (revision) void write((key) => client.firmOffer(chat.id, revision, key), JSON.stringify([chat.id, "firm", revision]));
          }}>Send firm offer</button>}
        </div>}
      </div>
      {role === "brand" && !ended && <form className="composer" onSubmit={submit}>
        <label>{chat.agreement ? "Proposed change" : "Message"}
          {chat.agreement && <small id="amendment-hint">Specify which deliverables your change covers. Your agreement stays in place until you confirm new terms.</small>}
          <textarea aria-describedby={amendmentComposer ? (error ? "amendment-hint amendment-error" : "amendment-hint") : undefined} value={message} maxLength={4000} onChange={(event) => setMessage(event.target.value)} onKeyDown={submitOnEnter} rows={2}
            placeholder={chat.agreement ? "Describe what you’d like to change…" : "Write a message…"} required />
        </label>
        {amendmentComposer && error && <p className="notice" id="amendment-error" role="alert">{error}</p>}
        <button type="submit" disabled={busy || !!action || !message.trim()}>{chat.agreement ? "Request amendment" : "Send message"}</button>
      </form>}
    </>;
  } else if (route.name === "chat") {
    content = null;
  } else {
    content = <>
      <div className="start-heading">
        <span className="avatar agent-avatar" aria-hidden="true"><span className="message-mark" /></span>
        <h1>Start a conversation</h1>
        <p>Write to a creator’s talent agent about a brand collaboration.</p>
      </div>
      {!creators.length && !error && <p role="status">{loadingCreators ? "Loading creators…" : "No creators available."}</p>}
      <form className="start-form" onSubmit={submit}>
        <div className="start-fields">
          <label>Creator<select value={creator} onChange={(event) => setCreator(event.target.value)} required>
            <option value="" disabled>Select a creator</option>
            {creators.map((person) => <option key={person.id} value={person.id}>{person.name}</option>)}
          </select></label>
          <label>Brand name<input value={brand} onChange={(event) => setBrand(event.target.value)} maxLength={100} required /></label>
        </div>
        <label>Outreach<textarea value={message} onChange={(event) => setMessage(event.target.value)} onKeyDown={submitOnEnter} maxLength={4000}
          placeholder="Share what you have in mind, including deliverables, timing, and budget." required /></label>
        <button type="submit" disabled={busy || !creator || !brand.trim() || !message.trim()}>Start conversation</button>
      </form>
    </>;
  }

  const alternativeAvailable = chat?.deal?.status === "quoted" && !chat.deal.policy_stale
    && !!chat.deal.valid_until && Date.parse(chat.deal.valid_until) > Date.now()
    && (chat.confirmable || chat.deal.close_blocker === "approval" || chat.deal.close_blocker === "choice");
  const showSheet = !missing && !!routeChat && chat && (role === "brand" || creatorViewing);
  const workspaceMode = missing ? "workspace-missing" : showSheet ? "workspace-chat"
    : role === "brand" ? "workspace-start" : "workspace-creator";
  return <div className={`workspace ${workspaceMode}`}>
    <a className="skip-link" href="#main-content">Skip to main content</a>
    <header className="app-header">
      <div className="app-identity">
        <span className="app-mark" aria-hidden="true"><span className="message-mark" /></span>
        <strong>Dealroom</strong>
        <span className="workspace-context">{role === "brand" ? "Brand workspace" : "Creator workspace"}</span>
      </div>
      <ExtrasPanel />
      {needsSignIn && <a href="/api/auth/login">Sign in</a>}
      {signedIn && <button type="button" onClick={() => {
        void send("/auth/logout", undefined, undefined, undefined, "POST")
          .then(() => location.assign("/"))
          .catch((failure) => setError(messageOf(failure)));
      }}>Sign out</button>}
      {!needsSignIn && !signedIn && <label><span className="view-as-text">View as</span><select value={knownCreator ? role : "brand"} onChange={(event) => changeRole(event.target.value)}>
        <option value="brand">Brand</option>
        {creators.map((person) => <option key={person.id} value={person.id}>{person.name}</option>)}
      </select></label>}
    </header>
    <div className="workspace-grid">
      <main id="main-content" tabIndex={-1}>
        {route.name === "creator" && !missing && !waitingForCreators && <nav aria-label="Creator workspace" className="inbox-tabs workspace-nav">
          {sections.map((name) => <button key={name} type="button" className="secondary" aria-current={section === name ? "page" : undefined}
            onClick={() => {
              if (section !== name) navigate({ name: "creator", slug: role, section: name });
            }}>{name}</button>)}
        </nav>}
        {error && !amendmentComposer && <div className="notice" role="alert"><span>{error}</span><button type="button" className="secondary" onClick={() => {
          setError("");
          setLoadingCreators(true);
          setLoad((current) => current + 1);
        }}>Try again</button></div>}
        {content}
      </main>
      {showSheet && <div className="terms-panel" id="conversation-terms" tabIndex={-1}>
        <a className="mobile-terms secondary-link" href="#conversation-top">Back to conversation</a>
        {chat.agreement ? <AgreementSummary agreement={chat.agreement} notes={chat.deal?.brief_notes} /> : <DealSheet
          deal={chat.deal}
          viewer={role === "brand" ? "brand" : "creator"}
          onNewChat={role === "brand" && !busy ? newChat : undefined}
          requestDisabled={busy || !!message.trim()}
          onScopeRequest={role === "brand" && alternativeAvailable && !ended && !action && chat.deal?.offer_id
            ? () => {
              const offer = chat.deal?.offer_id;
              if (offer) void write(
                (key) => client.requestScope(chat.id, offer, key),
                JSON.stringify([chat.id, "scope-alternative", offer]),
                chat.id,
              );
            } : undefined}
        />}
      </div>}
    </div>
  </div>;
}
const root = document.getElementById("root");
// ?fake runs the interface against the in-memory client, without a backend.
const client = new URLSearchParams(window.location.search).has("fake") ? createFakeApi() : api;
if (root) createRoot(root).render(<App client={client} />);
