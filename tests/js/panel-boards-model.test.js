// The wall panel's Boards screen rules: which boards, which buttons work, what the line says.
import { test } from "node:test";
import assert from "node:assert/strict";
import { boardsView, panelSentLine, selectedBoard } from "../../roles/room_picker/files/site/panel-boards-model.js";

const BOARDS = [
  { id: "desk", name: "Desk day", layout: "six", slots: [] },
  { id: "glance", name: "Quick glance", layout: "focus", slots: [] },
  { id: "meet", name: "Meetings", layout: "two-wide-four", slots: [] },
];
const control = (pin = null, extra = {}) => ({
  available: true,
  boardsAvailable: true,
  boards: BOARDS,
  frames: { office: { pin, schedule: [], gap: 5 } },
  ...extra,
});
const NOW = Date.parse("2026-12-01T16:00:00Z");
const base = (over = {}) => ({ control: control(), frame: "office", frameLabel: "Office", offline: false, selected: null, now: NOW, ...over });

test("a selection that is no longer a board reads as none", () => {
  assert.equal(selectedBoard("desk", BOARDS), "desk");
  assert.equal(selectedBoard("gone", BOARDS), null);
  assert.equal(selectedBoard(null, BOARDS), null);
});

test("every board is a row, none selected or pinned to start with", () => {
  const v = boardsView(base());
  assert.equal(v.visible, true);
  assert.deepEqual(v.rows.map((r) => r.id), ["desk", "glance", "meet"]);
  assert.ok(v.rows.every((r) => !r.selected && !r.pinned));
  assert.equal(v.rows[0].line, "Tap to choose");
  assert.equal(v.rows[0].board.layout, "six");
});

test("nothing selected: Pin and Show now are off, Unpin is off with no pin", () => {
  const v = boardsView(base());
  assert.deepEqual([v.pin.enabled, v.showNow.enabled, v.unpin.enabled], [false, false, false]);
  assert.equal(v.line, "Tap a board for Office, then Pin or Show now.");
});

test("a selected board turns on Pin and Show now but never Unpin", () => {
  const v = boardsView(base({ selected: "glance" }));
  assert.deepEqual([v.pin.enabled, v.showNow.enabled, v.unpin.enabled], [true, true, false]);
  assert.equal(v.rows[1].selected, true);
  assert.equal(v.rows[1].line, "Chosen");
  assert.equal(v.line, "Quick glance is chosen. Pin it to Office or show it there now.");
});

test("a pinned board is marked, turns Unpin on, and says so", () => {
  const v = boardsView(base({ control: control({ what: "board", board: "desk" }) }));
  assert.equal(v.rows[0].pinned, true);
  assert.equal(v.rows[0].line, "Pinned on Office");
  assert.equal(v.unpin.enabled, true);
  assert.equal(v.line, "Pinned: Desk day until you unpin.");
});

test("choosing the board that is already pinned leaves Pin off, another board turns it on", () => {
  const pinned = control({ what: "board", board: "desk" });
  assert.equal(boardsView(base({ control: pinned, selected: "desk" })).pin.enabled, false);
  assert.equal(boardsView(base({ control: pinned, selected: "desk" })).showNow.enabled, true);
  assert.equal(boardsView(base({ control: pinned, selected: "meet" })).pin.enabled, true);
});

test("a picture pin is not a board pin, but Unpin works on it and Pin says it replaces it", () => {
  const v = boardsView(base({ control: control({ what: "art", piece: "x" }), selected: "desk" }));
  assert.equal(v.unpin.enabled, true);
  assert.ok(v.rows.every((r) => !r.pinned));
  assert.equal(v.line, "Desk day is chosen. Pinning it to Office replaces what is pinned there.");
  assert.equal(boardsView(base({ control: control({ what: "art", piece: "x" }) })).line, "Pinned: this picture until you unpin.");
});

test("the section is hidden when the hub has no frame control, no boards key, an unknown frame or the frame is offline", () => {
  for (const over of [
    { control: null },
    { control: { available: false, boardsAvailable: false, boards: [], frames: {} } },
    { control: control(null, { boardsAvailable: false }) },
    { control: control(null, { frames: {} }) },
    { offline: true },
  ]) {
    assert.equal(boardsView(base(over)).visible, false, JSON.stringify(over));
  }
});

test("an empty board list is visible, with every button off and a plain line", () => {
  const v = boardsView(base({ control: control(null, { boards: [] }) }));
  assert.equal(v.visible, true);
  assert.equal(v.rows.length, 0);
  assert.equal(v.line, "No boards yet. Make one on a phone.");
});

test("the Show now line names the frame, the 25 seconds and the hold end time", () => {
  const clock = (iso) => (iso === "2026-12-01T15:50:00Z" ? "9:50" : null);
  assert.equal(panelSentLine("Office", "2026-12-01T15:50:00Z", clock), "Sent. Office shows it within about 25 seconds, held until 9:50.");
  assert.equal(panelSentLine("Office", null, clock), "Sent. Office shows it within about 25 seconds, held for 10 minutes.");
});

test("no copy says hub, seq, API or homebody, and none has an em dash", () => {
  const lines = [boardsView(base()).line, boardsView(base({ selected: "desk" })).line, panelSentLine("Office", null, null)];
  for (const l of lines) assert.doesNotMatch(l, /hub|seq|api|homebody|\u2014/i);
});

import { boardsRouteVisible } from "../../roles/room_picker/files/site/panel-boards-model.js";

test("the Boards route is kept until the first frame read finishes, then follows the view", () => {
  assert.equal(boardsRouteVisible({ ...base({ control: null, offline: true }), probed: false }), true);
  assert.equal(boardsRouteVisible({ ...base({ control: null }), probed: true }), false);
  assert.equal(boardsRouteVisible({ ...base(), probed: true }), true);
});

import { showNowText } from "../../roles/room_picker/files/site/panel-boards-model.js";

test("Show now keeps the sent line (with the hold end time) up while the frame is still changing", () => {
  const sent = { frame: "office", text: "Sent. Office shows it within about 25 seconds, held until 9:50.", until: 1000 };
  const args = { sent, frame: "office", now: 500, fallback: "fallback" };
  assert.equal(showNowText({ ...args, view: { action: "show_board", phase: "sent", text: "Sending to Office..." } }), sent.text);
  assert.equal(showNowText({ ...args, view: { action: "show_board", phase: "changing", text: "Changing to Desk day" } }), sent.text);
  assert.equal(showNowText({ ...args, view: null }), sent.text);
});

test("Show now: a timeout or failure, then the confirmation, speak for themselves; the line ends with the hold", () => {
  const sent = { frame: "office", text: "SENT", until: 1000 };
  const args = { sent, frame: "office", now: 500, fallback: "fallback" };
  assert.equal(showNowText({ ...args, view: { action: "show_board", phase: "timeout", text: "did not confirm" } }), "did not confirm");
  assert.equal(showNowText({ ...args, view: { action: "show_board", phase: "failed", text: "could not show it" } }), "could not show it");
  assert.equal(showNowText({ ...args, view: { action: "show_board", phase: "done", text: "Now showing Desk day" } }), "Now showing Desk day");
  assert.equal(showNowText({ ...args, sent: null, view: null }), "fallback");
  assert.equal(showNowText({ ...args, now: 1500, view: null }), "fallback");
  assert.equal(showNowText({ ...args, frame: "other", view: null }), "fallback");
});

test("Show now: a change that is not a board (Next, Back) does not change the line", () => {
  assert.equal(showNowText({ sent: null, frame: "office", now: 1, fallback: "fallback", view: { action: "next", phase: "sent", text: "Sending to Office..." } }), "fallback");
});

test("choosing the pinned board keeps the pinned line, choosing another says it is chosen", () => {
  const pinned = control({ what: "board", board: "desk" });
  assert.equal(boardsView(base({ control: pinned, selected: "desk" })).line, "Pinned: Desk day until you unpin.");
  assert.equal(boardsView(base({ control: pinned, selected: "meet" })).line, "Meetings is chosen. Pinning it to Office replaces what is pinned there.");
});

// ---- fix round: timed and expired pins, frame names, any live pin ----

import { clock12FromIso } from "../../roles/room_picker/files/site/rooms-model.js";

const UNTIL = "2026-12-01T09:50:00-08:00";
const FUTURE = Date.parse("2026-12-01T09:50:00-08:00") - 3600_000;
const PAST = Date.parse("2026-12-01T09:50:00-08:00") + 3600_000;

test("a timed board pin says when it ends, and Pin stays on for that board so it can be made permanent", () => {
  const timed = control({ what: "board", board: "desk", until: UNTIL });
  const v = boardsView(base({ control: timed, now: FUTURE, selected: "desk" }));
  assert.equal(v.line, `Pinned: Desk day until ${clock12FromIso(UNTIL)}.`);
  assert.equal(v.pin.enabled, true);
  assert.equal(v.unpin.enabled, true);
  assert.equal(v.rows[0].pinned, true);
});

test("a forever pin keeps Pin off for its own board", () => {
  const forever = control({ what: "board", board: "desk", until: null });
  assert.equal(boardsView(base({ control: forever, selected: "desk" })).pin.enabled, false);
});

test("an expired pin is no pin: nothing marked, Unpin off, the plain line", () => {
  const expired = control({ what: "board", board: "desk", until: UNTIL });
  const v = boardsView(base({ control: expired, now: PAST }));
  assert.ok(v.rows.every((r) => !r.pinned));
  assert.equal(v.unpin.enabled, false);
  assert.equal(v.line, "Tap a board for Office, then Pin or Show now.");
});

test("the buttons and lines name the frame", () => {
  const v = boardsView(base({ selected: "desk", frameLabel: "Nightstand" }));
  assert.equal(v.pin.label, "Pin to Nightstand");
  assert.equal(v.showNow.label, "Show now on Nightstand");
  assert.equal(v.unpin.label, "Unpin from Nightstand");
  assert.match(v.line, /Nightstand/);
});
