// The wall panel's Boards screen run under a fake DOM: a tap on a row sends nothing, Pin and
// Unpin send once, a busy screen ignores a second tap, errors show in the line, and the rows
// are kept (same nodes, same scroll) when the list changes.
import { test } from "node:test";
import assert from "node:assert/strict";
import { fakeDocument } from "./fake-dom.js";

globalThis.document = fakeDocument();
globalThis.window = {};
const { createBoardsScreen } = await import("../../roles/room_picker/files/site/panel-boards.js");

const slot = (block) => ({ block, options: {} });
const BOARDS = [
  { id: "desk", name: "Desk day", layout: "six", slots: [slot("time"), null, null, null, null, null] },
  { id: "glance", name: "Quick glance", layout: "focus", slots: [slot("calendar"), null, null, null, null] },
  { id: "meet", name: "Meetings", layout: "two-wide-four", slots: [slot("calendar"), null, null, null, null, null] },
];
const NOW = Date.parse("2026-12-01T16:00:00Z");
const deferred = () => {
  let resolve;
  const promise = new Promise((r) => (resolve = r));
  return { promise, resolve };
};

function setup(over = {}) {
  const state = { boards: BOARDS, pin: null, change: null, calls: [] };
  const host = {
    boardsInfo: () => ({
      control: { available: true, boardsAvailable: true, boards: state.boards, frames: { office: { pin: state.pin, schedule: [], gap: 5 } } },
      frame: "office",
      frameLabel: "Office",
      offline: false,
      probed: true,
    }),
    frameChange: () => state.change,
    post: over.post || (async (path, body) => {
      state.calls.push(["post", path, body]);
      return { ok: true, data: {} };
    }),
    refreshControl: async () => {
      if (over.afterPin) state.pin = over.afterPin;
    },
    showBoard: over.showBoard || (async (board) => {
      state.calls.push(["show", board]);
      return { ok: true, data: { command: { seq: 3, hold_until: "2026-12-01T09:50:00-08:00" } } };
    }),
    unpin: over.unpin || (async () => {
      state.calls.push(["unpin"]);
      state.pin = null;
      return { ok: true };
    }),
    clock: () => "9:50",
    now: () => NOW,
  };
  let screen = null;
  createBoardsScreen({ host, register: (name, node, render) => (screen = { name, node, render }) });
  const [line, list, actions] = screen.node.children;
  const [pinBtn, showBtn, unpinBtn] = actions.children;
  screen.render();
  return { state, screen, line, list, pinBtn, showBtn, unpinBtn, rows: () => list.children, render: () => screen.render() };
}

test("a tap on a row only chooses the board: nothing is posted, shown or unpinned", async () => {
  const t = setup();
  assert.equal(t.pinBtn.disabled, true);
  await t.rows()[1].click();
  assert.deepEqual(t.state.calls, []);
  assert.equal(t.rows()[1].dataset.selected, "true");
  assert.equal(t.pinBtn.disabled, false);
  assert.match(t.line.textContent, /Quick glance is chosen/);
});

test("Pin posts the board pin once, with the right body, and ignores a second tap while it is busy", async () => {
  const gate = deferred();
  const calls = [];
  const t = setup({ post: async (path, body) => (calls.push([path, body]), gate.promise) });
  await t.rows()[1].click();
  const first = t.pinBtn.click();
  await t.pinBtn.click();
  gate.resolve({ ok: true, data: {} });
  await first;
  assert.deepEqual(calls, [["/api/frame/pin", { frame: "office", what: "board", board: "glance", duration: "forever" }]]);
});

test("after a Pin the line says what is pinned, not the old Sent line", async () => {
  const t = setup({ afterPin: { what: "board", board: "glance", until: null } });
  await t.rows()[0].click();
  await t.showBtn.click();
  assert.match(t.line.textContent, /^Sent\. Office shows it/);
  await t.rows()[1].click();
  await t.pinBtn.click();
  assert.equal(t.line.textContent, "Pinned: Quick glance until you unpin.");
});

test("Unpin calls the hook once, clears the Sent line, and a refusal shows in the line", async () => {
  const t = setup();
  t.state.pin = { what: "board", board: "desk", until: null };
  t.render();
  assert.equal(t.unpinBtn.disabled, false);
  await t.unpinBtn.click();
  assert.equal(t.state.calls.filter((c) => c[0] === "unpin").length, 1);
  assert.equal(t.line.textContent, "Tap a board for Office, then Pin or Show now.");

  const failing = setup({ unpin: async () => ({ ok: false, error: "The frame is busy. Try again." }) });
  failing.state.pin = { what: "board", board: "desk", until: null };
  failing.render();
  await failing.unpinBtn.click();
  assert.equal(failing.line.textContent, "The frame is busy. Try again.");
  assert.equal(failing.line.dataset.tone, "warn");
});

test("a refused Pin and a refused Show now show the hub's sentence in the line", async () => {
  const pinFail = setup({ post: async () => ({ ok: false, error: "That board is gone." }) });
  await pinFail.rows()[0].click();
  await pinFail.pinBtn.click();
  assert.equal(pinFail.line.textContent, "That board is gone.");
  const showFail = setup({ showBoard: async () => ({ ok: false, error: "The frame did not answer." }) });
  await showFail.rows()[0].click();
  await showFail.showBtn.click();
  assert.equal(showFail.line.textContent, "The frame did not answer.");
});

test("the Sent line ends when the board change settles", async () => {
  const t = setup();
  await t.rows()[0].click();
  t.state.change = { action: "show_board", phase: "sent", text: "Sending to Office..." };
  await t.showBtn.click();
  assert.match(t.line.textContent, /^Sent\./);
  t.state.change = null;
  t.render();
  assert.equal(t.line.textContent, "Desk day is chosen. Pin it to Office or show it there now.");
});

test("the buttons name the frame", () => {
  const t = setup();
  assert.deepEqual([t.pinBtn.textContent, t.showBtn.textContent, t.unpinBtn.textContent], ["Pin to Office", "Show now on Office", "Unpin from Office"]);
});

test("rows are not buttons (a preview of divs inside a button is invalid), they are role=button divs", () => {
  const t = setup();
  for (const row of t.rows()) {
    assert.equal(row.tagName, "DIV");
    assert.equal(row.getAttribute("role"), "button");
    assert.equal(row.getAttribute("tabindex"), "0");
  }
});

test("a list change keeps the same row nodes and the scroll position, and only a changed board redraws its preview", () => {
  const t = setup();
  const before = [...t.rows()];
  t.list.scrollTop = 120;
  t.state.boards = [BOARDS[2], { ...BOARDS[0], name: "Desk day, early" }, BOARDS[1]];
  t.render();
  const after = [...t.rows()];
  assert.deepEqual(after.map((n) => before.indexOf(n)), [2, 0, 1], "same nodes, new order");
  assert.equal(t.list.scrollTop, 120);
  assert.equal(after[1].querySelector(".p-brow-name").textContent, "Desk day, early");
  t.state.boards = [BOARDS[2]];
  t.render();
  assert.equal(t.rows().length, 1);
});
