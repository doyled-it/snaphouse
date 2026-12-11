// The Settings Calendars section and the Claude feed status line: pure rules.
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  ADD_NOTE,
  FEED_POLL_MS,
  FRESH_S,
  addBody,
  addOutcome,
  checkColor,
  checkLink,
  colorBody,
  feedView,
  formatAdded,
  hostKind,
  parseCalendars,
  parseFeedStatus,
  removeBody,
  removeOutcome,
  rowLabel,
} from "../../roles/room_picker/files/site/calendars-model.js";

// An invented link with a canary fragment. It must never appear in any output.
const CANARY = "canary-7f3a9c";
const LINK = `https://calendar.google.com/calendar/ical/invented%40example.invalid/private-${CANARY}/basic.ics`;

const LIST = [
  { id: "cal-1", kind: "google", added: "2026-11-30", color: "#aa3366", color_source: "calendar", ok: true, last_ok: "2026-12-01T09:00:00Z" },
  { id: "cal-2", kind: "proton", added: "2026-11-30", color: null, color_source: null, ok: false, last_ok: null },
];

test("parseCalendars reads the rows and never a link", () => {
  const rows = parseCalendars([...LIST, { id: "bad id", kind: "google", added: "2026-11-30" }, "nope", { id: "cal-3", kind: "other", added: "2026-11-30" }]);
  assert.deepEqual(rows.map((r) => r.id), ["cal-1", "cal-2"]);
  assert.equal(rows[0].color, "#aa3366");
  assert.equal(rows[1].ok, false);
  assert.deepEqual(parseCalendars(null), []);
  assert.deepEqual(parseCalendars({}), []);
  assert.equal(JSON.stringify(parseCalendars([{ ...LIST[0], link: LINK }])).includes(CANARY), false);
});

test("a row reads as the provider and the date added, nothing else", () => {
  assert.equal(formatAdded("2026-11-30"), "30 Nov");
  assert.equal(formatAdded("2026-01-05"), "5 Jan");
  assert.equal(formatAdded("nope"), "");
  const rows = parseCalendars(LIST);
  assert.equal(rowLabel(rows[0]), "Google, added 30 Nov");
  assert.equal(rowLabel(rows[1]), "Proton, added 30 Nov");
});

test("the link check mirrors the hub's host rule and never repeats the link", () => {
  assert.equal(hostKind(LINK), "google");
  assert.equal(hostKind("https://calendar.proton.me/api/calendar/v1/url/abc/calendar.ics?CacheKey=x"), "proton");
  assert.equal(hostKind("http://calendar.google.com/x.ics"), null);
  assert.equal(hostKind("https://calendar.google.com.evil.invalid/x"), null);
  assert.equal(hostKind("https://user@calendar.google.com/x"), null);
  assert.equal(hostKind("https://calendar.google.com:8443/x"), null);
  assert.equal(hostKind("webcal://calendar.google.com/x"), null);
  assert.deepEqual(checkLink(LINK), { ok: true });
  assert.equal(checkLink("   ").error, "Paste the calendar link first.");
  const wrong = checkLink(`https://example.invalid/${CANARY}`);
  assert.equal(wrong.error, "Only private calendar links from Google Calendar or Proton Calendar work.");
  assert.equal(wrong.error.includes(CANARY), false);
  assert.equal(checkLink("x".repeat(5000)).error, "That link is too long.");
});

test("addBody is the only place the link is put in a request, trimmed, with an optional color", () => {
  assert.deepEqual(addBody(`  ${LINK} `), { link: LINK });
  assert.deepEqual(addBody(LINK, "#00ff00"), { link: LINK, color: "#00ff00" });
  assert.equal(addBody(LINK, "green"), null);
  assert.equal(addBody("   "), null);
});

test("colors are #rrggbb or cleared; remove and color bodies check the id", () => {
  assert.equal(checkColor("#aabbcc").ok, true);
  assert.equal(checkColor("#abc").error, "The color must look like #rrggbb.");
  assert.deepEqual(colorBody("cal-1", "#aabbcc"), { id: "cal-1", color: "#aabbcc" });
  assert.deepEqual(colorBody("cal-1", null), { id: "cal-1", color: null });
  assert.equal(colorBody("cal-1", "red"), null);
  assert.equal(colorBody("Bad", null), null);
  assert.deepEqual(removeBody("cal-2"), { id: "cal-2" });
  assert.equal(removeBody("../x"), null);
});

test("add outcome: success names the new row; a refusal shows the hub's sentence; the link is never echoed", () => {
  const before = parseCalendars([LIST[0]]);
  const ok = addOutcome({ ok: true, data: LIST }, before, LINK);
  assert.deepEqual(ok, { ok: true, message: "Added. Proton, added 30 Nov", rows: parseCalendars(LIST) });
  const refused = addOutcome({ ok: false, status: 409, error: "That calendar is already added." }, before, LINK);
  assert.deepEqual(refused, { ok: false, message: "That calendar is already added." });
  const tunnel = addOutcome({ ok: false, status: 403, error: "Calendars can only be used from the home Wi-Fi." }, before, LINK);
  assert.equal(tunnel.message, "Calendars can only be used from the home Wi-Fi.");
  const blank = addOutcome({ ok: false, status: 403, error: "" }, before, LINK);
  assert.equal(blank.message, "Calendars can only be used from the home Wi-Fi.");
  const leaky = addOutcome({ ok: false, status: 502, error: `Could not read ${LINK}` }, before, LINK);
  assert.equal(leaky.message.includes(CANARY), false);
  assert.equal(leaky.message, "The calendar could not be added. Try again.");
  const garbled = addOutcome({ ok: true, data: "nope" }, before, LINK);
  assert.equal(garbled.ok, false);
  assert.equal(addOutcome({ ok: true, data: LIST }, parseCalendars(LIST), LINK).message, "Added.");
});

test("remove outcome shows the hub's sentence on a refusal", () => {
  assert.deepEqual(removeOutcome({ ok: true, data: [LIST[0]] }), { ok: true, rows: parseCalendars([LIST[0]]) });
  assert.deepEqual(removeOutcome({ ok: false, status: 404, error: "There is no such calendar." }), { ok: false, message: "There is no such calendar." });
  assert.equal(removeOutcome({ ok: true, data: "nope" }).ok, false);
});

test("the Settings copy never names ICS, API, hub or Mac", () => {
  assert.equal(ADD_NOTE, "Adding works on the home Wi-Fi, or anywhere once you are signed in.");
  for (const word of [/\bICS\b/i, /\bAPI\b/, /\bhub\b/i, /\bMQTT\b/]) assert.doesNotMatch(ADD_NOTE, word);
});

test("feed status: parse accepts only the documented shape", () => {
  assert.deepEqual(parseFeedStatus('{"configured": true, "last_post_age_s": 120}'), { configured: true, ageS: 120 });
  assert.deepEqual(parseFeedStatus('{"configured": true, "last_post_age_s": null}'), { configured: true, ageS: null });
  assert.deepEqual(parseFeedStatus('{"configured": false, "last_post_age_s": null}'), { configured: false, ageS: null });
  for (const bad of ["", "nope", "[]", "null", '{"configured": "yes"}', '{"configured": true, "last_post_age_s": -1}', '{"configured": true, "last_post_age_s": 1.5}', '{"last_post_age_s": 3}']) {
    assert.equal(parseFeedStatus(bad), null, bad);
  }
});

test("feed view: fresh, stale, waiting and not set up (a 404 or a bad reply is not set up)", () => {
  assert.equal(FRESH_S, 600);
  const fresh = feedView({ configured: true, ageS: 120 });
  assert.deepEqual(fresh, { tone: "ok", line: "Claude usage: last update 2 min ago.", note: "A small job on the Mac sends this about every 2 minutes." });
  const stale = feedView({ configured: true, ageS: 47 * 60 });
  assert.equal(stale.tone, "warn");
  assert.equal(stale.line, "Claude usage: last update 47 min ago. The boards show this block as out of date.");
  assert.equal(stale.note, "The Mac that sends this may be asleep. The rest of each board is unaffected.");
  assert.equal(feedView({ configured: true, ageS: 599 }).tone, "ok");
  assert.equal(feedView({ configured: true, ageS: 600 }).tone, "warn");
  assert.equal(feedView({ configured: true, ageS: 20 }).line, "Claude usage: last update less than a minute ago.");
  assert.equal(feedView({ configured: true, ageS: 3 * 3600 + 5 * 60 }).line, "Claude usage: last update 3 h 5 min ago. The boards show this block as out of date.");
  assert.equal(feedView({ configured: true, ageS: 3 * 3600 }).line, "Claude usage: last update 3 h ago. The boards show this block as out of date.");
  const waiting = feedView({ configured: true, ageS: null });
  assert.equal(waiting.tone, "warn");
  assert.equal(waiting.line, "Claude usage: no update yet.");
  const none = feedView({ configured: false, ageS: null });
  assert.deepEqual(none, { tone: "off", line: "Claude usage: not set up.", note: "The Claude block on a board stays empty until it is." });
  assert.deepEqual(feedView(null), none);
});

test("the feed is read once a minute while Settings shows", () => {
  assert.equal(FEED_POLL_MS, 60_000);
});

test("a refused feed status (the tunnel) is not 'not set up': it says the home Wi-Fi", async () => {
  const { feedBlockedView } = await import("../../roles/room_picker/files/site/calendars-model.js");
  const v = feedBlockedView();
  assert.equal(v.line, "Claude usage can only be checked from the home Wi-Fi.");
  assert.equal(v.tone, "off");
  assert.notEqual(v.line, feedView(null).line);
});
