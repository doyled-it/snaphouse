// Board rules the page mirrors from the hub: layouts and which blocks fit which slot
// (pinned to the shared table), board bodies, schedule checks (the hub's overlap, wrap
// and alternation cases), the gap, and what deleting a board would break.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  BLOCKS,
  LAYOUT_NAMES,
  LIMITS,
  blankBoard,
  boardBody,
  changeLayout,
  checkBoard,
  checkEntry,
  checkGap,
  checkSchedule,
  daysLabel,
  deleteBody,
  deleteWarning,
  entryLine,
  fits,
  gapSteps,
  layoutSizes,
  parseBoards,
  parseFrameBoards,
  pinBoardBody,
  scheduleBody,
  showBoardBody,
  slotChoices,
  usageOf,
  windowLine,
} from "../../roles/room_picker/files/site/boards-model.js";

const TABLE = JSON.parse(readFileSync(new URL("../python/fixtures/boardspec-table.json", import.meta.url), "utf8"));

test("layouts, blocks and limits equal the spec table", () => {
  assert.deepEqual(Object.keys(LAYOUT_NAMES), Object.keys(TABLE.layouts));
  for (const name of Object.keys(TABLE.layouts)) assert.deepEqual(layoutSizes(name), TABLE.layouts[name]);
  assert.deepEqual([...BLOCKS], Object.keys(TABLE.blocks));
  for (const [block, sizes] of Object.entries(TABLE.blocks)) {
    for (const size of ["large", "wide", "small"]) assert.equal(fits(block, size), sizes.includes(size), `${block} ${size}`);
  }
  assert.equal(LIMITS.boardsMax, TABLE.limits.boards_max);
  assert.equal(LIMITS.nameMax, TABLE.limits.board_name_max);
  assert.equal(LIMITS.calendarsMax, TABLE.limits.calendars_max);
  assert.equal(LIMITS.scheduleMax, TABLE.limits.schedule_max);
  assert.equal(LIMITS.gapDefault, TABLE.limits.gap_default);
  assert.equal(LIMITS.gapMin, TABLE.limits.gap_min);
  assert.equal(LIMITS.gapMax, TABLE.limits.gap_max);
  assert.equal(LIMITS.gapStep, TABLE.limits.gap_step);
  assert.equal(LIMITS.alternateMin, TABLE.limits.alternate_min);
  assert.equal(LIMITS.alternateMax, TABLE.limits.alternate_max);
  assert.equal(LIMITS.alternateStep, TABLE.limits.alternate_step);
  assert.equal(LIMITS.holdMinutes, TABLE.limits.show_now_hold_minutes);
});

test("slot choices offer only blocks that fit, and say why calendar is missing from a small slot", () => {
  for (const [layout, sizes] of Object.entries(TABLE.layouts)) {
    sizes.forEach((size, i) => {
      const choice = slotChoices(layout, i);
      assert.equal(choice.size, size);
      assert.deepEqual(choice.blocks, Object.keys(TABLE.blocks).filter((b) => TABLE.blocks[b].includes(size)));
      if (size === "small") {
        assert.equal(choice.note, "Calendar is not offered here because it needs a large or wide slot.");
      } else {
        assert.equal(choice.note, null);
      }
    });
  }
  assert.equal(slotChoices("six", 99), null);
  assert.equal(slotChoices("nope", 0), null);
});

test("changing layout keeps the blocks that still fit their slot and drops the rest", () => {
  const board = {
    id: "desk",
    name: "Desk",
    layout: "dense",
    slots: [{ block: "calendar", options: { calendars: ["cal-1"] } }, { block: "time", options: {} }, null, null, null, null, { block: "claude", options: {} }],
  };
  const six = changeLayout(board, "six");
  assert.equal(six.layout, "six");
  assert.equal(six.slots.length, 6);
  assert.equal(six.slots[0], null, "calendar does not fit a small slot");
  assert.deepEqual(six.slots[1], { block: "time", options: {} });
  const back = changeLayout(board, "focus");
  assert.deepEqual(back.slots[0], { block: "calendar", options: { calendars: ["cal-1"] } });
  assert.equal(back.slots.length, 5);
  assert.equal(board.layout, "dense", "never mutates");
  assert.equal(changeLayout(board, "nope"), board);
});

test("a new board starts on Focus with every slot empty", () => {
  const b = blankBoard();
  assert.equal(b.id, null);
  assert.equal(b.layout, "focus");
  assert.deepEqual(b.slots, [null, null, null, null, null]);
});

test("parseBoards keeps well formed boards and fills option defaults", () => {
  const raw = [
    { id: "desk", name: "Desk day", layout: "six", slots: [{ block: "time", options: {} }, { block: "printer", options: { printer: null } }, null, null, null, null] },
    { id: "bad", name: "", layout: "six", slots: [] },
    "nope",
    { id: "cal", name: "Cal", layout: "focus", slots: [{ block: "calendar" }, null, null, null, null] },
  ];
  const boards = parseBoards(raw);
  assert.deepEqual(boards.map((b) => b.id), ["desk", "cal"]);
  assert.deepEqual(boards[1].slots[0], { block: "calendar", options: { calendars: null } });
  assert.deepEqual(parseBoards(null), []);
  assert.deepEqual(parseBoards({}), []);
});

test("parseFrameBoards reads a frame's schedule and gap, with the hub's defaults", () => {
  const frame = parseFrameBoards({
    schedule: [
      { id: "s1", board: "desk", days: ["mon", "tue"], start: "09:00", end: "17:00", alternate_art_minutes: 20 },
      { id: "s2", board: "x", days: [], start: "09:00", end: "10:00", alternate_art_minutes: null },
    ],
    gap_minutes: 10,
  });
  assert.equal(frame.gap, 10);
  assert.equal(frame.schedule.length, 1);
  assert.equal(frame.schedule[0].alternate, 20);
  assert.deepEqual(parseFrameBoards({}), { schedule: [], gap: 5 });
  assert.equal(parseFrameBoards({ gap_minutes: 7 }).gap, 5);
  assert.deepEqual(parseFrameBoards(null), { schedule: [], gap: 5 });
});

test("a board body names empty slots as null, trims the name and gives blocks their default options", () => {
  const draft = {
    id: null,
    name: "  Desk day ",
    layout: "focus",
    slots: [{ block: "calendar", options: { calendars: null } }, { block: "time" }, null, null, { block: "printer", options: { printer: null } }],
  };
  assert.deepEqual(boardBody(draft), {
    board: {
      name: "Desk day",
      layout: "focus",
      slots: [
        { block: "calendar", options: { calendars: null } },
        { block: "time", options: {} },
        null,
        null,
        { block: "printer", options: { printer: null } },
      ],
    },
  });
  assert.deepEqual(boardBody({ ...draft, id: "desk" }).board.id, "desk");
});

test("checkBoard refuses what the hub refuses, in the hub's words where it has them", () => {
  const ok = { id: null, name: "A", layout: "six", slots: Array(6).fill(null) };
  assert.deepEqual(checkBoard(ok), { ok: true });
  assert.equal(checkBoard({ ...ok, name: "   " }).error, "A board name is 1 to 40 characters.");
  assert.equal(checkBoard({ ...ok, name: "x".repeat(41) }).error, "A board name is 1 to 40 characters.");
  assert.equal(checkBoard({ ...ok, layout: "nope" }).error, "That is not one of the board layouts.");
  assert.equal(
    checkBoard({ ...ok, slots: [{ block: "calendar", options: {} }, null, null, null, null, null] }).error,
    "The calendar block does not fit a small slot.",
  );
  assert.equal(
    checkBoard({ ...ok, layout: "focus", slots: [{ block: "calendar", options: { calendars: [] } }, null, null, null, null] }).error,
    "Pick at least one calendar, or show them all.",
  );
});

test("save, delete, show and pin bodies", () => {
  assert.deepEqual(deleteBody("desk"), { id: "desk" });
  assert.equal(deleteBody("Bad Id"), null);
  assert.deepEqual(showBoardBody("office", "desk"), { action: "show_board", board: "desk", frame: "office" });
  assert.equal(showBoardBody("Office!", "desk"), null);
  assert.equal(showBoardBody("office", ""), null);
  assert.deepEqual(pinBoardBody("office", "desk", "forever"), { frame: "office", what: "board", board: "desk", duration: "forever" });
  assert.equal(pinBoardBody("office", "desk", "nope"), null);
  assert.equal(pinBoardBody("office", null, "forever"), null);
});

// ---- schedule: the hub's examples (tests/python/test_framecontrol.py, overlap section) ----

const BOARDS = [
  { id: "desk-day", name: "Desk day" },
  { id: "evening", name: "Evening" },
];

function entry(over = {}) {
  return { id: null, board: "desk-day", days: ["mon", "tue", "wed", "thu", "fri"], start: "09:00", end: "17:00", alternate: null, ...over };
}

const OVERLAP_CASES = [
  ["same day overlap", entry(), entry({ board: "evening", start: "16:00", end: "18:00" }), true],
  ["touching windows are fine", entry({ start: "09:00", end: "12:00" }), entry({ board: "evening", start: "12:00", end: "15:00" }), false],
  ["different days are fine", entry({ days: ["mon"] }), entry({ board: "evening", days: ["tue"] }), false],
  ["a shared day is enough", entry({ days: ["mon", "tue"] }), entry({ board: "evening", days: ["tue", "wed"], start: "10:00", end: "11:00" }), true],
  ["midnight spills into tuesday", entry({ days: ["mon"], start: "22:00", end: "02:00" }), entry({ board: "evening", days: ["tue"], start: "01:00", end: "03:00" }), true],
  ["midnight does not spill backwards", entry({ days: ["mon"], start: "22:00", end: "02:00" }), entry({ board: "evening", days: ["mon"], start: "01:00", end: "03:00" }), false],
  ["clear after the spill ends", entry({ days: ["mon"], start: "22:00", end: "02:00" }), entry({ board: "evening", days: ["tue"], start: "02:00", end: "03:00" }), false],
  ["same-day collision with a wrap", entry({ days: ["mon"], start: "22:00", end: "02:00" }), entry({ board: "evening", days: ["mon"], start: "21:00", end: "23:00" }), true],
  ["two wraps on one day", entry({ days: ["mon"], start: "22:00", end: "02:00" }), entry({ board: "evening", days: ["mon"], start: "23:00", end: "01:00" }), true],
  ["sunday night wraps into monday", entry({ days: ["sun"], start: "23:00", end: "01:00" }), entry({ board: "evening", days: ["mon"], start: "00:30", end: "02:00" }), true],
  ["a window ending at midnight does not spill", entry({ days: ["mon"], start: "20:00", end: "00:00" }), entry({ board: "evening", days: ["tue"], start: "00:00", end: "01:00" }), false],
];

for (const [name, a, b, clash] of OVERLAP_CASES) {
  test(`overlap: ${name}`, () => {
    const result = checkSchedule([a, b], BOARDS, 5);
    assert.equal(result.ok, !clash);
    if (clash) {
      assert.match(result.error, /overlaps/);
    }
  });
}

test("an overlap names both entries by board name and time, as the hub does", () => {
  const result = checkSchedule([entry(), entry({ board: "evening", start: "16:00", end: "18:00" })], BOARDS, 5);
  assert.equal(result.error, '"Desk day" 09:00 to 17:00 overlaps "Evening" 16:00 to 18:00.');
});

test("checkEntry checks one new entry against the others on the frame", () => {
  const others = [entry()];
  const clash = checkEntry(entry({ board: "evening", start: "16:00", end: "18:00" }), { boards: BOARDS, schedule: others, gap: 5 });
  assert.equal(clash.ok, false);
  assert.equal(clash.error, '"Desk day" 09:00 to 17:00 overlaps "Evening" 16:00 to 18:00.');
  assert.equal(checkEntry(entry({ board: "evening", start: "17:00", end: "18:00" }), { boards: BOARDS, schedule: others, gap: 5 }).ok, true);
});

test("an entry needs a board, days, two different times and valid times", () => {
  const ctx = { boards: BOARDS, schedule: [], gap: 5 };
  assert.equal(checkEntry(entry({ board: "gone" }), ctx).error, "That schedule entry names a board that does not exist.");
  assert.equal(checkEntry(entry({ days: [] }), ctx).error, "Pick one or more days, each only once.");
  assert.equal(checkEntry(entry({ start: "9:00" }), ctx).error, "That is not a valid time (use HH:MM).");
  assert.equal(checkEntry(entry({ end: "24:00" }), ctx).error, "That is not a valid time (use HH:MM).");
  assert.equal(checkEntry(entry({ start: "09:00", end: "09:00" }), ctx).error, "A schedule window needs a start and an end that differ.");
});

test("alternation is 5 to 240 in steps of 5 and not shorter than the gap", () => {
  const ctx = (gap) => ({ boards: BOARDS, schedule: [], gap });
  assert.equal(checkEntry(entry({ alternate: 20 }), ctx(5)).ok, true);
  assert.equal(checkEntry(entry({ alternate: 240 }), ctx(5)).ok, true);
  const bad = "Alternating with art is 5 to 240 minutes, in steps of 5.";
  assert.equal(checkEntry(entry({ alternate: 3 }), ctx(5)).error, bad);
  assert.equal(checkEntry(entry({ alternate: 245 }), ctx(5)).error, bad);
  assert.equal(checkEntry(entry({ alternate: 22 }), ctx(5)).error, bad);
  assert.equal(
    checkEntry(entry({ alternate: 5 }), ctx(10)).error,
    "Alternating with art every 5 minutes is shorter than the 10 minute gap. Use 10 or more, or shorten the gap.",
  );
  assert.equal(checkEntry(entry({ alternate: 10 }), ctx(10)).ok, true);
});

test("the schedule holds at most 14 entries", () => {
  const entries = [];
  for (const d of ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]) {
    entries.push(entry({ days: [d], start: "08:00", end: "09:00" }), entry({ days: [d], start: "10:00", end: "11:00" }));
  }
  assert.equal(checkSchedule(entries, BOARDS, 5).ok, true);
  const more = checkSchedule([...entries, entry({ days: ["mon"], start: "12:00", end: "13:00" })], BOARDS, 5);
  assert.equal(more.error, "A frame can have at most 14 schedule entries.");
  assert.equal(checkEntry(entry({ days: ["mon"], start: "12:00", end: "13:00" }), { boards: BOARDS, schedule: entries, gap: 5 }).error, "A frame can have at most 14 schedule entries.");
});

test("the gap is 5 to 60 in steps of 5 and cannot rise above an alternation", () => {
  assert.deepEqual(gapSteps(5, 1), 10);
  assert.equal(gapSteps(60, 1), 60);
  assert.equal(gapSteps(5, -1), 5);
  assert.equal(gapSteps(10, -1), 5);
  assert.equal(checkGap([], 10).ok, true);
  assert.equal(checkGap([], 4).error, "The gap is 5 to 60 minutes, in steps of 5.");
  assert.equal(checkGap([], 65).error, "The gap is 5 to 60 minutes, in steps of 5.");
  assert.equal(checkGap([], 12).error, "The gap is 5 to 60 minutes, in steps of 5.");
  assert.equal(
    checkGap([entry({ alternate: 10 })], 15).error,
    "Alternating with art every 10 minutes is shorter than the 15 minute gap. Use 15 or more, or shorten the gap.",
  );
  assert.equal(checkGap([entry({ alternate: 10 })], 10).ok, true);
});

test("the schedule body carries the entries in the hub's shape, with the gap only when given", () => {
  const e = entry({ id: "s1", alternate: 20 });
  assert.deepEqual(scheduleBody("office", [e], 10), {
    frame: "office",
    schedule: [{ id: "s1", board: "desk-day", days: ["mon", "tue", "wed", "thu", "fri"], start: "09:00", end: "17:00", alternate_art_minutes: 20 }],
    gap_minutes: 10,
  });
  const noGap = scheduleBody("office", [entry()], undefined);
  assert.equal("gap_minutes" in noGap, false);
  assert.equal("id" in noGap.schedule[0], false);
  assert.equal(scheduleBody("Bad Frame", [], 5), null);
});

test("entry text: days, window and alternation read in plain words", () => {
  assert.equal(daysLabel(["mon", "tue", "wed", "thu", "fri"]), "Weekdays");
  assert.equal(daysLabel(["sat", "sun"]), "Weekends");
  assert.equal(daysLabel(["mon", "tue", "wed", "thu", "fri", "sat", "sun"]), "Every day");
  assert.equal(daysLabel(["mon", "wed"]), "Mon, Wed");
  assert.equal(windowLine(entry()), "09:00 to 17:00");
  assert.equal(windowLine(entry({ start: "22:00", end: "02:00" })), "22:00 to 02:00 (ends the next day)");
  assert.equal(entryLine(entry({ alternate: 20 })), "Alternates with art every 20 min");
  assert.equal(entryLine(entry()), "Board all window");
});

test("usageOf finds every schedule entry and pin that uses a board, by frame label", () => {
  const frames = {
    office: { schedule: [{ board: "desk" }, { board: "desk" }, { board: "glance" }], pin: { what: "board", board: "desk" } },
    bedroom: { schedule: [{ board: "glance" }], pin: null },
  };
  const labels = { office: "Office", bedroom: "Bedroom" };
  assert.deepEqual(usageOf("desk", frames, labels), { scheduled: [{ frame: "Office", count: 2 }], pinned: ["Office"], total: 3 });
  assert.deepEqual(usageOf("glance", frames, labels), { scheduled: [{ frame: "Office", count: 1 }, { frame: "Bedroom", count: 1 }], pinned: [], total: 2 });
  assert.deepEqual(usageOf("none", frames, labels), { scheduled: [], pinned: [], total: 0 });
});

test("delete warnings say where the board is used and offer no cascade", () => {
  assert.equal(deleteWarning("Desk day", { scheduled: [], pinned: [], total: 0 }), null);
  assert.equal(
    deleteWarning("Desk day", { scheduled: [{ frame: "Office", count: 2 }], pinned: [], total: 2 }),
    "Desk day is in the Office schedule (2 entries). Remove it from the schedule first.",
  );
  assert.equal(
    deleteWarning("Desk day", { scheduled: [{ frame: "Office", count: 1 }, { frame: "Bedroom", count: 1 }], pinned: [], total: 2 }),
    "Desk day is in the Office and Bedroom schedules. Remove it from them first.",
  );
  assert.equal(
    deleteWarning("Desk day", { scheduled: [], pinned: ["Office"], total: 1 }),
    "Desk day is pinned on Office. Unpin it first.",
  );
  assert.equal(
    deleteWarning("Desk day", { scheduled: [{ frame: "Office", count: 1 }], pinned: ["Bedroom"], total: 2 }),
    "Desk day is in the Office schedule (1 entry) and pinned on Bedroom. Remove it first.",
  );
});
