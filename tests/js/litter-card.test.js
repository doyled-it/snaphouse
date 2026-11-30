// litter-card.js run over a fake DOM with an injected post, clock and interval.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createLitterCard } from "../../roles/room_picker/files/site/litter-card.js";
import { parseLitterText } from "../../roles/room_picker/files/site/litter-model.js";
import { everything, fakeDocument } from "./fake-dom.js";

const fixture = JSON.parse(readFileSync(new URL("./fixtures/homebody-litter.json", import.meta.url), "utf8"));
const tick = () => new Promise((r) => setImmediate(r));
const settle = async () => {
  for (let i = 0; i < 6; i++) await tick();
};
const SECRET = "hunter2-unique-secret";

const IDS = [
  "lt-panel", "lt-head", "lt-word", "lt-dot", "lt-online", "lt-lastseen", "lt-line", "lt-gauges",
  "lt-drawer-pct", "lt-drawer-bar", "lt-drawer-fill", "lt-litter-pct", "lt-litter-fill", "lt-facts",
  "lt-buttons", "lt-clean", "lt-reset", "lt-confirm", "lt-confirm-text", "lt-confirm-go", "lt-confirm-cancel",
  "lt-sent", "lt-error", "lt-note", "lt-controls", "lt-bright", "lt-bright-v", "lt-lock", "lt-sleep",
  "lt-sleep-window", "lt-volume", "lt-volume-v", "lt-controls-error", "lt-cats-panel", "lt-cats",
  "lt-cats-empty", "lt-recent-panel", "lt-recent", "lt-recent-empty", "litter-signin", "lts-state",
  "lts-form", "lts-email", "lts-password", "lts-go", "lts-out", "lts-signout", "lts-note", "lts-error", "lts-ok",
];

function build(over = {}) {
  const doc = fakeDocument();
  for (const id of IDS) doc.add(id, id === "lts-form" ? "form" : "div");
  const signedOut = doc.add("lt-signedout");
  const out = doc.createElement("p");
  out.className = "lt-out-word";
  signedOut.append(out, doc.createElement("a"));
  for (const id of ["lt-night", "lt-wait"]) {
    const group = doc.add(id);
    for (const v of id === "lt-night" ? ["auto", "on", "off"] : ["3", "7", "15", "25", "30"]) {
      const chip = doc.createElement("button");
      chip.className = "chip";
      chip.dataset.value = v;
      group.append(chip);
    }
  }
  const status = doc.createElement("span");
  status.setAttribute("data-status", "litter");
  doc.root.append(status);
  doc.byId.get("lt-bright-v");
  const state = { now: 1_000_000, doc: parseLitterText(JSON.stringify({ litter: structuredClone(fixture) })) };
  const calls = [];
  const timers = [];
  const refreshes = [];
  const responder = over.responder || (async () => ({ status: 200, body: { litter: fixture } }));
  let card;
  const deps = {
    document: doc,
    getDoc: () => state.doc,
    applyDoc: (d) => {
      state.doc = d;
      card.onDoc(d);
    },
    refresh: async () => {
      refreshes.push(state.now);
    },
    post: async (path, body) => {
      calls.push({ path, body: structuredClone(body) });
      return responder(path, body);
    },
    formatTime: (ms) => new Date(ms).toISOString().slice(11, 16),
    now: () => state.now,
    setInterval: (fn, ms) => {
      timers.push({ fn, ms });
      return timers.length;
    },
    clearInterval: (id) => {
      timers[id - 1] = null;
    },
  };
  card = createLitterCard(deps);
  card.wire();
  card.onDoc(state.doc);
  return { doc, card, calls, state, timers, refreshes, el: (id) => doc.byId.get(id) };
}

const commands = (calls) => calls.filter((c) => c.path.endsWith("/command")).map((c) => [c.body.action, c.body.value]);
const staleOk = { status: 200, body: { litter: fixture } };

test("a 504'd setting is not sent again when another setting changes while it is in flight", async () => {
  let release;
  const held = new Promise((r) => (release = r));
  const h = build({
    responder: async (_p, body) => (body.action === "volume" ? held : staleOk),
  });
  h.card.edit({ volume: 55 }, { delayMs: 0 });
  await settle();
  h.card.edit({ panel_lock: true }, { delayMs: 0 });
  release({ status: 504, body: { error: "slow" } });
  await settle();
  assert.deepEqual(commands(h.calls), [["volume", 55], ["panel_lock", true]]);
});

test("a refused setting is not sent again when another setting changes, and its control goes back", async () => {
  let release;
  const held = new Promise((r) => (release = r));
  const h = build({
    responder: async (_p, body) => (body.action === "volume" ? held : staleOk),
  });
  h.card.edit({ volume: 55 }, { delayMs: 0 });
  await settle();
  h.card.edit({ panel_lock: true }, { delayMs: 0 });
  release({ status: 409, body: { error: "The box is offline." } });
  await settle();
  assert.deepEqual(commands(h.calls), [["volume", 55], ["panel_lock", true]]);
  assert.equal(h.card.view().volume, 40);
  assert.equal(h.card.settingsNotice(), "The box is offline.");
});

test("an accepted setting is not sent again within the 2 s before the next poll shows it", async () => {
  const h = build();
  h.card.edit({ volume: 55 }, { delayMs: 0 });
  await settle();
  h.state.now += 1000;
  h.card.edit({ panel_lock: true }, { delayMs: 0 });
  await settle();
  assert.deepEqual(commands(h.calls), [["volume", 55], ["panel_lock", true]]);
  assert.equal(h.card.view().volume, 55);
});

test("a refusal keeps another accepted setting that the stale document has not shown yet", async () => {
  const h = build({ responder: async (_p, body) => (body.action === "wait_time" ? { status: 409, body: {} } : staleOk) });
  h.card.edit({ volume: 55 }, { delayMs: 0 });
  await settle();
  h.card.edit({ wait_time: 15 }, { delayMs: 0 });
  await settle();
  assert.equal(h.card.view().volume, 55);
  assert.equal(h.card.view().waitMinutes, 7);
});

test("the pending sentence goes when the hold ends", async () => {
  const h = build({ responder: async () => ({ status: 504, body: {} }) });
  h.card.edit({ volume: 55 }, { delayMs: 0 });
  await settle();
  assert.match(h.card.settingsNotice(), /waiting/i);
  assert.equal(h.card.view().volume, 55);
  h.state.now += 26000;
  assert.equal(h.card.view().volume, 40);
  assert.equal(h.card.settingsNotice(), "");
});

test("a double tap on Start sends one command", async () => {
  const h = build();
  await h.el("lt-clean").click();
  await h.el("lt-confirm-go").click();
  await h.el("lt-confirm-go").click();
  await settle();
  assert.deepEqual(commands(h.calls), [["clean", undefined]]);
});

test("Start waits for the second tap: nothing is sent by the first", async () => {
  const h = build();
  await h.el("lt-clean").click();
  assert.equal(h.calls.length, 0);
  assert.equal(h.el("lt-confirm").hidden, false);
  await h.el("lt-confirm-cancel").click();
  assert.equal(h.calls.length, 0);
});

test("the command notice ends with the poll and does not linger", async () => {
  const h = build();
  await h.el("lt-clean").click();
  await h.el("lt-confirm-go").click();
  await settle();
  assert.match(h.card.notice(), /Waiting for the litter box/);
  h.state.now += 26000;
  await h.timers[0].fn();
  assert.equal(h.card.notice(), "");
});

test("an old command error clears on the next tap", async () => {
  let n = 0;
  const h = build({ responder: async () => (n++ === 0 ? { status: 409, body: { error: "Offline." } } : staleOk) });
  await h.el("lt-clean").click();
  await h.el("lt-confirm-go").click();
  await settle();
  assert.equal(h.card.notice(), "Offline.");
  await h.el("lt-reset").click();
  assert.equal(h.card.notice(), "");
});

const signIn = async (h, status) => {
  h.el("lts-email").value = "x@example.invalid";
  h.el("lts-password").value = SECRET;
  await h.el("lts-form").dispatch("submit");
  await settle();
};

for (const [name, responder] of [
  ["200", async () => ({ status: 200, body: { robot: true } })],
  ["401", async () => ({ status: 401, body: { error: "Whisker did not accept that sign-in" } })],
  ["403", async () => ({ status: 403, body: { error: "Sign in to Whisker from the home Wi-Fi." } })],
  ["a thrown fetch", async () => { throw new Error("offline"); }],
]) {
  test(`sign-in clears both fields after ${name}, sends the password once, and it is nowhere else`, async () => {
    const h = build({ responder });
    await signIn(h);
    assert.equal(h.el("lts-email").value, "");
    assert.equal(h.el("lts-password").value, "");
    assert.equal(h.calls.length, 1);
    assert.ok(h.calls[0].path.endsWith("/sign-in"));
    assert.equal(h.calls[0].body.password, SECRET);
    assert.ok(!everything(h.doc).includes(SECRET), "password found in the page");
  });
}

test("a command never carries the password after a sign-in", async () => {
  const h = build();
  await signIn(h);
  h.card.edit({ volume: 55 }, { delayMs: 0 });
  await settle();
  const later = h.calls.filter((c) => c.path.endsWith("/command"));
  assert.ok(later.length > 0);
  assert.ok(!JSON.stringify(later).includes(SECRET));
});

// ---- Round 2 ------------------------------------------------------------------

const only504 = (key) => async (_p, body) => (body.action === key ? { status: 504, body: {} } : staleOk);

test("A: a 504'd value tapped again is sent again and shows the pending sentence again", async () => {
  const h = build({ responder: only504("volume") });
  h.card.edit({ volume: 55 }, { delayMs: 0 });
  await settle();
  assert.match(h.card.settingsNotice(), /waiting/i);
  h.card.edit({ volume: 55 }, { delayMs: 0 });
  await settle();
  assert.deepEqual(commands(h.calls), [["volume", 55], ["volume", 55]]);
  assert.match(h.card.settingsNotice(), /waiting/i);
});

test("A: re-tapping a 504'd value right after the hold expires sends it", async () => {
  const h = build({ responder: only504("volume") });
  h.card.edit({ volume: 55 }, { delayMs: 0 });
  await settle();
  h.state.now += 26000;
  h.card.onDoc(h.state.doc); // the poll that follows the expiry, before anything redraws
  h.card.edit({ volume: 55 }, { delayMs: 0 });
  await settle();
  assert.deepEqual(commands(h.calls), [["volume", 55], ["volume", 55]]);
});

test("A: a hold never outlives its write: tapping an accepted value again still ends with the document", async () => {
  const h = build();
  h.card.edit({ volume: 55 }, { delayMs: 0 });
  await settle();
  h.card.edit({ volume: 55 }, { delayMs: 0 }); // nothing to send: the hub already has it
  await settle();
  assert.equal(commands(h.calls).length, 1);
  h.state.now += 26000; // the document never showed 55
  assert.equal(h.card.view().volume, 40);
});

test("B: a refusal leaves a newer unsent edit of the same key on screen", async () => {
  let release;
  const held = new Promise((r) => (release = r));
  const second = new Promise(() => {}); // the newer write stays in flight
  let first = true;
  const h = build({
    responder: async (_p, body) => {
      if (body.action !== "volume") return staleOk;
      if (first) {
        first = false;
        return held;
      }
      return second;
    },
  });
  h.card.edit({ volume: 55 }, { delayMs: 0 });
  await settle();
  h.card.edit({ volume: 60 }, { delayMs: 0 });
  release({ status: 409, body: { error: "Offline." } });
  await settle();
  assert.deepEqual(commands(h.calls), [["volume", 55], ["volume", 60]]);
  assert.equal(h.card.view().volume, 60, "no flicker back to 40 while 60 is in flight");
});

test("C: editing another setting keeps the pending sentence for the first one", async () => {
  const h = build({ responder: only504("volume") });
  h.card.edit({ volume: 55 }, { delayMs: 0 });
  await settle();
  h.state.now += 10000;
  h.card.edit({ panel_lock: true }, { delayMs: 0 });
  await settle();
  assert.match(h.card.settingsNotice(), /waiting/i);
  assert.equal(h.card.view().volume, 55);
});
