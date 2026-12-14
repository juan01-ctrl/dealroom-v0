import assert from "node:assert/strict";
import test from "node:test";
import { applyFrame, type Frame, type Snapshot } from "../src/chat-state.ts";
import { createFakeApi } from "../src/fake-api.ts";

function drain(api: ReturnType<typeof createFakeApi>, snapshot: Snapshot): Promise<Snapshot> {
  return new Promise((resolve) => {
    let state = snapshot;
    api.watch(snapshot, (frame: Frame) => { state = applyFrame(state, frame); }, () => undefined);
    setTimeout(() => resolve(state), 5);
  });
}

test("the fake client follows the accept-then-stream contract", async () => {
  const api = createFakeApi();
  const action = await api.start({ creator_id: "lucia", brand_name: "Harbor", message: "Budget USD 800" }, "k1");
  const stored = await api.snapshot(action.conversation_id);
  // What a client holds right after the 202: the brand message, nothing streamed yet.
  const initial: Snapshot = {
    ...stored, last_event_id: 0, messages: stored.messages.slice(0, 1), deal: null,
    confirmable: false, pending_action_id: action.action_id,
  };
  const streamed = await drain(api, initial);
  assert.equal(streamed.deal?.quote?.total, "1200.00");
  assert.equal(streamed.messages.at(-1)?.text, "Lucía's rate for an Instagram Reel is USD 1,200.");
  assert.equal(streamed.pending_action_id, null);
  assert.deepEqual(await api.snapshot(action.conversation_id), streamed);
});

test("the fake client records an agreement only for the current offer", async () => {
  const api = createFakeApi();
  const { conversation_id } = await api.start({ creator_id: "lucia", brand_name: "Harbor", message: "Hi" }, "k1");
  const offer = (await api.snapshot(conversation_id)).deal!.offer_id!;
  await assert.rejects(api.confirm(conversation_id, "stale", "k2"), /no longer current/);
  await api.confirm(conversation_id, offer, "k3");
  const state = await api.snapshot(conversation_id);
  assert.equal(state.agreement?.amount, "1200.00");
  assert.equal((await api.outcomes("lucia")).deals.length, 1);
  await assert.rejects(api.confirm(conversation_id, offer, "k4"), /no longer current/);
});
