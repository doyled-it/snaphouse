// The request flows behind the Boards section: save and delete a board, change a frame's
// schedule and gap, pin a board, and the Show now text. The transport and clock are injected.
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  createCalendarLoader,
  createGapSaver,
  createScheduleWriter,
  createShowNowText,
  deleteBoard,
  editorHoldLine,
  editorSentLine,
  holdLine,
  pinBoard,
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

test("pinning a board posts /api/frame/pin with what board; a bad pair is not sent", async () => {
  const { post, calls } = recorder([{ ok: true, data: { pin: { what: "board" } } }]);
  assert.equal((await pinBoard("office", "desk", "forever", post)).ok, true);
  assert.deepEqual(calls[0], { path: "/api/frame/pin", body: { frame: "office", what: "board", board: "desk", duration: "forever" } });
  const none = await pinBoard("office", "", "forever", post);
  assert.equal(none.ok, false);
  assert.equal(calls.length, 1);
});

test("the Show now text: the hold, in plain words", () => {
  assert.equal(holdLine("Office"), "The frame redraws within about 25 seconds, ignoring the minimum gap and quiet hours. It holds the board for 10 minutes, then the schedule carries on.");
  const clock = (iso) => (iso === "2026-12-01T09:51:00-08:00" ? "9:51" : null);
  assert.equal(sentLine("Office", "2026-12-01T09:51:00-08:00", clock), "Sent. Office will show it within about 25 seconds and hold it until 9:51, then the schedule resumes.");
  assert.equal(sentLine("Office", null, clock), "Sent. Office will show it within about 25 seconds and hold it for 10 minutes, then the schedule resumes.");
});

// ---- schedule writes: checked, then serialised per frame ---------------------- //

function writerWith(replies, base) {
  const calls = [];
  let n = 0;
  const post = async (path, body) => {
    calls.push({ path, body: JSON.parse(JSON.stringify(body)) });
    const reply = replies[n++];
    return typeof reply === "function" ? reply(body) : reply;
  };
  return { writer: createScheduleWriter({ post, base }), calls };
}

const echo = (body) => ({ ok: true, data: { schedule: body.schedule.map((e, i) => ({ ...e, id: e.id || `s${i + 9}` })), gap_minutes: "gap_minutes" in body ? body.gap_minutes : 5 } });

test("adding an entry checks it, then posts the whole schedule with the entry appended and no gap", async () => {
  const { writer, calls } = writerWith([echo], () => ({ schedule: [E1], gap: 5 }));
  const entry = { id: null, board: "evening", days: ["sat"], start: "18:00", end: "22:00", alternate: null };
  const out = await writer.add("office", entry, BOARDS);
  assert.equal(out.ok, true);
  assert.equal(calls[0].path, "/api/frame/schedule");
  assert.equal(calls[0].body.frame, "office");
  assert.equal(calls[0].body.schedule.length, 2);
  assert.equal("gap_minutes" in calls[0].body, false);
});

test("an entry that overlaps is refused in place with the hub's sentence and never sent", async () => {
  const { writer, calls } = writerWith([], () => ({ schedule: [E1], gap: 5 }));
  const out = await writer.add("office", { id: null, board: "evening", days: ["mon"], start: "16:00", end: "18:00", alternate: null }, BOARDS);
  assert.deepEqual(out, { ok: false, message: '"Desk day" 09:00 to 17:00 overlaps "Evening" 16:00 to 18:00.' });
  assert.equal(calls.length, 0);
});

test("if the hub still refuses (the page was stale), its sentence is shown as written", async () => {
  const { writer } = writerWith([{ ok: false, status: 400, error: "That schedule entry names a board that does not exist." }], () => ({ schedule: [], gap: 5 }));
  const out = await writer.add("office", { id: null, board: "desk", days: ["mon"], start: "09:00", end: "10:00", alternate: null }, BOARDS);
  assert.deepEqual(out, { ok: false, message: "That schedule entry names a board that does not exist." });
});

test("removing an entry sends the schedule without it and hands back the entry for Undo", async () => {
  const s2 = { ...E1, id: "s2", days: ["sat"] };
  const { writer, calls } = writerWith([echo], () => ({ schedule: [E1, s2], gap: 5 }));
  const out = await writer.remove("office", "s1");
  assert.equal(out.ok, true);
  assert.deepEqual(out.removed, E1);
  assert.deepEqual(calls[0].body.schedule.map((e) => e.id), ["s2"]);
  assert.equal((await writer.remove("office", "nope")).ok, false);
});

test("the gap is checked against the schedule before it is sent", async () => {
  const { writer, calls } = writerWith([], () => ({ schedule: [{ ...E1, alternate: 10 }], gap: 10 }));
  const out = await writer.setGap("office", 15);
  assert.equal(out.ok, false);
  assert.match(out.message, /shorter than the 15 minute gap/);
  assert.equal(calls.length, 0);
});

test("writes for one frame run one at a time and each is built from the previous reply, so a gap change during an add keeps the new entry", async () => {
  const order = [];
  let release;
  const gate = new Promise((r) => (release = r));
  const calls = [];
  const post = async (path, body) => {
    calls.push(JSON.parse(JSON.stringify(body)));
    order.push(`start ${calls.length}`);
    if (calls.length === 1) await gate;
    order.push(`end ${calls.length}`);
    return echo(body);
  };
  const writer = createScheduleWriter({ post, base: () => ({ schedule: [E1], gap: 5 }) });
  const entry = { id: null, board: "evening", days: ["sat"], start: "18:00", end: "22:00", alternate: null };
  const adding = writer.add("office", entry, BOARDS);
  const gapping = writer.setGap("office", 10);
  await flushTicks();
  assert.deepEqual(order, ["start 1"], "the gap write waits for the add");
  release();
  await Promise.all([adding, gapping]);
  assert.deepEqual(order, ["start 1", "end 1", "start 2", "end 2"]);
  assert.equal(calls[1].schedule.length, 2, "the gap write carries the entry the add just made");
  assert.equal(calls[1].gap_minutes, 10);
});

test("another frame's writes are never queued behind this one", async () => {
  let release;
  const gate = new Promise((r) => (release = r));
  const started = [];
  const post = async (path, body) => {
    started.push(body.frame);
    if (body.frame === "office") await gate;
    return echo(body);
  };
  const writer = createScheduleWriter({ post, base: () => ({ schedule: [], gap: 5 }) });
  const a = writer.setGap("office", 10);
  const b = writer.setGap("bedroom", 15);
  await flushTicks();
  assert.deepEqual(started, ["office", "bedroom"]);
  release();
  await Promise.all([a, b]);
});

test("undo after a remove puts the entry back without erasing an entry added meanwhile", async () => {
  const s2 = { ...E1, id: "s2", days: ["sat"], start: "10:00", end: "11:00" };
  let schedule = [E1, s2];
  const post = async (path, body) => {
    schedule = body.schedule.map((e, i) => ({ ...e, id: e.id || `s${i + 5}` }));
    return { ok: true, data: { schedule, gap_minutes: 5 } };
  };
  const writer = createScheduleWriter({ post, base: () => ({ schedule, gap: 5 }) });
  const removed = await writer.remove("office", "s1");
  const added = await writer.add("office", { id: null, board: "evening", days: ["sun"], start: "18:00", end: "19:00", alternate: null }, BOARDS);
  assert.equal(added.ok, true);
  const back = await writer.reinsert("office", removed.removed, BOARDS);
  assert.equal(back.ok, true);
  assert.equal(schedule.length, 3);
  assert.ok(schedule.some((e) => e.id === "s1"));
  assert.ok(schedule.some((e) => e.start === "18:00"));
});

test("undo gives the entry a new id when the hub reused its id for a later entry", async () => {
  let schedule = [{ ...E1, id: "s1", days: ["sat"], start: "10:00", end: "11:00" }];
  const post = async (path, body) => {
    schedule = body.schedule.map((e, i) => ({ ...e, id: e.id || `n${i}` }));
    return { ok: true, data: { schedule, gap_minutes: 5 } };
  };
  const writer = createScheduleWriter({ post, base: () => ({ schedule, gap: 5 }) });
  const old = { ...E1, id: "s1" };
  const back = await writer.reinsert("office", old, BOARDS);
  assert.equal(back.ok, true);
  assert.equal(schedule.length, 2);
  assert.equal(new Set(schedule.map((e) => e.id)).size, 2);
});

test("undo is a no-op when the entry is already back", async () => {
  const { writer, calls } = writerWith([], () => ({ schedule: [E1], gap: 5 }));
  const out = await writer.reinsert("office", E1, BOARDS);
  assert.equal(out.ok, true);
  assert.equal(calls.length, 0);
});

test("the gap saves itself through one queue: one write in flight, the latest value last", async () => {
  const states = [];
  const calls = [];
  const post = async (path, body) => {
    calls.push(body);
    return echo(body);
  };
  const writer = createScheduleWriter({ post, base: () => ({ schedule: [E1], gap: 5 }) });
  const saver = createGapSaver({ frame: "office", writer, onState: (s) => states.push(s), onResult: () => {}, onError: () => {}, setTimer: () => 1, clearTimer: () => {} });
  saver.set(10);
  saver.set(15);
  await saver.flush();
  assert.equal(calls.length, 2);
  assert.equal(calls[calls.length - 1].gap_minutes, 15);
  assert.ok(states.includes("saved"));
});

test("a gap the hub refuses fails the save and shows its sentence, Retry sends it again", async () => {
  const errors = [];
  let n = 0;
  const post = async (path, body) => (++n === 1 ? { ok: false, status: 400, error: "The gap is 5 to 60 minutes, in steps of 5." } : echo(body));
  const writer = createScheduleWriter({ post, base: () => ({ schedule: [], gap: 5 }) });
  const saver = createGapSaver({ frame: "office", writer, onState: () => {}, onResult: () => {}, onError: (m) => errors.push(m), setTimer: () => 1, clearTimer: () => {} });
  saver.set(15);
  await saver.flush();
  assert.equal(errors.length, 1);
  saver.retry();
  await saver.flush();
  assert.equal(n, 2);
  assert.equal(errors[errors.length - 1], null);
});

const flushTicks = () => new Promise((r) => setImmediate(r));

// ---- calendars for the editor: one read per open, retried only when asked ------- //

test("a failing calendar read is made once, however often the editor redraws", async () => {
  let calls = 0;
  const loader = createCalendarLoader(async () => {
    calls += 1;
    return { ok: false, message: "Calendars can only be used from the home Wi-Fi." };
  });
  let redraws = 0;
  const redraw = () => {
    redraws += 1;
    loader.ensure(redraw);
  };
  loader.ensure(redraw);
  loader.ensure(redraw);
  await flushTicks();
  loader.ensure(redraw);
  await flushTicks();
  assert.equal(calls, 1);
  assert.equal(redraws, 1, "one redraw when the read ended, and that redraw did not start another read");
  assert.equal(loader.state().error, "Calendars can only be used from the home Wi-Fi.");
});

test("Try again reads the calendars once more, and a good answer ends the error", async () => {
  let calls = 0;
  const loader = createCalendarLoader(async () => (++calls === 1 ? { ok: false, message: "x" } : { ok: true, rows: [{ id: "cal-1" }] }));
  loader.ensure(() => {});
  await flushTicks();
  assert.equal(loader.state().error, "x");
  loader.retry(() => {});
  await flushTicks();
  assert.equal(calls, 2);
  assert.deepEqual(loader.state(), { rows: [{ id: "cal-1" }], error: null, loading: false });
});

// ---- Show now text after a timeout or a confirmation ------------------------------ //

const clock = () => "9:51";

test("after a timeout the optimistic Sent line does not come back: the final text stays", () => {
  const t = createShowNowText();
  t.sent("office", sentLine("Office", "2026-12-01T09:51:00-08:00", clock), Date.parse("2026-12-01T09:51:00-08:00"));
  assert.match(t.text("office", Date.parse("2026-12-01T09:42:00-08:00"), "default"), /^Sent\./);
  t.onChange({ action: "show_board", phase: "changing", text: "Changing to Desk day" });
  assert.equal(t.text("office", 0, "default"), "Changing to Desk day");
  t.onChange({ action: "show_board", phase: "timeout", text: "The frame did not confirm the board." });
  assert.equal(t.text("office", 0, "default"), "The frame did not confirm the board.");
  t.onChange(null);
  assert.equal(t.text("office", 0, "default"), "The frame did not confirm the board.", "the settled change leaves its final text up");
});

test("a failed board change keeps its final text too", () => {
  const t = createShowNowText();
  t.sent("office", "Sent.", null);
  t.onChange({ action: "show_board", phase: "failed", text: "The frame could not show it. Try again." });
  t.onChange(null);
  assert.equal(t.text("office", 0, "default"), "The frame could not show it. Try again.");
});

test("once the frame confirms, the Sent line goes and the default returns", () => {
  const t = createShowNowText();
  t.sent("office", "Sent.", null);
  t.onChange({ action: "show_board", phase: "done", text: "Now showing Desk day" });
  assert.equal(t.text("office", 0, "default"), "Now showing Desk day");
  t.onChange(null);
  assert.equal(t.text("office", 0, "default"), "default");
});

test("the Sent line goes when the hold has passed", () => {
  const t = createShowNowText();
  t.sent("office", "Sent. hold it until 9:51", 1000);
  assert.equal(t.text("office", 999, "default"), "Sent. hold it until 9:51");
  assert.equal(t.text("office", 1000, "default"), "default");
});

test("text belongs to the frame it was sent to, and a new send starts clean", () => {
  const t = createShowNowText();
  t.sent("office", "Sent.", null);
  assert.equal(t.text("bedroom", 0, "default"), "default");
  t.onChange({ action: "show_board", phase: "timeout", text: "late" });
  t.onChange(null);
  t.sent("office", "Sent again.", null);
  assert.equal(t.text("office", 0, "default"), "Sent again.");
  t.onChange({ action: "next", phase: "timeout", text: "other" });
  assert.equal(t.text("office", 0, "default"), "Sent again.", "a picture change is not a board change");
});

test("the editor says it as the mockup does", () => {
  assert.equal(editorHoldLine(), "Holds for 10 minutes, then the schedule resumes.");
  assert.equal(editorSentLine(), "Sent. The frame shows it within about 25 seconds.");
});
