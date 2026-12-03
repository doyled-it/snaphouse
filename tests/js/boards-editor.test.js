// The board editor under a fake DOM: the calendar read happens once, unsaved changes are
// held when the owner leaves, and the Show now line says what the mockup says.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createBoardEditor } from "../../roles/room_picker/files/site/boards-editor.js";
import { createCalendarLoader } from "../../roles/room_picker/files/site/boards-flows.js";
import { flush, pageDocument } from "./page-harness.js";

const cal = { block: "calendar", options: { calendars: null } };
const BOARDS = [{ id: "desk", name: "Desk day", layout: "focus", slots: [cal, { block: "time", options: {} }, null, null, null] }];

function setup({ loadCalendars } = {}) {
  const doc = pageDocument();
  const control = { available: true, boardsAvailable: true, boards: BOARDS, frames: { office: { schedule: [], gap: 5, pin: null } } };
  const nav = [];
  const dirtyCalls = [];
  const calls = { calendars: 0 };
  const editor = createBoardEditor({
    document: doc,
    window: {},
    getControl: () => control,
    frameLabel: () => "Office",
    post: async () => ({ ok: true, data: {} }),
    toast: () => {},
    refreshControl: async () => {},
    sendShowBoard: async () => ({ ok: true, data: {} }),
    calendarLoader: createCalendarLoader(
      loadCalendars ||
        (async () => {
          calls.calendars += 1;
          return { ok: false, message: "Calendars can only be used from the home Wi-Fi." };
        }),
    ),
    clock: () => "9:51",
    navigate: (hash, opts) => nav.push({ hash, opts }),
    onDirty: (d) => dirtyCalls.push(d),
    setTimer: () => 1,
    clearTimer: () => {},
  });
  editor.wire();
  editor.open({ kind: "editor", frame: "office", board: "desk" });
  return { doc, editor, nav, dirtyCalls, calls };
}

test("a failing calendar read happens once however often the editor redraws; Try again asks once more", async () => {
  const { doc, editor, calls } = setup();
  await flush();
  editor.open({ kind: "editor", frame: "office", board: "desk" });
  doc.getElementById("be-name").value = "Desk";
  await doc.getElementById("be-name").dispatch("input");
  await flush();
  await flush();
  assert.equal(calls.calendars, 1);
  const opts = doc.getElementById("be-options");
  assert.match(opts.textContent, /home Wi-Fi/);
  const again = opts.querySelector("button");
  assert.ok(again && /Try again/.test(again.textContent));
  await again.click();
  await flush();
  assert.equal(calls.calendars, 2);
});

test("changes make the editor dirty and ask before the owner leaves", async () => {
  const { doc, editor, nav, dirtyCalls } = setup();
  assert.equal(editor.hasUnsaved(), false);
  doc.getElementById("be-name").value = "Desk night";
  await doc.getElementById("be-name").dispatch("input");
  assert.equal(editor.hasUnsaved(), true);
  assert.equal(dirtyCalls[dirtyCalls.length - 1], true);
  editor.askLeave("#listen");
  const prompt = doc.getElementById("be-leave");
  assert.equal(prompt.hidden, false);
  assert.match(prompt.textContent, /Discard changes\?/);
  const [discard, keep] = prompt.querySelectorAll("button");
  assert.equal(discard.textContent, "Discard");
  assert.equal(keep.textContent, "Keep editing");
  await keep.click();
  assert.equal(prompt.hidden, true);
  assert.equal(editor.hasUnsaved(), true);
  assert.equal(nav.length, 0);
  editor.askLeave("#gallery");
  await prompt.querySelectorAll("button")[0].click();
  assert.deepEqual(nav, [{ hash: "#gallery", opts: { replace: false } }]);
  assert.equal(editor.hasUnsaved(), false);
  assert.equal(dirtyCalls[dirtyCalls.length - 1], false);
});

test("a clean editor never asks", () => {
  const { doc, editor, nav } = setup();
  editor.askLeave("#listen");
  assert.equal(doc.getElementById("be-leave").hidden, true);
  assert.deepEqual(nav, [{ hash: "#listen", opts: { replace: false } }]);
});

test("the Show now line starts as the mockup words it", () => {
  const { doc } = setup();
  assert.equal(doc.getElementById("be-show-text").textContent, "Holds for 10 minutes, then the schedule resumes.");
  assert.match(doc.getElementById("be-pv-note").textContent, /Show on Office now pushes the real thing\./);
});
