import { basename, join } from "node:path";
import { expect, test } from "@playwright/test";

test("opens brand chat and resumes streaming after a lost connection", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("http://127.0.0.1:4174/", (route) => route.fulfill({ path: "dist/index.html" }));
  await page.route("**/assets/*", (route) => route.fulfill({
    path: join("dist/assets", basename(new URL(route.request().url()).pathname)),
  }));
  let connections = 0;
  const frames = [
    { id: 2, action_id: "job", type: "reply.delta", data: { message_id: 11, offset: 0, text: "Which deliverables " } },
    { id: 3, action_id: "job", type: "reply.delta", data: { message_id: 11, offset: 1, text: "and dates?" } },
    { id: 4, action_id: "job", type: "reply.done", data: { message_id: 11 } },
  ];
  await page.route("**/api/creators", (route) => route.fulfill({ json: [
    { id: "lucia", name: "Lucía Ferraro" }, { id: "tomas", name: "Tomás Ibarra" },
  ] }));
  await page.route("**/api/conversations", (route) =>
    route.fulfill({ status: 202, json: { conversation_id: "conversation", action_id: "job" } }));
  // After reply.done the page reloads the snapshot, which by then holds the finished reply.
  let done = false;
  await page.route("**/api/conversations/conversation", (route) => route.fulfill({ json: {
    id: "conversation", brand_name: "Harbor", creator_id: "lucia", last_event_id: done ? 4 : 1,
    pending_action_id: done ? null : "job", failed_action_id: null, messages: [
      { id: 10, role: "brand", text: "Let's work together." },
      ...done ? [{ id: 11, role: "agent", text: "Which deliverables and dates?" }] : [],
    ],
  } }));
  await page.route("**/api/conversations/conversation/events?*", async (route) => {
    connections += 1;
    if (connections === 1) await expect(page.getByText("Thinking…")).toBeVisible();
    if (connections > 1) expect(new URL(route.request().url()).searchParams.get("after")).toBe("2");
    const events = connections === 1 ? frames.slice(0, 1) : frames.slice(1);
    done = connections > 1;
    return route.fulfill({
      contentType: "text/event-stream",
      body: "retry: 50\n\n" + events.map(
        (frame) => `id: ${frame.id}\ndata: ${JSON.stringify(frame)}\n\n`,
      ).join(""),
    });
  });
  await page.goto("/");
  await page.getByRole("combobox", { name: "Creator", exact: true }).selectOption("lucia");
  await page.getByLabel("Brand name").fill("Harbor");
  await page.getByLabel("Outreach").fill("Let's work together.");
  await page.getByRole("button", { name: "Start conversation" }).click();
  await expect(page.getByText("Which deliverables and dates?")).toHaveCount(1);
  await expect(page.getByText("Thinking…")).toHaveCount(0);
  expect(connections).toBe(2);
  expect(errors).toEqual([]);
});

test("says the connection is lost after repeated drops and reconnects on request", async ({ page }) => {
  await page.route("http://127.0.0.1:4174/", (route) => route.fulfill({ path: "dist/index.html" }));
  await page.route("**/assets/*", (route) => route.fulfill({
    path: join("dist/assets", basename(new URL(route.request().url()).pathname)),
  }));
  await page.route("**/api/creators", (route) => route.fulfill({ json: [{ id: "lucia", name: "Lucía Ferraro" }] }));
  await page.route("**/api/conversations", (route) =>
    route.fulfill({ status: 202, json: { conversation_id: "conversation", action_id: "job" } }));
  let done = false;
  await page.route("**/api/conversations/conversation", (route) => route.fulfill({ json: {
    id: "conversation", brand_name: "Harbor", creator_id: "lucia", last_event_id: done ? 3 : 1,
    pending_action_id: done ? null : "job", failed_action_id: null, messages: [
      { id: 10, role: "brand", text: "Let's work together." },
      ...done ? [{ id: 11, role: "agent", text: "Back online." }] : [],
    ],
  } }));
  let online = false;
  let connections = 0;
  await page.route("**/api/conversations/conversation/events?*", (route) => {
    connections += 1;
    if (!online) return route.abort();
    const frames = [
      { id: 2, action_id: "job", type: "reply.delta", data: { message_id: 11, offset: 0, text: "Back online." } },
      { id: 3, action_id: "job", type: "reply.done", data: { message_id: 11 } },
    ];
    done = true;
    return route.fulfill({
      contentType: "text/event-stream",
      body: frames.map((frame) => `id: ${frame.id}\ndata: ${JSON.stringify(frame)}\n\n`).join(""),
    });
  });
  await page.goto("/");
  await page.getByRole("combobox", { name: "Creator", exact: true }).selectOption("lucia");
  await page.getByLabel("Brand name").fill("Harbor");
  await page.getByLabel("Outreach").fill("Let's work together.");
  await page.getByRole("button", { name: "Start conversation" }).click();
  const lost = page.getByRole("alert").filter({ hasText: "Connection lost" });
  await expect(lost).toBeVisible({ timeout: 20000 });
  expect(connections).toBeGreaterThanOrEqual(5);
  await expect(page.getByText("Thinking…")).toHaveCount(0);
  online = true;
  await lost.getByRole("button", { name: "Reconnect now" }).click();
  await expect(page.getByText("Back online.")).toHaveCount(1);
  await expect(lost).toHaveCount(0);
});
