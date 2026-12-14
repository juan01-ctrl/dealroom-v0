import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { basename, join } from "node:path";
import { expect, test, type Page } from "@playwright/test";

const deal = (status: string, extra: object = {}) => ({
  status, stage: 0, defaults: [], valid_until: null, quote: null,
  brand: { first_amount: "5.00", latest_amount: "5.00", product_only: false },
  terms: { deliverables: [], publication_date: null, category: "betting_casinos", content_language: null,
    paid_usage_days: null, exclusivity_days: null, payment_days: null },
  ...extra,
});

async function open(
  page: Page, snapshot: object, creators = [{ id: "lucia", name: "Lucía Ferraro" }], origin = "http://127.0.0.1:4174",
) {
  await page.route(`${origin}/**`, async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/" || /^\/(chat|creator)\//.test(path)) return route.fulfill({ path: "dist/index.html" });
    if (path.startsWith("/assets/")) return route.fulfill({ path: join("dist/assets", basename(path)) });
    return route.fallback();
  });
  await page.route("**/api/creators", (route) => route.fulfill({ json: creators }));
  await page.route("**/api/conversations/chat", (route) => route.fulfill({ json: {
    id: "chat", brand_name: "Harbor", creator_id: "lucia", last_event_id: 1,
    pending_action_id: null, failed_action_id: null, ...snapshot,
  } }));
  await page.goto(`${origin}/chat/chat`);
}

test("messages show who wrote them and when, under a day break", async ({ page }) => {
  await open(page, { messages: [
    { id: 1, role: "brand", text: "Hello there.", created_at: "2026-12-01T10:00:00Z" },
    { id: 2, role: "agent", text: "Thanks for reaching out!", created_at: "2026-12-01T10:01:00Z" },
  ] });
  await expect(page.getByText("Lucía's agent")).toBeVisible();
  await expect(page.locator(".day-divider")).toHaveCount(1);
  await expect(page.locator("time.message-time")).toHaveCount(2);
});

test("a spam sender sees a neutral sheet, not that it was filtered", async ({ page }) => {
  await open(page, { messages: [{ id: 1, role: "brand", text: "BUY FOLLOWERS" }], deal: deal("filtered") });
  const sheet = page.getByRole("complementary", { name: "Deal sheet" });
  await expect(sheet.getByText("Message received")).toBeVisible();
  await expect(sheet.getByText("Filtered")).toHaveCount(0);
  await expect(sheet.getByText("USD 5.00")).toHaveCount(0);
});

test("a declined request ends with a way to start again", async ({ page }) => {
  await open(page, { messages: [
    { id: 1, role: "brand", text: "Betting brand here." },
    { id: 2, role: "agent", text: "We'll pass on this one." },
  ], deal: deal("declined") });
  await expect(page.getByText("This conversation has ended.")).toBeVisible();
  await expect(page.getByLabel("Message")).toHaveCount(0);
  await page.getByRole("button", { name: "Start a new conversation" }).click();
  await expect(page.getByRole("heading", { name: "Start a conversation" })).toBeVisible();
});

test("the agent's reply is announced with a typing indicator", async ({ page }) => {
  await page.route("**/api/conversations/chat/events?*", () => new Promise(() => undefined));
  await open(page, { pending_action_id: "job", messages: [{ id: 1, role: "brand", text: "Hi" }] });
  await expect(page.locator(".typing-dots")).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "Thinking…" })).toBeVisible();
});

test("the typing indicator names the step the turn is on", async ({ page }) => {
  // The server keeps the stream open while a turn runs. route.fulfill always ends the body, which
  // makes the page show "Reconnecting…" instead of the step, so a local server streams the frame
  // and the page is served from its origin; every other request is still mocked.
  const frame = { id: 2, action_id: "job", type: "phase", data: { phase: "pricing" } };
  const server = createServer((request, response) => {
    if (!request.url?.startsWith("/api/conversations/chat/events?")) return response.writeHead(404).end();
    response.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-cache" });
    response.write(`id: 2\ndata: ${JSON.stringify(frame)}\n\n`);
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;
  try {
    await open(
      page, { pending_action_id: "job", messages: [{ id: 1, role: "brand", text: "Hi" }] },
      undefined, `http://127.0.0.1:${port}`,
    );
    await expect(page.getByRole("status").filter({ hasText: "Working out the terms…" })).toBeVisible();
  } finally {
    server.closeAllConnections();
    server.close();
  }
});

test("an exclusivity decline lets the brand send a later publication date", async ({ page }) => {
  const dateChange = "Could we publish on February 1, 2027?";
  let submitted: unknown;
  await page.route("**/api/conversations/chat/messages", async (route) => {
    submitted = route.request().postDataJSON();
    return route.fulfill({ status: 202, json: { conversation_id: "chat", action_id: "reschedule" } });
  });
  await page.route("**/api/conversations/chat/events?*", () => new Promise(() => undefined));
  await open(page, {
    messages: [{ id: 1, role: "agent", text: "There is an exclusivity conflict on that date." }],
    deal: deal("declined", { reschedule_after: "2027-01-15" }),
  });
  await expect(page.getByRole("status").filter({ hasText: "2027-01-15" })).toBeVisible();
  await page.getByLabel("Message").fill(dateChange);
  await page.getByRole("button", { name: "Send message" }).click();
  await expect.poll(() => submitted).toEqual({ message: dateChange });
});
