// Every view has a URL: the brand start page, a creator's workspace tabs, and each chat.
// Pure parsing and formatting live here so they can be unit-tested without a browser.

export const sections = ["Inbox", "Settings", "Outcomes", "Activity"] as const;
export type Section = (typeof sections)[number];

export type Route =
  | { name: "start" }
  | { name: "creator"; slug: string; section: Section }
  /** `as` is the creator reading the chat; without it the brand is. `from` is the tab it was opened from. */
  | { name: "chat"; id: string; as?: string; from?: Section; legacy?: boolean }
  | { name: "not-found" };

/** Query parameters that belong to the session, not the view, and survive every navigation. */
const KEPT = ["fake"];

function decode(segment: string) {
  try {
    return decodeURIComponent(segment);
  } catch {
    return null;
  }
}

export function parseRoute(pathname: string, search = ""): Route {
  const query = new URLSearchParams(search);
  const parts = pathname.split("/").filter(Boolean).map(decode);
  if (parts.some((part) => part === null || part === "")) return { name: "not-found" };
  const [head, slug, extra, ...rest] = parts as string[];

  if (!head) {
    // Links shared before routes existed: /?conversation=<id>.
    const legacy = query.get("conversation");
    return legacy ? { name: "chat", id: legacy, legacy: true } : { name: "start" };
  }
  if (head === "creator" && slug && !rest.length) {
    if (!extra) return { name: "creator", slug, section: "Inbox" };
    const section = sections.find((name) => name !== "Inbox" && name.toLowerCase() === extra);
    return section ? { name: "creator", slug, section } : { name: "not-found" };
  }
  if (head === "chat" && slug && !extra) {
    const as = query.get("as");
    return as ? { name: "chat", id: slug, as } : { name: "chat", id: slug };
  }
  return { name: "not-found" };
}

/** The URL for a route, keeping session parameters (such as ?fake) from `current`. */
export function routeHref(route: Route, current = ""): string {
  const previous = new URLSearchParams(current);
  const query = new URLSearchParams();
  for (const key of KEPT) {
    const value = previous.get(key);
    if (value !== null) query.set(key, value);
  }
  let path = "/";
  if (route.name === "creator") {
    path = `/creator/${encodeURIComponent(route.slug)}`;
    if (route.section !== "Inbox") path += `/${route.section.toLowerCase()}`;
  } else if (route.name === "chat") {
    path = `/chat/${encodeURIComponent(route.id)}`;
    if (route.as) query.set("as", route.as);
  }
  const rest = query.toString().replace(/=(?=&|$)/g, "");
  return rest ? `${path}?${rest}` : path;
}

/** Same view, ignoring state that is not in the URL. */
export function sameRoute(a: Route, b: Route) {
  return routeHref(a) === routeHref(b);
}
