import { useEffect, useRef } from "react";

export type Missing = "chat" | "creator" | "page";

const copy: Record<Missing, { title: string; body: string }> = {
  chat: {
    title: "This conversation doesn’t exist",
    body: "The link may be mistyped, or the conversation belongs to another workspace.",
  },
  creator: {
    title: "We couldn’t find that creator",
    body: "There’s no creator workspace at this address.",
  },
  page: {
    title: "Page not found",
    body: "Nothing lives at this address. It may have moved, or the link is incomplete.",
  },
};

export function NotFound({ kind, detail, backLabel, onBack }: {
  kind: Missing; detail?: string; backLabel: string; onBack: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  // Screen-reader and keyboard users land on the explanation, not on a stale control.
  // biome-ignore lint/correctness/useExhaustiveDependencies: Route changes refocus the heading even when it remains mounted.
  useEffect(() => heading.current?.focus(), [kind, detail]);
  const { title, body } = copy[kind];
  return <section className="not-found" aria-labelledby="not-found-title">
    <div className="not-found-mark" aria-hidden="true">
      <span className="not-found-code">404</span>
      <span className="avatar agent-avatar"><span className="message-mark" /></span>
    </div>
    <h1 id="not-found-title" ref={heading} tabIndex={-1}>{title}</h1>
    <p>{body}</p>
    {detail && <p className="not-found-detail"><code>{detail}</code></p>}
    <button type="button" onClick={onBack}>{backLabel}</button>
  </section>;
}
