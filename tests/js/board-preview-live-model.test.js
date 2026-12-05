import { test } from "node:test";
import assert from "node:assert/strict";
import {
  DEBOUNCE_MS,
  REFRESH_MS,
  TIMEOUT_MS,
  draftKey,
  isPng,
  liveBody,
  outcomeOf,
  slotNotes,
  standInLabel,
} from "../../roles/room_picker/files/site/board-preview-live-model.js";

const draft = {
  id: "b1",
  name: "Desk",
  layout: "halves",
  slots: [{ block: "weather", options: { units: "f" }, extra: 1 }, null, { block: "time", options: {} }],
};

test("constants", () => {
  assert.equal(DEBOUNCE_MS, 300);
  assert.equal(REFRESH_MS, 60000);
  assert.equal(TIMEOUT_MS, 5000);
});

test("liveBody keeps only layout and block, options per slot, never the name or id", () => {
  assert.deepEqual(liveBody(draft), {
    layout: "halves",
    slots: [{ block: "weather", options: { units: "f" } }, null, { block: "time", options: {} }],
  });
});

test("liveBody gives empty options when a slot has none", () => {
  assert.deepEqual(liveBody({ layout: "a", slots: [{ block: "time" }] }).slots, [{ block: "time", options: {} }]);
});

test("draftKey is stable across key order and ignores the name", () => {
  const a = { layout: "x", slots: [{ block: "weather", options: { a: 1, b: 2 } }] };
  const b = { name: "Other", layout: "x", slots: [{ options: { b: 2, a: 1 }, block: "weather" }] };
  assert.equal(draftKey(a), draftKey(b));
  assert.notEqual(draftKey(a), draftKey({ layout: "x", slots: [null] }));
});

test("outcomeOf maps every status", () => {
  const rows = [
    [200, "live"],
    [403, "tunnel"],
    [429, "retry"],
    [503, "retry"],
    [404, "unavailable"],
    [500, "unavailable"],
    [502, "unavailable"],
    [400, "invalid"],
    ["network", "unavailable"],
    ["timeout", "unavailable"],
  ];
  for (const [input, want] of rows) assert.equal(outcomeOf(input), want, String(input));
});

test("slotNotes names a slot with no data and a stale one", () => {
  const h = JSON.stringify({ renderer: "r", at: "2026-12-04T10:00:00-05:00", slots: ["live", "none", "stale", "none"] });
  const d = {
    layout: "x",
    slots: [{ block: "time", options: {} }, { block: "weather", options: {} }, { block: "garage", options: {} }, null],
  };
  assert.deepEqual(slotNotes(h, d), ["Weather has no data right now.", "Garage data is out of date."]);
});

test("slotNotes is empty for a missing or malformed header", () => {
  assert.deepEqual(slotNotes(null, draft), []);
  assert.deepEqual(slotNotes("not json", draft), []);
  assert.deepEqual(slotNotes('{"slots": 3}', draft), []);
});

test("standInLabel", () => {
  assert.equal(standInLabel("tunnel"), "Live preview only works on the home Wi-Fi.");
  assert.equal(standInLabel("unavailable"), "Sample preview. Live data is not available right now.");
  assert.equal(standInLabel("retry"), "Sample preview. Live data is not available right now.");
});

test("400 is an invalid draft, shown with the hub's own sentence", () => {
  assert.equal(outcomeOf(400), "invalid");
  assert.equal(standInLabel("invalid", "That is not a valid list of calendars."), "Sample preview. That is not a valid list of calendars.");
  assert.equal(standInLabel("invalid", ""), "Sample preview. This board cannot be drawn yet.");
  assert.equal(standInLabel("invalid", 5), "Sample preview. This board cannot be drawn yet.");
});

test("only a PNG reply counts as a picture", () => {
  assert.equal(isPng("image/png", "image/png"), true);
  assert.equal(isPng("image/png; charset=binary", "image/png"), true);
  assert.equal(isPng("text/html", "text/html"), false);
  assert.equal(isPng(null, "image/png"), false);
  assert.equal(isPng("image/png", "text/html"), false);
  assert.equal(isPng("image/png", ""), false);
});
