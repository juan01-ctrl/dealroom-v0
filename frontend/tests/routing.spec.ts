import { basename, join } from "node:path";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const harbor = {
  id: "chat", creator_id: "lucia", brand_name: "Harbor", last_event_id: 1,
  pending_action_id: null, failed_action_id: null,
  messages: [{ id: 1, role: "brand", text: "Hi Lucía, one reel?" }],
};

async function serve(page: Page) {
  await page.route("http://127.0.0.1:4174/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.startsWith("/api/")) return route.fallback();
    if (path.startsWith("/assets/")) return route.fulfill({ path: join("dist/assets", basename(path)) });
    return route.fulfill({ path: "dist/index.html" });
  });
  await page.route("**/api/creators", (route) => route.fulfill({ json: [
    { id: "lucia", name: "Lucía Ferraro" }, { id: "tomas", name: "Tomás Ibarra" },
  ] }));
  await page.route("**/api/creators/*/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/creators/*/activity", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/creators/*/inbox?*", (route) => {
    const url = new URL(route.request().url());
    const own = url.pathname.includes("/lucia/") && url.searchParams.get("filtered") === "false";
    return route.fulfill({ json: own ? [{ id: "chat", brand_name: "Harbor", state: "quoted", amount: null }] : [] });
  });
  await page.route("**/api/conversations/*", (route) => {
    const id = new URL(route.request().url()).pathname.split("/").pop();
    if (id === "chat") return route.fulfill({ json: harbor });
    return route.fulfill({ status: 404, json: { error: { code: "not_found", message: "Resource not found." } } });
  });
}

test("every creator view has a URL that survives reload and history", async ({ page }) => {
  await serve(page);
  await page.goto("/creator/lucia/activity");
  const tabs = page.getByRole("navigation", { name: "Creator workspace" });
  await expect(tabs.getByRole("button", { name: "Activity" })).toHaveAttribute("aria-current", "page");
  await expect(page.getByText("No negotiation activity yet.")).toBeVisible();
  await expect(page).toHaveTitle("Lucía Ferraro: Activity · Dealroom");
  await page.reload();
  await expect(page.getByText("No negotiation activity yet.")).toBeVisible();

  await tabs.getByRole("button", { name: "Inbox" }).click();
  await expect(page).toHaveURL(/\/creator\/lucia$/);
  await page.getByRole("button", { name: "Harbor" }).click();
  await expect(page).toHaveURL(/\/chat\/chat\?as=lucia$/);
  await expect(page.getByRole("heading", { name: "Harbor" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Back to inbox" })).toBeVisible();
  await expect(page.getByRole("textbox", { name: "Message" })).toHaveCount(0);

  await page.goBack();
  await expect(page).toHaveURL(/\/creator\/lucia$/);
  await expect(page.getByRole("button", { name: "Harbor" })).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL(/\/creator\/lucia\/activity$/);
  await page.goForward();
  await page.goForward();
  await expect(page.getByRole("heading", { name: "Harbor" })).toBeVisible();

  await page.getByRole("combobox", { name: "View as" }).selectOption("brand");
  await expect(page).toHaveURL(/127\.0\.0\.1:4174\/$/);
  await expect(page.getByRole("heading", { name: "Start a conversation" })).toBeVisible();
});

test("a brand chat link opens and reloads in place", async ({ page }) => {
  await serve(page);
  await page.goto("/chat/chat");
  await expect(page.getByRole("heading", { name: "Harbor" })).toBeVisible();
  await expect(page.getByRole("textbox", { name: "Message" })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { name: "Harbor" })).toBeVisible();
  await page.getByRole("button", { name: "New chat" }).first().click();
  await expect(page).toHaveURL(/127\.0\.0\.1:4174\/$/);
  await page.goBack();
  await expect(page.getByRole("heading", { name: "Harbor" })).toBeVisible();
});

test("unknown chats, creators and pages show not found with a way back", async ({ page }) => {
  await serve(page);
  await page.goto("/chat/missing");
  await expect(page.getByRole("heading", { name: "This conversation doesn’t exist" })).toBeFocused();
  await expect(page).toHaveTitle("Not found · Dealroom");
  const audit = await new AxeBuilder({ page }).include(".not-found").withTags(["wcag2a", "wcag2aa"]).analyze();
  expect(audit.violations).toEqual([]);
  await page.getByRole("button", { name: "Back to start" }).click();
  await expect(page).toHaveURL(/127\.0\.0\.1:4174\/$/);
  await expect(page.getByRole("heading", { name: "Start a conversation" })).toBeVisible();

  await page.goto("/creator/nobody/settings");
  await expect(page.getByRole("heading", { name: "We couldn’t find that creator" })).toBeVisible();
  await expect(page.getByText("nobody")).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Creator workspace" })).toHaveCount(0);

  await page.goto("/somewhere/else");
  await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();

  // Tomás can't read Lucía's chat: it doesn't exist for him, and the way back is his inbox.
  await page.goto("/chat/chat?as=tomas");
  await expect(page.getByRole("heading", { name: "This conversation doesn’t exist" })).toBeVisible();
  await page.getByRole("button", { name: "Back to inbox" }).click();
  await expect(page).toHaveURL(/\/creator\/tomas$/);
  await expect(page.getByText("No brand conversations yet.")).toBeVisible();
});

test("starting a conversation gives it a URL and keeps the fake client", async ({ page }) => {
  await serve(page);
  await page.goto("/?fake");
  await page.getByRole("combobox", { name: "Creator", exact: true }).selectOption("lucia");
  await page.getByLabel("Brand name").fill("Harbor");
  await page.getByLabel("Outreach").fill("One Instagram Reel next month, budget USD 1,000.");
  await page.getByRole("button", { name: "Start conversation" }).click();
  await expect(page).toHaveURL(/\/chat\/conversation-\d+\?fake$/);
  await expect(page.getByText("Lucía's rate for an Instagram Reel is USD 1,200.")).toBeVisible();
});
