// Fixture: tests/js/fixtures/homebody-litter.json (a byte copy of homebody's sample, invented values).
// Event times read the local calendar; pin the zone so the fixed UTC samples are stable.
process.env.TZ = "UTC";
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  parseLitterText,
  litterView,
  eventTime,
  settingsFromDoc,
  changedCommands,
  sparkline,
  commandBody,
  commandOutcome,
  errorLine,
  signInBody,
  checkSignIn,
  signInOutcome,
  pollMs,
  afterCommandPoll,
  WAIT_CHOICES,
} from "../../roles/room_picker/files/site/litter-model.js";

const NOW = Date.parse("2026-11-25T21:20:00Z");
const fmt = (ms) => new Date(ms).toISOString().slice(11, 16);
const sample = JSON.parse(readFileSync(new URL("./fixtures/homebody-litter.json", import.meta.url), "utf8"));

function make(over = {}) {
  const litter = structuredClone(sample);
  if (over.robot === null) litter.robot = null;
  else Object.assign(litter.robot, over.robot || {});
  if (over.link) Object.assign(litter.link, over.link);
  if ("signed_in" in over) litter.signed_in = over.signed_in;
  if (over.cats) litter.cats = over.cats;
  if (over.recent) litter.recent = over.recent;
  return parseLitterText(JSON.stringify({ litter }));
}
const view = (over) => litterView(make(over), NOW, fmt);

test("parseLitterText: a missing, null or unusable litter block is null", () => {
  assert.equal(parseLitterText("not json"), null);
  assert.equal(parseLitterText("{}"), null);
  assert.equal(parseLitterText('{"litter": null}'), null);
  assert.equal(parseLitterText('{"litter": []}'), null);
  assert.equal(parseLitterText('{"litter": {"signed_in": "yes"}}'), null);
  assert.equal(parseLitterText('{"litter": {"signed_in": true}}'), null);
});

test("parseLitterText keeps the fixture's values and every null the contract allows", () => {
  const doc = make();
  assert.equal(doc.signedIn, true);
  assert.equal(doc.robot.state, "ready");
  assert.equal(doc.robot.drawer, 72);
  assert.equal(doc.cats.length, 2);
  const bare = make({ robot: { wait_minutes: null, volume: null, night_light: { mode: null, brightness: null }, sleep: { on: null, start: null, end: null, varies: false, toggle_ok: false } } });
  assert.equal(bare.robot.waitMinutes, null);
  assert.equal(bare.robot.nightMode, null);
  assert.equal(make({ robot: null }).robot, null);
});

test("ready: word, tone, bars, facts and enabled controls", () => {
  const v = view();
  assert.equal(v.mode, "ready");
  assert.equal(v.word, "Ready");
  assert.equal(v.tone, "ok");
  assert.equal(v.online, true);
  assert.equal(v.drawer.pct, 72);
  assert.equal(v.drawer.warn, false);
  assert.equal(v.litter.pct, 91);
  assert.equal(v.facts, "Last clean 20:24 · 2 cycles today · wait 7 min");
  assert.equal(v.lastSeen, null);
  assert.equal(v.controlsEnabled, true);
  assert.equal(v.clean.disabled, false);
  assert.equal(v.reset.disabled, false);
});

test("cleaning is busy and the Clean now button waits", () => {
  const v = view({ robot: { state: "cleaning", state_text: "Cleaning" } });
  assert.equal(v.word, "Cleaning");
  assert.equal(v.tone, "busy");
  assert.equal(v.clean.disabled, true);
  assert.equal(v.reset.disabled, false);
});

test("drawer full is a warning, and the bar warns at 90 percent", () => {
  const v = view({ robot: { state: "drawer_full", state_text: "Drawer full", drawer_full: true, drawer_percent: 100 } });
  assert.equal(v.tone, "warn");
  assert.equal(v.drawer.warn, true);
  assert.equal(view({ robot: { drawer_percent: 90 } }).drawer.warn, true);
  assert.equal(view({ robot: { drawer_percent: 89 } }).drawer.warn, false);
});

test("the word comes from state_text; fault and paused warn, unknown is dim", () => {
  assert.equal(view({ robot: { state: "fault", state_text: "Needs attention" } }).tone, "warn");
  assert.equal(view({ robot: { state: "paused", state_text: "Paused" } }).tone, "warn");
  assert.equal(view({ robot: { state: "cat_detected", state_text: "Cat inside" } }).word, "Cat inside");
  assert.equal(view({ robot: { state: "unknown", state_text: "Unknown" } }).tone, "dim");
});

test("offline (robot offline or link down): grey word, Last seen, every control disabled", () => {
  for (const over of [
    { robot: { online: false, state: "offline", state_text: "Offline" } },
    { link: { ok: false, error: "Whisker could not be reached." } },
  ]) {
    const v = view(over);
    assert.equal(v.tone, "dim");
    assert.equal(v.word, "Offline");
    assert.equal(v.online, false);
    assert.equal(v.lastSeen, over.robot ? "Offline" : "Last seen 7 min ago");
    assert.equal(v.controlsEnabled, false);
    assert.equal(v.clean.disabled, true);
    assert.equal(v.reset.disabled, true);
    assert.equal(v.sleep.disabled, true);
  }
  const never = view({ link: { ok: false, last_seen: null } });
  assert.equal(never.lastSeen, "Not seen yet");
});

test("signed out: one line and a link to Settings, no robot view", () => {
  const v = view({ signed_in: false });
  assert.equal(v.mode, "signedout");
  assert.equal(v.line, "Sign in under Settings");
  assert.equal(v.cats.length, 0);
});

test("an account with no robot says so and shows nothing to control", () => {
  const v = view({ robot: null });
  assert.equal(v.mode, "norobot");
  assert.equal(v.line, "No litter box was found on this account.");
});

test("robot settings come straight from the robot", () => {
  const v = view();
  assert.equal(v.nightMode, "auto");
  assert.equal(v.brightness, 60);
  assert.equal(v.panelLock, false);
  assert.equal(v.waitMinutes, 7);
  assert.equal(v.volume, 40);
  assert.deepEqual(WAIT_CHOICES, [3, 7, 15, 25, 30]);
});

test("sleep: the window, varies, and a switch that is read-only when toggle_ok is false", () => {
  const ok = view().sleep;
  assert.equal(ok.on, true);
  assert.equal(ok.text, "23:00 to 07:00");
  assert.equal(ok.disabled, false);
  const varies = view({ robot: { sleep: { on: true, start: null, end: null, varies: true, toggle_ok: false } } }).sleep;
  assert.equal(varies.text, "varies by day");
  assert.equal(varies.disabled, true);
  const none = view({ robot: { sleep: { on: null, start: null, end: null, varies: false, toggle_ok: false } } }).sleep;
  assert.equal(none.on, false);
  assert.equal(none.disabled, true);
  const off = view({ robot: { sleep: { on: false, start: null, end: null, varies: false, toggle_ok: true } } }).sleep;
  assert.equal(off.text, "");
  assert.equal(off.disabled, false);
});

test("cats: a trend only from two readings, last visit, and no profile weight is invented", () => {
  const [tabby, smokey] = view().cats;
  assert.equal(tabby.name, "Tabby");
  assert.equal(tabby.weight, "11.4");
  assert.deepEqual(tabby.trend, [11.2, 11.3, 11.4]);
  assert.equal(tabby.lastVisit, "last visit 20:22");
  assert.equal(smokey.weight, "13.2");
  assert.equal(smokey.trend, null);
  const empty = view({ cats: [{ id: "p", name: "Pip", weight_lb: null, weights: [], last_visit: null }] }).cats[0];
  assert.equal(empty.weight, null);
  assert.equal(empty.lastVisit, "no visits yet");
});

test("sparkline makes points inside the box, flat series sit in the middle", () => {
  const pts = sparkline([1, 2, 3], 100, 20).split(" ");
  assert.equal(pts.length, 3);
  assert.equal(pts[0].split(",")[0], "0.0");
  assert.equal(pts[2].split(",")[0], "100.0");
  const flat = sparkline([5, 5], 100, 20).split(" ");
  assert.equal(flat[0].split(",")[1], "10.0");
});

test("recent lines name the cat for a visit when the id is known", () => {
  const lines = view().recent;
  assert.equal(lines[0], "20:24 Clean");
  assert.equal(lines[1], "20:22 Tabby visit");
  assert.equal(lines[2], "18:44 Interrupted");
  const stray = view({ recent: [{ at: "2026-11-25T10:00:00Z", event: "visit", label: "Visit", cat: "gone" }] }).recent;
  assert.deepEqual(stray, ["10:00 Visit"]);
});

test("settingsFromDoc and changedCommands map robot settings to commands", () => {
  const written = settingsFromDoc(make());
  assert.deepEqual(written, { night_light_mode: "auto", night_light_brightness: 60, panel_lock: false, sleep_mode: true, wait_time: 7, volume: 40 });
  assert.deepEqual(changedCommands(written, { ...written }), []);
  assert.deepEqual(changedCommands(written, { ...written, volume: 55, panel_lock: true }), [
    { action: "panel_lock", value: true },
    { action: "volume", value: 55 },
  ]);
});

test("commandBody validates exactly as the contract's table does", () => {
  assert.deepEqual(commandBody("clean"), { action: "clean" });
  assert.deepEqual(commandBody("reset_drawer"), { action: "reset_drawer" });
  assert.equal(commandBody("clean", 1), null);
  assert.deepEqual(commandBody("night_light_mode", "off"), { action: "night_light_mode", value: "off" });
  assert.equal(commandBody("night_light_mode", "dim"), null);
  assert.deepEqual(commandBody("night_light_brightness", 0), { action: "night_light_brightness", value: 0 });
  assert.equal(commandBody("night_light_brightness", 101), null);
  assert.equal(commandBody("night_light_brightness", true), null);
  assert.equal(commandBody("night_light_brightness", 5.5), null);
  assert.deepEqual(commandBody("panel_lock", true), { action: "panel_lock", value: true });
  assert.equal(commandBody("panel_lock", 1), null);
  assert.deepEqual(commandBody("sleep_mode", false), { action: "sleep_mode", value: false });
  assert.deepEqual(commandBody("wait_time", 15), { action: "wait_time", value: 15 });
  assert.equal(commandBody("wait_time", 10), null);
  assert.deepEqual(commandBody("volume", 100), { action: "volume", value: 100 });
  assert.equal(commandBody("volume", "40"), null);
  assert.equal(commandBody("bogus"), null);
});

test("commandOutcome: applied, pending on 504, put the control back on a refusal", () => {
  assert.deepEqual(commandOutcome(200, {}), { kind: "applied" });
  const pending = commandOutcome(504, { error: "x" });
  assert.equal(pending.kind, "pending");
  assert.match(pending.text, /not confirmed|waiting/i);
  const refused = commandOutcome(502, { error: "Whisker could not be reached." });
  assert.equal(refused.kind, "error");
  assert.equal(refused.revert, true);
  assert.equal(refused.text, "Whisker could not be reached.");
  assert.equal(commandOutcome(401, { error: "Sign in again." }).kind, "signin");
  for (const status of [403, 409, 429]) assert.equal(commandOutcome(status, {}).kind, "error");
});

test("errorLine uses the hub's sentence, else a plain default", () => {
  assert.equal(errorLine(409, { error: "Sleep mode differs by day. Change it in the app." }), "Sleep mode differs by day. Change it in the app.");
  assert.equal(errorLine(409, {}), "The litter box can't do that right now.");
  assert.equal(errorLine(429, null), "Too many tries. Wait a moment and try again.");
  assert.equal(errorLine(403, {}), "That can't be done from here right now.");
  assert.equal(errorLine(500, {}), "Something went wrong. Try again.");
  assert.equal(errorLine(409, { error: "x".repeat(400) }), "The litter box can't do that right now.");
});

test("sign-in: the password lives only in the sign-in body", () => {
  assert.equal(checkSignIn("", "pw"), "Enter the Whisker email and password.");
  assert.equal(checkSignIn("a@b.c", ""), "Enter the Whisker email and password.");
  assert.equal(checkSignIn("a@b.c", "pw"), "");
  const secret = "hunter2-unique-secret";
  assert.deepEqual(signInBody(" a@b.c ", secret), { email: "a@b.c", password: secret });
  // No other builder can be handed the password.
  const others = [
    commandBody("clean"),
    commandBody("volume", 10),
    commandBody("night_light_mode", "on"),
    changedCommands(settingsFromDoc(make()), { volume: 20 }),
  ];
  assert.ok(!JSON.stringify(others).includes(secret));
  assert.equal(commandBody("volume", secret), null);
  assert.equal(commandBody("night_light_mode", secret), null);
});

test("signInOutcome shows the server's sentence as written and never echoes the password", () => {
  assert.deepEqual(signInOutcome(200, { robot: true }), { kind: "ok", text: "Signed in." });
  assert.equal(signInOutcome(200, { robot: false }).kind, "ok");
  assert.match(signInOutcome(200, { robot: false }).text, /no litter box/i);
  assert.equal(signInOutcome(401, { error: "Whisker did not accept that sign-in" }).text, "Whisker did not accept that sign-in");
  const tunnel = signInOutcome(403, {});
  assert.equal(tunnel.kind, "error");
  assert.match(tunnel.text, /house Wi-Fi/);
  assert.equal(tunnel.homeOnly, true);
  assert.equal(signInOutcome(429, {}).kind, "error");
  const secret = "hunter2-unique-secret";
  const leaked = signInOutcome(401, { error: `Bad login for ${secret}` }, secret);
  assert.ok(!leaked.text.includes(secret));
  assert.ok(!JSON.stringify(signInOutcome(200, { robot: true, password: secret }, secret)).includes(secret));
});

test("polling: 15 s on the litter tab, a minute elsewhere, 2 s for 25 s after a command", () => {
  assert.equal(pollMs(true), 15000);
  assert.equal(pollMs(false), 60000);
  assert.deepEqual(afterCommandPoll(), { everyMs: 2000, forMs: 25000 });
});

// Local-time helpers: eventTime reads the viewer's own calendar, so the tests build
// their instants from local components and never depend on the machine's zone.
const local = (y, mo, d, h, mi) => new Date(y, mo - 1, d, h, mi).getTime();
const clock = (ms) => {
  const d = new Date(ms);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
};

test("eventTime: clock today, Yesterday plus clock, weekday and date before that", () => {
  const now = local(2026, 11, 30, 9, 15);
  assert.equal(eventTime(local(2026, 11, 30, 0, 8), now, clock), "00:08");
  assert.equal(eventTime(local(2026, 11, 29, 23, 59), now, clock), "Yesterday 23:59");
  assert.equal(eventTime(local(2026, 11, 26, 0, 8), now, clock), "Thu 26 Nov, 00:08");
  assert.equal(eventTime(local(2025, 12, 31, 22, 5), now, clock), "Wed 31 Dec, 22:05");
});

test("eventTime: yesterday holds across a month boundary", () => {
  const now = local(2026, 12, 1, 7, 0);
  assert.equal(eventTime(local(2026, 11, 30, 18, 30), now, clock), "Yesterday 18:30");
});

test("litterView: facts, cat visits and Recent use the event time wording", () => {
  const now = local(2026, 11, 30, 9, 15);
  const doc = make({
    robot: { last_clean: new Date(local(2026, 11, 29, 8, 0)).toISOString() },
    cats: [{ id: "c1", name: "Mimi", weight_lb: 9.1, weights: [], last_visit: new Date(local(2026, 11, 26, 0, 8)).toISOString() }],
    recent: [
      { at: new Date(local(2026, 11, 30, 7, 5)).toISOString(), event: "clean", label: "Clean", cat: null },
      { at: new Date(local(2026, 11, 29, 20, 0)).toISOString(), event: "visit", label: "Visit", cat: "c1" },
      { at: new Date(local(2026, 11, 26, 0, 8)).toISOString(), event: "clean", label: "Clean", cat: null },
    ],
  });
  const v = litterView(doc, now, clock);
  assert.match(v.facts, /^Last clean Yesterday 08:00/);
  assert.equal(v.cats[0].lastVisit, "last visit Thu 26 Nov, 00:08");
  assert.deepEqual(v.recent, ["07:05 Clean", "Yesterday 20:00 Mimi visit", "Thu 26 Nov, 00:08 Clean"]);
});

test("offline robot: the status line uses the robot's own last seen, not the hub link", () => {
  const now = local(2026, 11, 30, 9, 15);
  const robot = (last_seen) => ({ online: false, state: "offline", state_text: "Offline", last_seen });
  const at = (y, mo, d, h, mi) => new Date(local(y, mo, d, h, mi)).toISOString();
  const since = litterView(make({ robot: robot(at(2026, 11, 26, 0, 8)) }), now, clock);
  assert.equal(since.lastSeen, "Offline since Thu 26 Nov, 00:08");
  assert.equal(litterView(make({ robot: robot(at(2026, 11, 30, 3, 2)) }), now, clock).lastSeen, "Offline since 03:02");
  assert.equal(litterView(make({ robot: robot(at(2026, 11, 29, 3, 2)) }), now, clock).lastSeen, "Offline since yesterday 03:02");
  assert.equal(litterView(make({ robot: robot(null) }), now, clock).lastSeen, "Offline");
});

test("link down keeps the link time for the link line", () => {
  const v = view({ link: { ok: false, error: "Whisker could not be reached." } });
  assert.equal(v.lastSeen, "Last seen 7 min ago");
});
