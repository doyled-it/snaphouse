// The request flows behind the Boards section: save and delete a board, change a frame's
// schedule and gap, pin a board, and the Show now text. The transport and clock are injected.
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  addEntry,
  createGapSaver,
  deleteBoard,
  holdLine,
  pinBoard,
  removeEntry,
  saveBoard,
  sentLine,
} from "../../roles/room_picker/files/site/boards-flows.js";

const BOARDS = [{ id: "desk", name: "Desk day" }, { id: "evening", name: "Evening" }];
const E1 = { id: "s1", board: "desk", days: ["mon", "tue"], start: "09:00", end: "17:00", alternate: null };

function recorder(replies) {
  const calls = [];
  const post = async (path, body) => {
    calls.push({ path, body });
    const next = replies.shift();
    return typeof next === "function" ? next(body) : next;
  };
  return { post, calls };
}

test("saving a board posts the cleaned body to /api/frame/boards/save and returns the stored board", async () => {
  const { post, calls } = recorder([{ ok: true, data: { board: { id: "desk-day", name: "Desk day", layout: "six", slots: Array(6).fill(null) } } }]);
  const draft = { id: null, name: " Desk day ", layout: "six", slots: Array(6).fill(null) };
  const out = await saveBoard(draft, post);
  assert.equal(out.ok, true);
  assert.equal(out.board.id, "desk-day");
  assert.equal(calls[0].path, "/api/frame/boards/save");
  assert.equal(calls[0].body.board.name, "Desk day");
  assert.equal("id" in calls[0].body.board, false);
});

test("a board that fails the page's own check is never sent", async () => {
  const { post, calls } = recorder([]);
  const out = await saveBoard({ id: null, name: "", layout: "six", slots: Array(6).fill(null) }, post);
  assert.deepEqual(out, { ok: false, message: "A board name is 1 to 40 characters." });
  assert.equal(calls.length, 0);
});

test("a refused save shows the hub's own sentence", async () => {
  const { post } = recorder([{ ok: false, status: 409, error: "There are already 12 boards. Delete one first." }]);
  const out = await saveBoard({ id: null, name: "A", layout: "six", slots: Array(6).fill(null) }, post);
  assert.deepEqual(out, { ok: false, message: "There are already 12 boards. Delete one first." });
});

test("deleting a used board is not sent: the page says where it is used", async () => {
  const { post, calls } = recorder([]);
  const out = await deleteBoard({ id: "desk", name: "Desk day" }, { scheduled: [{ frame: "Office", count: 1 }], pinned: [], total: 1 }, post);
  assert.deepEqual(out, { ok: false, message: "Desk day is in the Office schedule. Remove it from the schedule first." });
  assert.equal(calls.length, 0);
});

test("deleting an unused board posts its id once; a refusal (a schedule added elsewhere) shows the hub's sentence", async () => {
  const unused = { scheduled: [], pinned: [], total: 0 };
  const ok = recorder([{ ok: true, data: { id: "desk" } }]);
  assert.deepEqual(await deleteBoard({ id: "desk", name: "Desk day" }, unused, ok.post), { ok: true });
  assert.deepEqual(ok.calls, [{ path: "/api/frame/boards/delete", body: { id: "desk" } }]);
  const no = recorder([{ ok: false, status: 409, error: "That board is used by a schedule. Remove it from the schedule first." }]);
  assert.deepEqual(await deleteBoard({ id: "desk", name: "Desk day" }, unused, no.post), {
    ok: false,
    message: "That board is used by a schedule. Remove it from the schedule first.",
  });
});

test("adding an entry checks it, then posts the whole schedule with the entry appended and no gap", async () => {
  const ctx = { frame: "office", boards: BOARDS, schedule: [E1], gap: 5 };
  const reply = { ok: true, data: { schedule: [{ ...E1 }, { id: "s2" }], gap_minutes: 5 } };
  const { post, calls } = recorder([reply]);
  const entry = { id: null, board: "evening", days: ["sat"], start: "18:00", end: "22:00", alternate: null };
  const out = await addEntry(entry, ctx, post);
  assert.equal(out.ok, true);
  assert.equal(calls[0].path, "/api/frame/schedule");
  assert.equal(calls[0].body.frame, "office");
  assert.equal(calls[0].body.schedule.length, 2);
  assert.equal("gap_minutes" in calls[0].body, false);
});

test("an entry that overlaps is refused in place with the hub's sentence and never sent", async () => {
  const ctx = { frame: "office", boards: BOARDS, schedule: [E1], gap: 5 };
  const { post, calls } = recorder([]);
  const out = await addEntry({ id: null, board: "evening", days: ["mon"], start: "16:00", end: "18:00", alternate: null }, ctx, post);
  assert.deepEqual(out, { ok: false, message: '"Desk day" 09:00 to 17:00 overlaps "Evening" 16:00 to 18:00.' });
  assert.equal(calls.length, 0);
});

test("if the hub still refuses (the page was stale), its sentence is shown as written", async () => {
  const ctx = { frame: "office", boards: BOARDS, schedule: [], gap: 5 };
  const { post } = recorder([{ ok: false, status: 400, error: "That schedule entry names a board that does not exist." }]);
  const out = await addEntry({ id: null, board: "desk", days: ["mon"], start: "09:00", end: "10:00", alternate: null }, ctx, post);
  assert.deepEqual(out, { ok: false, message: "That schedule entry names a board that does not exist." });
});

test("removing an entry sends the schedule without it and hands back the one before for Undo", async () => {
  const ctx = { frame: "office", boards: BOARDS, schedule: [E1, { ...E1, id: "s2", days: ["sat"] }], gap: 5 };
  const { post, calls } = recorder([{ ok: true, data: { schedule: [{ ...E1, id: "s2", days: ["sat"] }], gap_minutes: 5 } }]);
  const out = await removeEntry("s1", ctx, post);
  assert.equal(out.ok, true);
  assert.deepEqual(out.undo, ctx.schedule);
  assert.deepEqual(calls[0].body.schedule.map((e) => e.id), ["s2"]);
  const missing = await removeEntry("nope", ctx, post);
  assert.equal(missing.ok, false);
});

test("pinning a board posts /api/frame/pin with what board; a bad pair is not sent", async () => {
  const { post, calls } = recorder([{ ok: true, data: { pin: { what: "board" } } }]);
  assert.equal((await pinBoard("office", "desk", "forever", post)).ok, true);
  assert.deepEqual(calls[0], { path: "/api/frame/pin", body: { frame: "office", what: "board", board: "desk", duration: "forever" } });
  const none = await pinBoard("office", "", "forever", post);
  assert.equal(none.ok, false);
  assert.equal(calls.length, 1);
});

test("the gap saves itself through one queue: one write in flight, the latest value last, with the current schedule", async () => {
  const states = [];
  const calls = [];
  const timers = [];
  const saver = createGapSaver({
    frame: "office",
    schedule: () => [E1],
    post: async (path, body) => {
      calls.push({ path, body });
      return { ok: true, data: { schedule: [E1], gap_minutes: body.gap_minutes } };
    },
    onState: (s) => states.push(s),
    onResult: () => {},
    onError: () => {},
    setTimer: (fn, ms) => timers.push({ fn, ms }) && timers.length,
    clearTimer: () => {},
  });
  saver.set(10);
  saver.set(15);
  await saver.flush();
  assert.equal(calls.length, 2);
  assert.equal(calls[0].path, "/api/frame/schedule");
  assert.equal(calls[calls.length - 1].body.gap_minutes, 15);
  assert.deepEqual(calls[0].body.schedule.map((e) => e.id), ["s1"]);
  assert.ok(states.includes("saved"));
});

test("a gap the hub refuses fails the save and shows its sentence, Retry sends it again", async () => {
  const errors = [];
  let n = 0;
  const saver = createGapSaver({
    frame: "office",
    schedule: () => [{ ...E1, alternate: 10 }],
    post: async () => (++n === 1 ? { ok: false, status: 400, error: "Alternating with art every 10 minutes is shorter than the 15 minute gap. Use 15 or more, or shorten the gap." } : { ok: true, data: { schedule: [], gap_minutes: 15 } }),
    onState: () => {},
    onResult: () => {},
    onError: (m) => errors.push(m),
    setTimer: () => 1,
    clearTimer: () => {},
  });
  saver.set(15);
  await saver.flush();
  assert.equal(errors.length, 1);
  assert.match(errors[0], /shorter than the 15 minute gap/);
  saver.retry();
  await saver.flush();
  assert.equal(n, 2);
  assert.equal(errors[errors.length - 1], null);
});

test("the Show now text: the hold, in plain words", () => {
  assert.equal(holdLine("Office"), "The frame redraws within about 25 seconds, ignoring the minimum gap and quiet hours. It holds the board for 10 minutes, then the schedule carries on.");
  const clock = (iso) => (iso === "2026-12-01T09:51:00-08:00" ? "9:51" : null);
  assert.equal(sentLine("Office", "2026-12-01T09:51:00-08:00", clock), "Sent. Office will show it within about 25 seconds and hold it until 9:51, then the schedule resumes.");
  assert.equal(sentLine("Office", null, clock), "Sent. Office will show it within about 25 seconds and hold it for 10 minutes, then the schedule resumes.");
});
