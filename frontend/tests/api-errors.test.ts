import assert from "node:assert/strict";
import test from "node:test";
import { friendlyError } from "../src/errors.ts";

test("errors read as something a person can act on", () => {
  assert.equal(friendlyError(0), "Can't reach Dealroom. Check your connection and try again.");
  assert.equal(friendlyError(503), "Something went wrong on our side. Try again in a moment.");
  assert.equal(friendlyError(500, "Traceback: KeyError"), "Something went wrong on our side. Try again in a moment.");
  assert.equal(friendlyError(409, "This alternative is no longer available."), "This alternative is no longer available.");
  assert.match(friendlyError(409), /changed while you were looking/);
  assert.equal(friendlyError(422, "Check the submitted fields and try again."), "Check the submitted fields and try again.");
});

import { send } from "../src/api.ts";

const ok = (value: object) => new Response(JSON.stringify(value), { status: 200 });
// A fetch that never answers until aborted, as a server that committed and then stalled.
const hanging = (_: string, init: RequestInit) => new Promise<Response>((_, reject) => {
  init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
});

test("a write that times out after committing is reconciled by its idempotency key", async () => {
  const keys: (string | null)[] = [];
  let calls = 0;
  const fetcher = (path: string, init: RequestInit) => {
    keys.push(new Headers(init.headers).get("Idempotency-Key"));
    calls += 1;
    return calls === 1 ? hanging(path, init) : Promise.resolve(ok({ action_id: "a1" }));
  };
  const result = await send<{ action_id: string }>("/conversations/c/messages", { message: "hi" }, "k1", undefined, "POST", { fetcher, deadline: 10 });
  assert.equal(result.action_id, "a1");
  assert.deepEqual(keys, ["k1", "k1"]);
});

test("a request that keeps timing out ends in an error instead of waiting forever", async () => {
  await assert.rejects(
    send("/conversations/c/messages", { message: "hi" }, "k1", undefined, "POST", { fetcher: hanging, deadline: 10 }),
    /Can't reach Dealroom/,
  );
});

test("a read that times out is not sent again", async () => {
  let calls = 0;
  const fetcher = (path: string, init: RequestInit) => { calls += 1; return hanging(path, init); };
  await assert.rejects(send("/creators", undefined, undefined, undefined, "GET", { fetcher, deadline: 10 }));
  assert.equal(calls, 1);
});

for (const status of [200, 503]) {
  test(`deadline includes a stalled HTTP ${status} body`, { timeout: 500 }, async () => {
    const fetcher = async (path: string, init: RequestInit) => {
      const response = new Response(null, { status });
      response.json = () => hanging(path, init);
      return response;
    };
    await assert.rejects(send("/creators", undefined, undefined, undefined, "GET",
      { fetcher, deadline: 10 }), /Can't reach Dealroom/);
  });
}
