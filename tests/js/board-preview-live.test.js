import { test } from "node:test";
import assert from "node:assert/strict";
import { createLivePreview } from "../../roles/room_picker/files/site/board-preview-live.js";

const draftA = { layout: "halves", slots: [{ block: "time", options: {} }, null] };
const draftB = { layout: "halves", slots: [{ block: "weather", options: {} }, null] };
const HEADER = JSON.stringify({ renderer: "r", at: "t", slots: ["live", "none"] });

function harness() {
  let now = 0;
  let nextId = 1;
  const timers = new Map();
  const states = [];
  const calls = [];
  const created = [];
  const revoked = [];
  let blobN = 0;
  const win = {
    AbortController,
    URL: {
      createObjectURL: (blob) => {
        const url = `blob:${blob.name}-${++blobN}`;
        created.push(url);
        return url;
      },
      revokeObjectURL: (url) => revoked.push(url),
    },
  };
  const transport = (body, signal) =>
    new Promise((resolve, reject) => {
      const call = { body, signal, resolve, reject };
      signal.addEventListener("abort", () => reject(Object.assign(new Error("aborted"), { name: "AbortError" })));
      calls.push(call);
    });
  const preview = createLivePreview({
    doc: {},
    win,
    transport,
    now: () => now,
    timers: {
      set: (fn, ms) => {
        const id = nextId++;
        timers.set(id, { fn, at: now + ms });
        return id;
      },
      clear: (id) => timers.delete(id),
    },
    onState: (s) => states.push(s),
  });
  const advance = (ms) => {
    const end = now + ms;
    for (;;) {
      const due = [...timers].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      if (!due) break;
      timers.delete(due[0]);
      now = Math.max(now, due[1].at);
      due[1].fn();
    }
    now = end;
  };
  const tick = () => new Promise((r) => setImmediate(r));
  const ok = (call, name = "img") => call.resolve({ status: 200, header: HEADER, blob: { name } });
  const last = () => states[states.length - 1];
  return { preview, states, calls, created, revoked, advance, tick, ok, last, timers };
}

test("three quick edits make one request after the debounce", () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(100);
  h.preview.request(draftB);
  h.advance(100);
  h.preview.request(draftA);
  h.advance(299);
  assert.equal(h.calls.length, 0);
  h.advance(1);
  assert.equal(h.calls.length, 1);
  assert.deepEqual(h.calls[0].body, { layout: "halves", slots: [{ block: "time", options: {} }, null] });
});

test("a ready picture reports its url and the slot notes", async () => {
  const h = harness();
  h.preview.request(draftB);
  h.advance(300);
  assert.equal(h.last().phase, "loading");
  h.ok(h.calls[0]);
  await h.tick();
  assert.equal(h.last().phase, "ready");
  assert.equal(h.last().url, h.created[0]);
  assert.deepEqual(h.last().notes, []);
  h.preview.request({ layout: "halves", slots: [{ block: "time", options: {} }, { block: "weather", options: {} }] });
  h.advance(300);
  h.ok(h.calls[1], "two");
  await h.tick();
  assert.deepEqual(h.last().notes, ["Weather has no data right now."]);
});

test("a second edit aborts the request in flight", () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(300);
  assert.equal(h.calls[0].signal.aborted, false);
  h.preview.request(draftB);
  h.advance(300);
  assert.equal(h.calls[0].signal.aborted, true);
  assert.equal(h.calls.length, 2);
});

test("the older answer arriving last never replaces the newer one", async () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(300);
  h.preview.request(draftB);
  h.advance(300);
  h.ok(h.calls[1], "new");
  await h.tick();
  const shown = h.last();
  assert.equal(shown.phase, "ready");
  h.ok(h.calls[0], "old");
  await h.tick();
  assert.equal(h.last(), shown);
  assert.equal(h.created.length, 1);
});

test("only one blob url lives at a time and the old one is revoked", async () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(300);
  h.ok(h.calls[0]);
  await h.tick();
  h.preview.request(draftB);
  h.advance(300);
  h.ok(h.calls[1]);
  await h.tick();
  assert.deepEqual(h.revoked, [h.created[0]]);
});

test("stop revokes the url, clears timers and ignores a late answer", async () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(300);
  h.ok(h.calls[0]);
  await h.tick();
  h.preview.request(draftB);
  h.advance(300);
  const before = h.states.length;
  h.preview.stop();
  assert.deepEqual(h.revoked, [h.created[0]]);
  assert.equal(h.calls[1].signal.aborted, true);
  h.ok(h.calls[1]);
  await h.tick();
  assert.equal(h.states.length, before);
  assert.equal(h.created.length, 1);
  assert.equal(h.timers.size, 0);
});

test("a request after stop does nothing", () => {
  const h = harness();
  h.preview.stop();
  h.preview.request(draftA);
  h.advance(1000);
  assert.equal(h.calls.length, 0);
});

test("403 gives the tunnel label and never retries", async () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(300);
  h.calls[0].resolve({ status: 403, header: null, blob: null });
  await h.tick();
  assert.deepEqual(h.last(), { phase: "stand-in", outcome: "tunnel", label: "Live preview only works on the home Wi-Fi." });
  h.advance(5000);
  assert.equal(h.calls.length, 1);
});

test("404 and a network error give the sample label", async () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(300);
  h.calls[0].resolve({ status: 404, header: null, blob: null });
  await h.tick();
  assert.equal(h.last().label, "Sample preview. Live data is not available right now.");
  h.preview.request(draftB);
  h.advance(300);
  h.calls[1].reject(new Error("offline"));
  await h.tick();
  assert.equal(h.last().phase, "stand-in");
  assert.equal(h.last().outcome, "unavailable");
});

test("a stand-in revokes the picture it replaces", async () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(300);
  h.ok(h.calls[0]);
  await h.tick();
  h.preview.request(draftB);
  h.advance(300);
  h.calls[1].resolve({ status: 404, header: null, blob: null });
  await h.tick();
  assert.deepEqual(h.revoked, [h.created[0]]);
  assert.equal(h.last().url, undefined);
});

test("429 retries once after one second, then shows the picture", async () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(300);
  h.calls[0].resolve({ status: 429, header: null, blob: null });
  await h.tick();
  assert.equal(h.last().phase, "loading");
  h.advance(999);
  assert.equal(h.calls.length, 1);
  h.advance(1);
  assert.equal(h.calls.length, 2);
  h.ok(h.calls[1]);
  await h.tick();
  assert.equal(h.last().phase, "ready");
});

test("429 twice stands in, with no third try", async () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(300);
  h.calls[0].resolve({ status: 503, header: null, blob: null });
  await h.tick();
  h.advance(1000);
  h.calls[1].resolve({ status: 429, header: null, blob: null });
  await h.tick();
  assert.equal(h.last().phase, "stand-in");
  h.advance(10000);
  assert.equal(h.calls.length, 2);
});

test("a new edit cancels a pending retry", async () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(300);
  h.calls[0].resolve({ status: 503, header: null, blob: null });
  await h.tick();
  h.preview.request(draftB);
  h.advance(300);
  assert.equal(h.calls.length, 2);
  assert.equal(h.calls[1].body.slots[0].block, "weather");
  h.advance(2000);
  assert.equal(h.calls.length, 2);
});

test("a request that takes over five seconds aborts and stands in", async () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(300);
  h.advance(4999);
  assert.equal(h.calls[0].signal.aborted, false);
  h.advance(1);
  assert.equal(h.calls[0].signal.aborted, true);
  await h.tick();
  assert.equal(h.last().phase, "stand-in");
  assert.equal(h.last().outcome, "unavailable");
});

test("an answer in time clears the timeout", async () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(300);
  h.ok(h.calls[0]);
  await h.tick();
  h.advance(10000);
  assert.equal(h.calls[0].signal.aborted, false);
  assert.equal(h.last().phase, "ready");
});

test("a 400 stands in with the hub's own sentence, tagged invalid", async () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(300);
  h.calls[0].resolve({ status: 400, error: "That is not a valid list of calendars." });
  await h.tick();
  assert.deepEqual(h.last(), { phase: "stand-in", outcome: "invalid", label: "Sample preview. That is not a valid list of calendars." });
});

test("reject() stands in with the given sentence and cancels what is pending", async () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(300);
  h.preview.reject("Pick at least one calendar, or show them all.");
  assert.equal(h.calls[0].signal.aborted, true);
  assert.equal(h.last().outcome, "invalid");
  assert.equal(h.last().label, "Sample preview. Pick at least one calendar, or show them all.");
  h.preview.request(draftB);
  h.preview.reject("Pick at least one calendar, or show them all.");
  h.advance(1000);
  assert.equal(h.calls.length, 1, "the debounced request was cancelled");
});

test("a ready picture carries its own copy of the draft; later edits never change it", async () => {
  const h = harness();
  const d = { layout: "halves", slots: [{ block: "time", options: { a: [1] } }, null] };
  h.preview.request(d);
  h.advance(300);
  d.slots[0] = { block: "weather", options: {} };
  h.ok(h.calls[0]);
  await h.tick();
  const s = h.last();
  assert.equal(s.phase, "ready");
  assert.equal(s.snapshot.layout, "halves");
  assert.equal(s.snapshot.slots[0].block, "time");
  assert.deepEqual(s.notes, [], "notes read the snapshot: slot 0 is live");
});

test("notes name the block that was drawn, not the one edited in place meanwhile", async () => {
  const h = harness();
  const d = { layout: "halves", slots: [{ block: "time", options: {} }, { block: "weather", options: {} }] };
  h.preview.request(d);
  h.advance(300);
  d.slots[1] = { block: "temp", options: {} };
  h.ok(h.calls[0]);
  await h.tick();
  assert.deepEqual(h.last().notes, ["Weather has no data right now."]);
});

test("a loading state keeps the snapshot of the picture still on screen", async () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(300);
  h.ok(h.calls[0]);
  await h.tick();
  const other = { layout: "focus", slots: [null, null, null, null, null] };
  h.preview.request(other);
  h.advance(300);
  const s = h.last();
  assert.equal(s.phase, "loading");
  assert.equal(s.snapshot.layout, "halves");
});

test("an answer that lands inside the debounce of a newer edit is dropped", async () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(300);
  h.preview.request(draftB);
  const before = h.states.length;
  h.ok(h.calls[0]);
  await h.tick();
  assert.equal(h.states.length, before, "nothing drawn from the old answer");
  assert.equal(h.created.length, 0);
  h.advance(300);
  assert.equal(h.calls.length, 2);
});

test("broken() drops the picture for the stand-in and ignores the answer in flight", async () => {
  const h = harness();
  h.preview.request(draftA);
  h.advance(300);
  h.ok(h.calls[0]);
  await h.tick();
  h.preview.request(draftB);
  h.advance(300);
  h.preview.broken();
  assert.equal(h.last().phase, "stand-in");
  assert.equal(h.last().outcome, "unavailable");
  assert.equal(h.revoked.length, 1);
  h.ok(h.calls[1]);
  await h.tick();
  assert.equal(h.last().phase, "stand-in");
});
