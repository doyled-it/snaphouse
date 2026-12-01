// Event times read the local calendar; pin the zone so the fixed UTC samples are stable.
process.env.TZ = "UTC";
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { litterView, parseLitterText } from "../../roles/room_picker/files/site/litter-model.js";
import {
  ARM_MS,
  litterArm,
  mainView,
  settingsView,
  stepPercent,
} from "../../roles/room_picker/files/site/panel-litter-model.js";

const NOW = Date.parse("2026-11-25T21:20:00Z");
const fmt = (ms) => new Date(ms).toISOString().slice(11, 16);
function view(over = {}) {
  const l = JSON.parse(readFileSync(new URL("./fixtures/homebody-litter.json", import.meta.url), "utf8"));
  Object.assign(l.robot, over.robot || {});
  Object.assign(l.link, over.link || {});
  if ("signed_in" in over) l.signed_in = over.signed_in;
  if (over.robot === null) l.robot = null;
  return litterView(parseLitterText(JSON.stringify({ litter: l })), NOW, fmt);
}

test("ready: word, facts without the wait, two gauges, two buttons, cats and three recent lines", () => {
  const v = mainView(view());
  assert.equal(v.mode, "ready");
  assert.equal(v.word, "Ready");
  assert.equal(v.tone, "ok");
  assert.equal(v.sub, "Last clean 20:24 · 2 cycles today");
  assert.deepEqual(v.gauges.map((g) => [g.name, g.pct, g.warn]), [["Drawer", 72, false], ["Litter", 91, false]]);
  assert.deepEqual(v.buttons.map((b) => [b.action, b.label, b.disabled]), [["clean", "Clean now", false], ["reset_drawer", "Empty reset", false]]);
  assert.deepEqual(v.cats.map((c) => [c.name, c.weightText]), [["Tabby", "11.4 lb"], ["Smokey", "13.2 lb"]]);
  assert.equal(v.recent.length, 3);
  assert.equal(v.recent[0], "20:24 Clean");
  assert.equal(v.settingsEnabled, true);
});

test("offline: grey word, Last seen, every button disabled", () => {
  const v = mainView(view({ link: { ok: false } }));
  assert.equal(v.word, "Offline");
  assert.equal(v.tone, "dim");
  assert.equal(v.sub, "Last seen 7 min ago");
  assert.ok(v.buttons.every((b) => b.disabled));
  assert.equal(v.settingsEnabled, false);
});

test("cleaning disables Clean now only", () => {
  const v = mainView(view({ robot: { state: "cleaning", state_text: "Cleaning" } }));
  assert.deepEqual(v.buttons.map((b) => b.disabled), [true, false]);
});

test("signed out: no buttons and the phone is where to sign in, never a field on the panel", () => {
  const v = mainView(view({ signed_in: false }));
  assert.equal(v.mode, "signedout");
  assert.equal(v.word, "Not signed in");
  assert.equal(v.sub, "Sign in from your phone under Settings");
  assert.deepEqual(v.buttons, []);
  assert.deepEqual(v.cats, []);
});

test("no robot on the account says so", () => {
  const v = mainView(view({ robot: null }));
  assert.equal(v.mode, "norobot");
  assert.equal(v.word, "No litter box");
  assert.deepEqual(v.buttons, []);
});

test("a full drawer warns on its gauge", () => {
  const v = mainView(view({ robot: { drawer_percent: 100, drawer_full: true, state: "drawer_full", state_text: "Drawer full" } }));
  assert.equal(v.gauges[0].warn, true);
  assert.equal(v.tone, "warn");
});

test("the two-tap button: the first tap arms for 4 s, the second sends, never a third", () => {
  assert.equal(ARM_MS, 4000);
  const first = litterArm(null, { type: "tap", action: "clean" }, 1000);
  assert.equal(first.armed, true);
  assert.equal(first.label, "Tap to clean");
  assert.equal(first.send, false);
  const second = litterArm(first, { type: "tap", action: "clean" }, 2500);
  assert.equal(second.send, true);
  assert.equal(second.sendAction, "clean");
  assert.equal(second.armed, false);
  // after the send it is idle: the next tap arms again, it never sends on a stale arm
  assert.equal(litterArm(second, { type: "tap", action: "clean" }, 2600).send, false);
});

test("the arm expires, a different button re-arms, a disabled one never arms", () => {
  const first = litterArm(null, { type: "tap", action: "clean" }, 0);
  assert.equal(litterArm(first, { type: "tick" }, 4001).armed, false);
  assert.equal(litterArm(first, { type: "tap", action: "clean" }, 4001).send, false);
  const other = litterArm(first, { type: "tap", action: "reset_drawer" }, 500);
  assert.equal(other.armed, true);
  assert.equal(other.send, false);
  assert.equal(other.label, "Tap to reset");
  assert.equal(litterArm(null, { type: "tap", action: "clean", disabled: true }, 0).armed, false);
});

test("settings tiles: chips, steppers, switches and the sleep label", () => {
  const s = settingsView(view());
  assert.deepEqual(s.night.chips.map((c) => [c.label, c.on]), [["Auto", true], ["On", false], ["Off", false]]);
  assert.equal(s.brightness.text, "60%");
  assert.deepEqual(s.wait.chips.map((c) => [c.label, c.on]), [["3", false], ["7", true], ["15", false], ["25", false], ["30", false]]);
  assert.equal(s.volume.text, "40%");
  assert.equal(s.lock.on, false);
  assert.equal(s.sleep.label, "Sleep 23:00 to 07:00");
  assert.equal(s.sleep.on, true);
  assert.equal(s.sleep.disabled, false);
  assert.equal(s.disabled, false);
});

test("settings are disabled offline, and sleep is read-only when it varies by day", () => {
  assert.equal(settingsView(view({ link: { ok: false } })).disabled, true);
  const varies = settingsView(view({ robot: { sleep: { on: true, start: null, end: null, varies: true, toggle_ok: false } } }));
  assert.equal(varies.sleep.label, "Sleep varies by day");
  assert.equal(varies.sleep.disabled, true);
  assert.equal(settingsView(view({ robot: { volume: null } })).volume.text, "n/a");
});

test("stepPercent moves in steps of 5, snaps and stays in 0 to 100", () => {
  assert.equal(stepPercent(60, 1), 65);
  assert.equal(stepPercent(60, -1), 55);
  assert.equal(stepPercent(33, 1), 35);
  assert.equal(stepPercent(33, -1), 30);
  assert.equal(stepPercent(100, 1), 100);
  assert.equal(stepPercent(0, -1), 0);
  assert.equal(stepPercent(null, 1), null);
});
