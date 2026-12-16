import { basename, join } from "node:path";
import { expect, test } from "@playwright/test";
import type { Settings } from "../src/api";

test("creator saves a versioned rate and compares closed outcomes", async ({ page }) => {
  await page.route("http://127.0.0.1:4174/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/") return route.fulfill({ path: "dist/index.html" });
    if (path.startsWith("/assets/")) return route.fulfill({ path: join("dist/assets", basename(path)) });
    return route.fallback();
  });
  await page.route("**/api/creators", (route) => route.fulfill({ json: [{ id: "lucia", name: "Lucía Ferraro" }] }));
  await page.route("**/api/creators/lucia/{approvals,inbox}*", (route) => route.fulfill({ json: [] }));
  const settings: Settings = {
    rates: { instagram_reel: ["1200.00", "1000.00"] },
    paid_usage: { percentage: 40, maximum_days: 90 },
    exclusivity: { percentage: 15, maximum_days: 120 },
    bundle: null, maximum_net_days: 30, content_languages: ["es"], minimum_lead_days: 0,
    blocked_categories: [], needs_approval: [], voice: { tone: "warm", length: "standard", emoji: false, note: "" },
  };
  await page.route("**/api/creators/lucia/settings", (route) => {
    const request = route.request();
    expect(request.headers()["x-dealroom-actor"]).toBe("lucia");
    const updating = request.method() === "PUT";
    if (updating) {
      expect(request.postDataJSON()).toMatchObject({
        version: 1, settings: { rates: { instagram_reel: ["1500", "1000.00"] }, voice: { tone: "direct" } },
      });
    }
    return route.fulfill({ json: {
      settings: updating ? request.postDataJSON().settings : settings, version: updating ? 2 : 1,
      creator_id: "lucia", blocked_category_options: ["betting"], approval_options: ["english_content"],
    } });
  });
  let outcomesRequests = 0;
  let allowOutcomeFailure: () => void = () => {};
  const firstOutcome = new Promise<void>((resolve) => { allowOutcomeFailure = resolve; });
  await page.route("**/api/creators/lucia/outcomes", async (route) => {
    outcomesRequests += 1;
    if (outcomesRequests === 1) {
      await firstOutcome;
      return route.fulfill({ status: 503 });
    }
    if (outcomesRequests === 2) return route.fulfill({ json: {
      deals: [], summary: { contracted_cash: "0.00", weighted_ratio: null, comparable_count: 0, excluded_count: 0 },
    } });
    return route.fulfill({ json: {
      deals: [{
        id: "a", brand_name: "Trail Supply", conversation_id: "chat", amount: "1920.00",
        comparison: { status: "changed_scope", first_amount: "800.00", current_amount: "1920.00",
          delta: "1120.00", ratio: "2.40", changes: [{ field: "paid_usage_days", before: 0, after: 31 }], unknown_fields: [] },
      }],
      summary: { contracted_cash: "1920.00", weighted_ratio: null, comparable_count: 0, excluded_count: 1 },
    } });
  });
  await page.route("**/api/creators/lucia/activity", (route) => route.fulfill({ json: [
    { id: 5, brand_name: "Spam A", conversation_id: "s1", type: "filtered", created_at: "2026-12-01T10:05:00Z" },
    { id: 4, brand_name: "Spam B", conversation_id: "s2", type: "filtered", created_at: "2026-12-01T10:04:00Z" },
    { id: 3, brand_name: "BetKing", conversation_id: "b", type: "declined", category: "betting_casinos", created_at: "2026-12-01T10:03:00Z" },
    { id: 2, brand_name: "Trail Supply", conversation_id: "chat", type: "closed", amount: "1920.00", created_at: "2026-12-01T10:02:00Z" },
    { id: 1, brand_name: "Trail Supply", conversation_id: "chat", type: "countered", amount: "2000.00", created_at: "2026-12-01T10:00:00Z" },
  ] }));
  await page.goto("/");
  await page.getByLabel("View as").selectOption("lucia");
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByLabel("Instagram Reel list price").fill("1500");
  await page.getByLabel("Tone").selectOption("direct");
  await page.getByRole("button", { name: "Save settings" }).click();
  await expect(page.getByText("Settings saved.")).toBeVisible();
  await page.getByRole("button", { name: "Outcomes" }).click();
  await expect(page.getByRole("status")).toHaveText("Loading outcomes…");
  allowOutcomeFailure();
  await expect(page.getByRole("alert")).toContainText("Something went wrong on our side.");
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByText("No closed agreements yet.")).toBeVisible();
  await page.getByRole("button", { name: "Activity" }).click();
  await expect(page.getByRole("button", { name: "Trail Supply" }).first()).toBeVisible();
  await expect(page.getByText("Closed at USD 1,920.00")).toBeVisible();
  await expect(page.getByText("Countered at USD 2,000.00")).toBeVisible();
  await expect(page.getByText("Declined, blocked category (betting and casinos)")).toBeVisible();
  await expect(page.getByText("Filtered 2 messages without replying")).toBeVisible();
  await page.getByRole("button", { name: "Outcomes" }).click();
  await expect(page.getByText("Offer USD 800.00 → closed USD 1,920.00 · 2.4×")).toBeVisible();
  await expect(page.getByText("Scope changed since the first offer: paid usage.")).toBeVisible();
  await expect(page.getByText("1 changed it")).toBeVisible();
  await page.getByText("Compare scope and price").click();
  await expect(page.getByText("Organic only → 31 days")).toBeVisible();
  await expect(page.getByText("2.40× cash")).toBeVisible();
});

test("creator inbox puts decisions first and folds finished deals away", async ({ page }) => {
  await page.route("http://127.0.0.1:4174/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/") return route.fulfill({ path: "dist/index.html" });
    if (path.startsWith("/assets/")) return route.fulfill({ path: join("dist/assets", basename(path)) });
    return route.fallback();
  });
  const recent = new Date(Date.now() - 2 * 3_600_000).toISOString();
  await page.route("**/api/creators", (route) => route.fulfill({ json: [{ id: "lucia", name: "Lucía Ferraro" }] }));
  await page.route("**/api/creators/lucia/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/creators/lucia/inbox?*", (route) => {
    const filtered = new URL(route.request().url()).searchParams.get("filtered") === "true";
    return route.fulfill({ json: filtered
      ? [{ id: "s", brand_name: "FollowBoost", state: "filtered", amount: null, product_only: false, score: 0 }]
      : [
        { id: "w", brand_name: "Audiomax", state: "waiting", amount: "8000.00", amount_kind: "brand", product_only: false, score: 90, last_activity_at: recent },
        { id: "q", brand_name: "Stride Wear", state: "quoted", amount: "2280.00", amount_kind: "offer", product_only: false, score: 80, last_activity_at: recent },
        { id: "c", brand_name: "Pulso Active", state: "closed", amount: "2000.00", amount_kind: "agreed", product_only: false, score: 70, last_activity_at: recent },
      ] });
  });
  await page.goto("/");
  await page.getByLabel("View as").selectOption("lucia");
  await expect(page.getByRole("button", { name: "Active 2" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Filtered 1" })).toBeVisible();
  await expect(page.getByText("1 conversation needs you.")).toBeVisible();
  await expect(page.getByText("Needs your decision")).toBeVisible();
  await expect(page.getByText("2 hours ago").first()).toBeVisible();
  await expect(page.getByRole("button", { name: "Pulso Active" })).toBeHidden();
  await page.getByText("Finished").click();
  await expect(page.getByRole("button", { name: "Pulso Active" })).toBeVisible();
});

test("settings show active exclusives and guard unsaved edits", async ({ page }) => {
  await page.route("http://127.0.0.1:4174/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/") return route.fulfill({ path: "dist/index.html" });
    if (path.startsWith("/assets/")) return route.fulfill({ path: join("dist/assets", basename(path)) });
    return route.fallback();
  });
  await page.route("**/api/creators", (route) => route.fulfill({ json: [{ id: "lucia", name: "Lucía Ferraro" }] }));
  await page.route("**/api/creators/lucia/{approvals,inbox}*", (route) => route.fulfill({ json: [] }));
  const settings: Settings = {
    rates: { instagram_reel: ["1200.00", "950.00"] }, paid_usage: { percentage: 30, maximum_days: 90 },
    exclusivity: { percentage: 25, maximum_days: 60 }, bundle: null, maximum_net_days: 30,
    content_languages: ["es", "en"], minimum_lead_days: 0, blocked_categories: [], needs_approval: [],
    voice: { tone: "warm", length: "concise", emoji: true, note: "" },
  };
  await page.route("**/api/creators/lucia/settings", (route) => route.fulfill({ json: {
    settings, version: 3, creator_id: "lucia", blocked_category_options: [], approval_options: [],
    active_deals: [{ category: "sports_drinks", brand: "Hidra", start_date: null, end_date: "2027-01-15" }],
  } }));
  await page.goto("/");
  // Tab before the app has rendered lands on nothing (flaky in CI): wait for the link first.
  await expect(page.getByRole("link", { name: "Skip to main content" })).toBeAttached();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to main content" })).toBeFocused();
  await page.getByLabel("View as").selectOption("lucia");
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await expect(page.getByRole("button", { name: "Settings", exact: true })).toHaveAttribute("aria-current", "page");
  await expect(page.getByText("Hidra")).toBeVisible();
  await expect(page.getByText("Sports drinks")).toBeVisible();
  await expect(page.getByRole("button", { name: "Save settings" })).toBeDisabled();
  await page.getByLabel("Instagram Reel list price").fill("1300");
  await expect(page.getByText("Unsaved changes")).toBeVisible();
  await page.getByRole("button", { name: "Discard" }).click();
  await expect(page.getByLabel("Instagram Reel list price")).toHaveValue("1200.00");
  await expect(page.getByText("Saved · policy version 3")).toBeVisible();
});

test("creator retries a failed reply from the inbox and the inbox keeps itself current", async ({ page }) => {
  await page.clock.install();
  await page.route("http://127.0.0.1:4174/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/") return route.fulfill({ path: "dist/index.html" });
    if (path.startsWith("/assets/")) return route.fulfill({ path: join("dist/assets", basename(path)) });
    return route.fallback();
  });
  await page.route("**/api/creators", (route) => route.fulfill({ json: [{ id: "lucia", name: "Lucía Ferraro" }] }));
  await page.route("**/api/creators/lucia/approvals", (route) => route.fulfill({ json: [] }));
  let state = "failed";
  let arrived = false;
  await page.route("**/api/creators/lucia/inbox?*", (route) => {
    const filtered = new URL(route.request().url()).searchParams.get("filtered") === "true";
    if (filtered) return route.fulfill({ json: [] });
    const rows = [{ id: "f", brand_name: "Stalled Brand", state, amount: null, product_only: false, score: 0,
      retry_action_id: state === "failed" ? "a1" : null }];
    if (arrived) rows.push({ id: "n", brand_name: "New Brand", state: "quoted", amount: null, product_only: false, score: 0, retry_action_id: null });
    return route.fulfill({ json: rows });
  });
  const retries: string[] = [];
  await page.route("**/api/conversations/f/actions/a1/retry", (route) => {
    retries.push(route.request().headers()["idempotency-key"]);
    state = "running";
    return route.fulfill({ status: 202, json: { conversation_id: "f", action_id: "a1" } });
  });

  await page.goto("/");
  await page.getByLabel("View as").selectOption("lucia");
  await expect(page.getByText("Reply failed")).toBeVisible();
  await page.getByRole("button", { name: "Retry the reply to Stalled Brand" }).click();
  await expect(page.getByText("Agent replying")).toBeVisible();
  await expect(page.getByRole("button", { name: "Retry the reply to Stalled Brand" })).toBeHidden();
  expect(retries).toHaveLength(1);

  // A brand writes in while the creator watches: the next tick shows it, rows stay on screen meanwhile.
  arrived = true;
  await page.clock.runFor(10_000);
  await expect(page.getByRole("button", { name: "New Brand" })).toBeVisible();
  await expect(page.getByText("Loading inbox…")).toBeHidden();
});
