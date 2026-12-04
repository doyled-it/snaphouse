// The board editor with the live preview: outline, tap to pick, one request per edit, the
// stand-in with the right sentence (and no toast) when the live picture is not available,
// and a clean stop when the editor is left.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createBoardEditor } from "../../roles/room_picker/files/site/boards-editor.js";
import { createCalendarLoader } from "../../roles/room_picker/files/site/boards-flows.js";
import { slotOutline } from "../../roles/room_picker/files/site/board-layouts.js";
import { flush, pageDocument } from "./page-harness.js";

const HEADER = JSON.stringify({ renderer: "r", at: "t", slots: ["live", "none", "live", "live", "live"] });
const BOARDS = [
  {
    id: "desk",
    name: "Desk day",
    layout: "focus",
    slots: [{ block: "time", options: {} }, { block: "weather", options: {} }, null, { block: "printer", options: { printer: null } }, null],
  },
];

function setup({ noTransport = false } = {}) {
  const doc = pageDocument();
  const control = { available: true, boardsAvailable: true, boards: BOARDS, frames: { office: { schedule: [], gap: 5, pin: null } } };
  let nextId = 1;
  let now = 0;
  const timers = new Map();
  const calls = [];
  const toasts = [];
  const revoked = [];
  let blobN = 0;
  const win = {
    AbortController,
    URL: { createObjectURL: () => `blob:${++blobN}`, revokeObjectURL: (u) => revoked.push(u) },
  };
  const editor = createBoardEditor({
    document: doc,
    window: win,
    getControl: () => control,
    frameLabel: () => "Office",
    post: async () => ({ ok: true, data: {} }),
    toast: (t) => toasts.push(t),
    refreshControl: async () => {},
    sendShowBoard: async () => ({ ok: true, data: {} }),
    calendarLoader: createCalendarLoader(async () => ({ ok: true, rows: [] })),
    clock: () => "9:51",
    navigate: () => {},
    onDirty: () => {},
    now: () => now,
    setTimer: (fn, ms) => {
      const id = nextId++;
      timers.set(id, { fn, at: now + ms });
      return id;
    },
    clearTimer: (id) => timers.delete(id),
    ...(noTransport
      ? {}
      : {
          transport: (body, signal) =>
            new Promise((resolve, reject) => {
              const call = { body, signal, resolve, reject };
              signal.addEventListener("abort", () => reject(Object.assign(new Error("aborted"), { name: "AbortError" })));
              calls.push(call);
            }),
        }),
  });
  editor.wire();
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
  const open = () => editor.open({ kind: "editor", frame: "office", board: "desk" });
  const live = (call, status = 200) => call.resolve({ status, header: HEADER, blob: { name: "b" } });
  const el = (id) => doc.getElementById(id);
  return { doc, editor, calls, toasts, revoked, advance, open, live, el, timers };
}

async function showLive(h) {
  h.open();
  h.advance(300);
  h.live(h.calls[0]);
  await flush();
}

test("a live picture shows with the live note, the image, and no stand-in", async () => {
  const h = setup();
  h.open();
  h.advance(300);
  assert.equal(h.calls.length, 1);
  h.live(h.calls[0]);
  await flush();
  assert.equal(h.el("be-live").hidden, false);
  assert.equal(h.el("be-preview").hidden, true);
  assert.equal(h.el("be-live-img").src, "blob:1");
  assert.match(h.el("be-pv-note").textContent, /This is how Office will draw it now, with the house's live data\./);
  assert.match(h.el("be-pv-note").textContent, /Weather has no data right now\./);
  assert.match(h.el("be-live-img").alt, /Slot 1, Time/);
  assert.match(h.el("be-live-img").alt, /Slot 3, empty/);
});

test("the outline sits on the tapped slot in percent of the stage, for every slot", async () => {
  const h = setup();
  await showLive(h);
  const out = h.el("be-outline");
  assert.equal(out.hidden, false);
  for (const i of [0, 1, 4]) {
    const slotRow = h.el("be-slots").children[i];
    await slotRow.querySelector("select").dispatch("focus");
    const o = slotOutline("focus", i);
    assert.equal(out.style.left, `${o.left}%`);
    assert.equal(out.style.top, `${o.top}%`);
    assert.equal(out.style.width, `${o.width}%`);
    assert.equal(out.style.height, `${o.height}%`);
  }
});

test("tapping the picture picks the slot under the tap; a tap in a gap picks nothing", async () => {
  const h = setup();
  await showLive(h);
  const img = h.el("be-live-img");
  img.getBoundingClientRect = () => ({ left: 100, top: 50, width: 400, height: 240 });
  const tap = (px, py) => img.dispatch("click", { clientX: 100 + (px / 800) * 400, clientY: 50 + (py / 480) * 240 });
  await tap(700, 400); // slot 4 (small, bottom right)
  assert.equal(h.el("be-options").children[0].textContent, "Slot 5: Empty");
  await tap(100, 400); // slot 1... index 1
  assert.match(h.el("be-options").children[0].textContent, /^Slot 2: Weather/);
  await tap(203, 400); // the gap between columns
  assert.match(h.el("be-options").children[0].textContent, /^Slot 2: Weather/);
  assert.equal(h.calls.length, 1, "picking a slot never asks for a new picture");
});

test("a draft change asks once after the debounce; a name edit asks for nothing", async () => {
  const h = setup();
  await showLive(h);
  const select = h.el("be-slots").children[2].querySelector("select");
  select.value = "temp";
  await select.dispatch("change");
  select.value = "time";
  await select.dispatch("change");
  assert.equal(h.calls.length, 1);
  h.advance(299);
  assert.equal(h.calls.length, 1);
  h.advance(1);
  assert.equal(h.calls.length, 2);
  assert.equal(h.calls[1].body.slots[2].block, "time");
  h.el("be-name").value = "New name";
  await h.el("be-name").dispatch("input");
  h.advance(1000);
  assert.equal(h.calls.length, 2);
});

test("while the live picture shows, the printer state chooser is hidden; the stand-in brings it back", async () => {
  const h = setup();
  h.open();
  await h.el("be-slots").children[3].querySelector("select").dispatch("focus");
  const chooser = () => h.el("be-options").querySelectorAll("button").filter((b) => b.textContent === "Idle");
  assert.equal(chooser().length, 1, "stand-in: chooser shown");
  h.advance(300);
  h.live(h.calls[0]);
  await flush();
  assert.equal(chooser().length, 0, "live: chooser hidden");
  // A new edit that ends 404 returns to the stand-in.
  const select = h.el("be-slots").children[2].querySelector("select");
  select.value = "temp";
  await select.dispatch("change");
  await h.el("be-slots").children[3].querySelector("select").dispatch("focus");
  h.advance(300);
  h.calls[1].resolve({ status: 404 });
  await flush();
  assert.equal(chooser().length, 1);
});

for (const [name, result, label] of [
  ["403", { status: 403 }, "Live preview only works on the home Wi-Fi."],
  ["404", { status: 404 }, "Sample preview. Live data is not available right now."],
  ["a network error", null, "Sample preview. Live data is not available right now."],
]) {
  test(`${name} shows the stand-in with its sentence and never a toast`, async () => {
    const h = setup();
    h.open();
    h.advance(300);
    if (result) h.calls[0].resolve(result);
    else h.calls[0].reject(new Error("offline"));
    await flush();
    assert.equal(h.el("be-live").hidden, true);
    assert.equal(h.el("be-preview").hidden, false);
    assert.equal(h.el("be-pv-note").textContent, label);
    assert.deepEqual(h.toasts, []);
    assert.equal(h.el("be-error").hidden, true);
  });
}

test("close stops the loader: the blob URL is revoked and a late answer does nothing", async () => {
  const h = setup();
  h.open();
  h.advance(300);
  const late = h.calls[0];
  h.editor.close();
  late.resolve({ status: 200, header: HEADER, blob: { name: "b" } });
  await flush();
  assert.equal(h.el("be-live").hidden, true);
  await showLiveAgain(h);
  h.editor.close();
  assert.equal(h.revoked.length, 1);
  assert.equal(h.timers.size, 0);
});

async function showLiveAgain(h) {
  h.open();
  h.advance(300);
  h.live(h.calls[h.calls.length - 1]);
  await flush();
}

test("refresh asks again for the same draft only while the editor is open", async () => {
  const h = setup();
  h.editor.refresh();
  h.advance(1000);
  assert.equal(h.calls.length, 0, "closed: nothing");
  await showLive(h);
  h.editor.refresh();
  h.advance(300);
  assert.equal(h.calls.length, 2);
  assert.deepEqual(h.calls[1].body, h.calls[0].body);
  h.editor.close();
  h.editor.refresh();
  h.advance(1000);
  assert.equal(h.calls.length, 2);
});

test("without a transport the editor keeps the stand-in and its old note", () => {
  const h = setup({ noTransport: true });
  h.open();
  assert.equal(h.el("be-live").hidden, true);
  assert.equal(h.el("be-preview").hidden, false);
  assert.match(h.el("be-pv-note").textContent, /A close copy of the frame/);
});

import { readFileSync } from "node:fs";
const ROOMS = readFileSync(new URL("../../roles/room_picker/files/site/rooms.js", import.meta.url), "utf8");

test("rooms.js supplies the transport (guarded POST) and a 60 s refresh through page-timers, never in panel mode", () => {
  const editorDeps = ROOMS.slice(ROOMS.indexOf("const boardEditor = createBoardEditor("));
  assert.match(editorDeps, /transport:\s*liveTransport/);
  const fn = ROOMS.slice(ROOMS.indexOf("async function liveTransport("));
  const body = fn.slice(0, fn.indexOf("\n}\n"));
  assert.match(body, /apiRequest\("\/api\/board-preview"/);
  assert.match(body, /X-Board-Preview/);
  assert.match(body, /signal/);
  assert.match(ROOMS, /if \(!PANEL_MODE\) \{\s*timers\.add\(\(\) => boardEditor\.refresh\(\), REFRESH_MS\);/);
  assert.match(ROOMS, /import \{ REFRESH_MS \} from "\.\/board-preview-live-model\.js";/);
});

test("the live preview modules never load on the wall panel", () => {
  for (const f of ["panel.js", "panel-boards.js"]) {
    const src = readFileSync(new URL(`../../roles/room_picker/files/site/${f}`, import.meta.url), "utf8");
    assert.doesNotMatch(src, /board-preview-live|boards-editor/, f);
  }
});
