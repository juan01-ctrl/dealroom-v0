import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { Message, Phase } from "./chat-state";
import { clock, dayLabel } from "./terms-display";

const NEAR_BOTTOM = 160;

function nearBottom() {
  const page = document.documentElement;
  return page.scrollHeight - (window.scrollY + window.innerHeight) < NEAR_BOTTOM;
}

/** The composer when there is one, so the reader sees the reply and where to answer it. */
function bottomOf(end: HTMLElement | null) {
  return document.querySelector<HTMLElement>(".composer") ?? end;
}

function reducedMotion() {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
}

const PHASE_LABELS: Record<Phase, string> = {
  reading: "Reading your message…",
  pricing: "Working out the terms…",
  writing: "Writing the reply…",
  checking: "Checking the reply against the creator's rules…",
};

// A reply arrives whole, once verified (audit plan 4.3); it is shown at a reading pace.
const CHARACTERS_PER_FRAME = 6;

/** A new reply, revealed a few characters a frame. Screen readers get the whole text at once. */
function Revealed({ text, onProgress }: { text: string; onProgress: () => void }) {
  const [shown, setShown] = useState(() => reducedMotion() ? text.length : 0);
  useEffect(() => {
    if (shown >= text.length) return;
    const frame = requestAnimationFrame(() => {
      setShown((count) => Math.min(text.length, count + CHARACTERS_PER_FRAME));
      onProgress();
    });
    return () => cancelAnimationFrame(frame);
  }, [shown, text, onProgress]);
  if (shown >= text.length) return <p>{text}</p>;
  return <p>
    <span className="visually-hidden">{text}</span>
    <span aria-hidden="true">{text.slice(0, shown)}</span>
  </p>;
}

/** The message list. It follows new replies while the reader is at the bottom, and offers a
 * jump to the newest reply when they have scrolled up to read something earlier. */
export function Conversation({ id, messages, thinking, phase = null, agentLabel }: {
  id: string; messages: Message[]; thinking: boolean; phase?: Phase | null; agentLabel: string;
}) {
  const end = useRef<HTMLDivElement>(null);
  const following = useRef(true);
  const seen = useRef(new Map<number, string>());
  const [unseen, setUnseen] = useState(false);
  // Replies already there when a conversation opens are shown whole; later ones are revealed.
  const opened = useRef<{ id: string; known: Set<number>; revealed: Set<number> } | null>(null);
  if (opened.current?.id !== id) {
    opened.current = { id, known: new Set(messages.map((message) => message.id)), revealed: new Set() };
  }
  for (const message of messages) {
    if (message.role === "agent" && message.kind !== "activity" && !opened.current.known.has(message.id)) {
      opened.current.revealed.add(message.id);
    }
    opened.current.known.add(message.id);
  }
  const keepUp = useCallback(() => {
    if (following.current) bottomOf(end.current)?.scrollIntoView?.({ block: "end" });
  }, []);

  // Streamed replies arrive without a time until the next snapshot; stamp them when first seen.
  for (const message of messages) {
    if (!message.created_at && !seen.current.has(message.id)) seen.current.set(message.id, new Date().toISOString());
  }

  useEffect(() => {
    const track = () => {
      following.current = nearBottom();
      if (following.current) setUnseen(false);
    };
    window.addEventListener("scroll", track, { passive: true });
    return () => window.removeEventListener("scroll", track);
  }, []);

  // Opening a conversation starts at its newest message.
  // biome-ignore lint/correctness/useExhaustiveDependencies: The chat and message changes deliberately retrigger scrolling.
  useLayoutEffect(() => {
    following.current = true;
    setUnseen(false);
    bottomOf(end.current)?.scrollIntoView?.({ block: "end" });
  }, [id]);

  const last = messages.at(-1);
  const signature = `${messages.length}:${last?.text.length ?? 0}:${thinking}`;
  // biome-ignore lint/correctness/useExhaustiveDependencies: The chat and message changes deliberately retrigger scrolling.
  useEffect(() => {
    if (following.current) bottomOf(end.current)?.scrollIntoView?.({ block: "end", behavior: reducedMotion() ? "auto" : "smooth" });
    else setUnseen(true);
  }, [signature]);

  let previousDay = "";
  return <>
    <ol className="messages" aria-label="Conversation">
      {messages.map((item) => {
        const at = item.created_at ?? seen.current.get(item.id) ?? null;
        const day = at ? dayLabel(at) : previousDay;
        const heading = day && day !== previousDay ? day : null;
        previousDay = day;
        const row = item.kind === "activity"
          ? <li key={item.id} className="activity">{item.text}</li>
          : <li key={item.id} className={item.role}>
            {item.role === "agent" && <span className="avatar agent-avatar" aria-hidden="true"><span className="message-mark" /></span>}
            <div className="message-content">
              <span className="message-author">{item.role === "brand" ? "Brand" : agentLabel}
                {at && <time className="message-time" dateTime={at}>{clock(at)}</time>}</span>
              {opened.current?.revealed.has(item.id)
                ? <Revealed text={item.text} onProgress={keepUp} />
                : <p>{item.text}</p>}
            </div>
          </li>;
        return heading
          ? [<li key={`day-${item.id}`} className="day-divider"><span>{heading}</span></li>, row]
          : row;
      })}
      {thinking && <li className="agent typing">
        <span className="avatar agent-avatar" aria-hidden="true"><span className="message-mark" /></span>
        <div className="message-content" role="status">
          <span className="typing-dots" aria-hidden="true"><i /><i /><i /></span>
          <span className="typing-label">{phase ? PHASE_LABELS[phase] : "Thinking…"}</span>
        </div>
      </li>}
    </ol>
    <div ref={end} className="messages-end" />
    {unseen && <button type="button" className="new-reply" onClick={() => {
      following.current = true;
      setUnseen(false);
      bottomOf(end.current)?.scrollIntoView({ block: "end", behavior: reducedMotion() ? "auto" : "smooth" });
    }}>New reply ↓</button>}
  </>;
}
