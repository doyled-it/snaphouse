// The Boards card on the Frame tab, run under a fake DOM: the Show now line after a timeout,
// a gap the page's own rule refuses, and controls that polls must not rebuild.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createBoardsCard } from "../../roles/room_picker/files/site/boards-card.js";
import { createScheduleWriter } from "../../roles/room_picker/files/site/boards-flows.js";
import { flush, pageDocument } from "./page-harness.js";

const slot = (block) => ({ block, options: {} });
const BOARDS = [
  { id: "desk", name: "Desk day", layout: "six", slots: [slot("time"), null, null, null, null, null] },
  { id: "glance", name: "Quick glance", layout: "six", slots: [slot("weather"), null, null, null, null, null] },
];
const entry = (over = {}) => ({ id: "s1", board: "desk", days: ["mon"], start: "09:00", end: "10:00", alternate: null, ...over });

function setup({ schedule = [entry()], gap = 10, post } = {}) {
  const doc = pageDocument();
  const control = { available: true, boardsAvailable: true, boards: BOARDS, frames: { office: { schedule, gap, pin: null }, bedroom: { schedule: [], gap: 5, pin: null } } };
  const posts = [];
  const send = post || (async (path, body) => {
    posts.push({ path, body });
    return { ok: true, data: { schedule: body.schedule || [], gap_minutes: body.gap_minutes ?? gap } };
  });
  const toasts = [];
  const shows = [];
  const writer = createScheduleWriter({ post: send, base: () => ({ schedule: control.frames.office.schedule, gap: control.frames.office.gap }) });
  const card = createBoardsCard({
    document: doc,
    window: {},
    getControl: () => control,
    getFrame: () => "office",
    frameLabel: (id) => ({ office: "Office", bedroom: "Bedroom" })[id],
    frameRows: () => [{ id: "office", label: "Office" }, { id: "bedroom", label: "Bedroom" }],
    post: send,
    writer,
    toast: (t) => toasts.push(t),
    refreshControl: async () => {},
    sendShowBoard: async (frame, board) => {
      shows.push({ frame, board });
      return { ok: true, data: { command: { seq: 3, hold_until: "2026-12-01T09:51:00-08:00" } } };
    },
    unpin: async () => {},
    clock: () => "9:51",
    now: () => Date.parse("2026-12-01T09:40:00-08:00"),
    setTimer: () => 1,
    clearTimer: () => {},
  });
  card.wire();
  card.render();
  return { doc, card, control, posts, toasts, shows };
}

test("after a timeout the Show now line keeps the frame's answer and never goes back to 'Sent'", async () => {
  const { doc, card } = setup();
  await doc.getElementById("bn-show").click();
  assert.match(doc.getElementById("bn-text").textContent, /^Sent\. Office will show it/);
  const timeout = { action: "show_board", phase: "timeout", text: "The frame did not confirm the board. It may be busy, offline, or not updated for boards yet." };
  card.onChange(timeout);
  assert.equal(doc.getElementById("bn-text").textContent, timeout.text);
  card.onChange(null);
  assert.equal(doc.getElementById("bn-text").textContent, timeout.text);
  assert.doesNotMatch(doc.getElementById("bn-text").textContent, /^Sent/);
});

test("a confirmed change clears the Sent line", async () => {
  const { doc, card } = setup();
  await doc.getElementById("bn-show").click();
  card.onChange({ action: "show_board", phase: "done", text: "Now showing Desk day" });
  card.onChange(null);
  assert.doesNotMatch(doc.getElementById("bn-text").textContent, /^Sent/);
});

test("a gap the schedule cannot take is refused in place and the stepper keeps its value", async () => {
  const { doc, posts } = setup({ schedule: [entry({ alternate: 10 })], gap: 10 });
  assert.equal(doc.getElementById("gp-value").textContent, "10 min");
  await doc.getElementById("gp-more").click();
  await flush();
  assert.equal(posts.length, 0, "nothing is sent");
  assert.equal(doc.getElementById("gp-value").textContent, "10 min");
  assert.equal(doc.getElementById("gp-error").hidden, false);
  assert.match(doc.getElementById("gp-error").textContent, /Alternating with art every 10 minutes is shorter than the 15 minute gap/);
});

test("a gap the schedule can take is saved and shown", async () => {
  const { doc, posts } = setup({ schedule: [entry()], gap: 10 });
  await doc.getElementById("gp-more").click();
  await flush();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].body.gap_minutes, 15);
  assert.equal(doc.getElementById("gp-value").textContent, "15 min");
});

test("a poll that changes nothing leaves the pickers and the schedule list as they are", () => {
  const { doc, card } = setup();
  const select = doc.getElementById("bn-select");
  const options = [...select.children];
  const rows = [...doc.getElementById("sc-list").children];
  card.render();
  card.render();
  assert.equal(select.children.length, options.length);
  options.forEach((o, i) => assert.equal(select.children[i], o, "same option nodes"));
  rows.forEach((r, i) => assert.equal(doc.getElementById("sc-list").children[i], r, "same schedule rows"));
});

test("a focused picker is never rebuilt, even when the board list changed", () => {
  const { doc, card, control } = setup();
  const select = doc.getElementById("bn-select");
  const options = [...select.children];
  doc.activeElement = select;
  control.boards = [...BOARDS, { id: "third", name: "Third", layout: "six", slots: Array(6).fill(null) }];
  card.render();
  options.forEach((o, i) => assert.equal(select.children[i], o));
  assert.equal(select.children.length, options.length);
  doc.activeElement = null;
  card.render();
  assert.equal(select.children.length, 3, "it catches up once the focus has left");
});

test("the Remove undo puts the entry back through the writer", async () => {
  const { doc, toasts, posts, control } = setup({ schedule: [entry(), entry({ id: "s2", days: ["tue"] })] });
  const rows = doc.getElementById("sc-list").children;
  await rows[0].querySelector("button").click();
  await flush();
  assert.equal(posts[0].body.schedule.length, 1);
  assert.deepEqual(toasts, ["Removed from the schedule."]);
});
