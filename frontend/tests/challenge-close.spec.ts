import { basename, join } from "node:path";
import { expect, test } from "@playwright/test";

test("brand confirms the exact displayed offer and opens a linked amendment", async ({ page }) => {
  await page.route("http://127.0.0.1:4174/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/" || /^\/(chat|creator)\//.test(path)) return route.fulfill({ path: "dist/index.html" });
    if (path.startsWith("/assets/")) return route.fulfill({ path: join("dist/assets", basename(path)) });
    return route.fallback();
  });
  const terms = {
    deliverables: [{ code: "instagram_reel", quantity: 1 }], publication_date: "2027-02-15",
    category: "fitness_apparel", content_language: "es", paid_usage_days: 0, exclusivity_days: 0, payment_days: 30,
  };
  const deal = {
    status: "quoted", revision_id: "offer-id", offer_id: "offer-id", terms, defaults: [],
    quote: { total: "1200.00", content_subtotal: "1200.00", paid_usage: "0.00", exclusivity: "0.00" },
    brand: { first_amount: "800.00", latest_amount: "800.00", product_only: false },
  };
  const agreement = {
    id: "signed-id", conversation_id: "chat", lineage_id: "chat", parent_agreement_id: null,
    terms, amount: "1200.00", currency: "USD", created_at: "2026-12-02T10:00:00Z",
  };
  let closed = false;
  let amended = false;
  await page.route("**/api/creators", (route) => route.fulfill({ json: [{ id: "lucia", name: "Lucía Ferraro" }] }));
  await page.route("**/api/conversations/chat", (route) => route.fulfill({ json: {
    id: "chat", creator_id: "lucia", brand_name: "Harbor", deal, last_event_id: 3,
    pending_action_id: null, failed_action_id: null, messages: closed ? [
      { id: 1, role: "brand", kind: "activity", text: "Brand confirmed the offer." },
      { id: 2, role: "agent", kind: "activity", text: "Agreement recorded." },
    ] : [], confirmable: !closed, firm_offer_available: !closed,
    agreement: closed ? agreement : null, current_agreement_id: closed ? agreement.id : null,
  } }));
  await page.route("**/api/conversations/chat/confirm", (route) => {
    expect(route.request().headers()["x-dealroom-actor"]).toBe("brand");
    expect(route.request().postDataJSON()).toEqual({ offer_id: "offer-id" });
    closed = true;
    return route.fulfill({ status: 202, json: { conversation_id: "chat", action_id: "confirmed" } });
  });
  await page.route("**/api/conversations/chat/messages", (route) => {
    const { message } = route.request().postDataJSON();
    if (message === "Add some paid usage.") {
      return route.fulfill({ status: 409, json: { error: { message: "Please specify the paid usage duration." } } });
    }
    expect(message).toBe("Extend paid usage to 31 days worldwide.");
    amended = true;
    return route.fulfill({ status: 202, json: { conversation_id: "amendment", action_id: "revision" } });
  });
  await page.route("**/api/conversations/amendment", (route) => route.fulfill({ json: {
    id: "amendment", creator_id: "lucia", brand_name: "Harbor", last_event_id: 3, deal,
    pending_action_id: null, failed_action_id: null, messages: [], parent_agreement: agreement,
  } }));
  await page.goto("/chat/chat");
  await expect(page.getByRole("button", { name: "Send firm offer" })).toBeVisible({ timeout: 2500 });
  await page.getByRole("button", { name: "Confirm terms" }).click();
  const summary = page.getByRole("complementary", { name: "Agreement summary" });
  await expect(summary.getByText("USD 1,200.00")).toBeVisible();
  await expect(summary.getByText("2027-02-15")).toBeVisible();
  const conversation = page.getByRole("list", { name: "Conversation" });
  await expect(conversation.locator("li.activity")).toHaveText([
    "Brand confirmed the offer.", "Agreement recorded.",
  ]);
  await expect(page.getByRole("button", { name: "Confirm terms" })).toHaveCount(0);
  const change = page.getByRole("textbox", { name: "Proposed change" });
  const request = page.getByRole("button", { name: "Request amendment" });
  await change.fill("Add some paid usage.");
  await request.click();
  await expect(page.locator("form.composer").getByRole("alert")).toHaveText("Please specify the paid usage duration.");
  await expect(change).toHaveValue("Add some paid usage.");
  await expect(summary).toBeVisible();
  await change.fill("Extend paid usage to 31 days worldwide.");
  await request.click();
  await expect(page.getByRole("button", { name: "Open original agreement" })).toBeVisible();
  expect(amended).toBe(true);
});
