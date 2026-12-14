import assert from "node:assert/strict";
import test from "node:test";
import { parseRoute, routeHref, type Route } from "../src/routes.ts";

test("each view parses from its path", () => {
  assert.deepEqual(parseRoute("/"), { name: "start" });
  assert.deepEqual(parseRoute("/creator/lucia"), { name: "creator", slug: "lucia", section: "Inbox" });
  assert.deepEqual(parseRoute("/creator/lucia/settings/"), { name: "creator", slug: "lucia", section: "Settings" });
  assert.deepEqual(parseRoute("/creator/lucia/outcomes"), { name: "creator", slug: "lucia", section: "Outcomes" });
  assert.deepEqual(parseRoute("/creator/lucia/activity"), { name: "creator", slug: "lucia", section: "Activity" });
  assert.deepEqual(parseRoute("/chat/abc"), { name: "chat", id: "abc" });
  assert.deepEqual(parseRoute("/chat/abc", "?as=tomas&fake"), { name: "chat", id: "abc", as: "tomas" });
});

test("unknown paths are not found", () => {
  for (const path of ["/nope", "/creator", "/creator/lucia/inbox", "/creator/lucia/bogus", "/creator/lucia/settings/x",
    "/chat", "/chat/a/b", "/chat/%E0%A4%A"]) {
    assert.deepEqual(parseRoute(path), { name: "not-found" }, path);
  }
});

test("links shared before routes still open their chat", () => {
  assert.deepEqual(parseRoute("/", "?conversation=abc&fake"), { name: "chat", id: "abc", legacy: true });
  assert.equal(routeHref(parseRoute("/", "?conversation=abc&fake"), "?conversation=abc&fake"), "/chat/abc?fake");
});

test("hrefs round-trip and keep the fake client", () => {
  const routes: Route[] = [
    { name: "start" },
    { name: "creator", slug: "lucia", section: "Inbox" },
    { name: "creator", slug: "lucia", section: "Activity" },
    { name: "chat", id: "a b", as: "tomas" },
  ];
  for (const route of routes) {
    const href = routeHref(route, "?fake&as=ignored");
    const url = new URL(href, "http://x");
    assert.ok(url.searchParams.has("fake"), href);
    assert.deepEqual(parseRoute(url.pathname, url.search), route, href);
  }
  assert.equal(routeHref({ name: "creator", slug: "lucia", section: "Settings" }), "/creator/lucia/settings");
  assert.equal(routeHref({ name: "chat", id: "x" }, "?fake=1"), "/chat/x?fake=1");
});
