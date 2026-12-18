import assert from "node:assert/strict";
import test from "node:test";
import { categoryName } from "../src/terms-display.ts";
import { applyFrame, type Snapshot } from "../src/chat-state.ts";

test("stream duplicates and reconnect never duplicate persisted text", () => {
  const start: Snapshot = {
    id: "conversation", brand_name: "Harbor", creator_id: "lucia",
    messages: [{ id: 10, role: "brand", text: "Hello" }],
    last_event_id: 1, pending_action_id: "job", failed_action_id: null,
  };
  const chunk = {
    id: 2, action_id: "job", type: "reply.delta" as const,
    data: { message_id: 11, offset: 0, text: "Thanks! " },
  };
  const partial = applyFrame(start, chunk);
  assert.equal(applyFrame(partial, chunk), partial);
  const final = applyFrame(
    applyFrame(partial, { ...chunk, id: 3, data: { message_id: 11, offset: 1, text: "Which dates?" } }),
    { id: 4, action_id: "job", type: "reply.done", data: { message_id: 11 } },
  );
  assert.deepEqual(final.messages.map(({ text }) => text), ["Hello", "Thanks! Which dates?"]);
  assert.equal(final.pending_action_id, null);
});

test("streamed agreement confirmation retains its activity kind", () => {
  const snapshot: Snapshot = {
    id: "conversation", creator_id: "lucia", brand_name: "Harbor", messages: [],
    last_event_id: 1, pending_action_id: "close", failed_action_id: null,
  };
  const updated = applyFrame(snapshot, {
    id: 2, action_id: "close", type: "reply.delta",
    data: { message_id: 3, offset: 0, text: "Agreement recorded.", kind: "activity" },
  });
  assert.equal(updated.messages[0].kind, "activity");
});

test("a running turn shows its phase until the reply is done", () => {
  const start: Snapshot = {
    id: "conversation", brand_name: "Harbor", creator_id: "lucia",
    messages: [], last_event_id: 0, pending_action_id: null, failed_action_id: null,
  };
  const thinking = applyFrame(start, { id: 1, action_id: "job", type: "thinking", data: {} });
  assert.equal(thinking.phase, null);
  const pricing = applyFrame(
    applyFrame(thinking, { id: 2, action_id: "job", type: "phase", data: { phase: "reading" } }),
    { id: 3, action_id: "job", type: "phase", data: { phase: "pricing" } },
  );
  assert.equal(pricing.phase, "pricing");
  // A phase from another job never relabels the running one.
  assert.equal(applyFrame(pricing, { id: 4, action_id: "other", type: "phase", data: { phase: "writing" } }).phase, "pricing");
  const done = applyFrame(pricing, { id: 5, action_id: "job", type: "reply.done", data: { message_id: 1 } });
  assert.equal(done.phase, null);
  assert.equal(done.pending_action_id, null);
});

test("a held quote cannot be confirmed or sent as a firm offer", () => {
  const state: Snapshot = { id: "c", creator_id: "lucia", brand_name: "Test", messages: [],
    last_event_id: 0, pending_action_id: null, failed_action_id: null, confirmable: true };
  const next = applyFrame(state, { id: 1, type: "deal.updated", action_id: "job",
    data: { status: "quoted", offer_id: "o", revision_id: "o", close_blocker: "approval",
      brand: { latest_amount: "1000" }, defaults: [] } });
  assert.equal(next.confirmable, false);
  assert.equal(next.firm_offer_available, false);
});

test("an event must explicitly clear blockers for a live revision", () => {
  const state: Snapshot = { id: "c", creator_id: "lucia", brand_name: "Test", messages: [],
    last_event_id: 0, pending_action_id: null, failed_action_id: null };
  const deal = { status: "quoted", offer_id: "o", revision_id: "o",
    valid_until: "2099-01-01T00:00:00Z", brand: { latest_amount: "1000" }, defaults: [] };
  const update = (fields: object) => applyFrame(state, { id: 1, type: "deal.updated",
    action_id: "job", data: { ...deal, ...fields } });
  for (const fields of [{}, { close_blocker: "choice" }, { close_blocker: null, revision_id: "other" },
    { close_blocker: null, valid_until: "2000-01-01T00:00:00Z" }, { close_blocker: null, policy_stale: true }]) {
    assert.equal(update(fields).confirmable, false);
    assert.equal(update(fields).firm_offer_available, false);
  }
  assert.equal(update({ close_blocker: null }).confirmable, true);
});

test("the expanded product catalog has readable labels and legacy codes still render", () => {
  assert.equal(categoryName("jewelry_watches"), "Jewelry and watches");
  assert.equal(categoryName("toys_games"), "Toys and board games");
  assert.equal(categoryName("other"), "Other");
  assert.equal(categoryName("future_code"), "future code");
});
