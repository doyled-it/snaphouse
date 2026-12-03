// Frame boards, the page's rules. Pure: no DOM, no clock, no network.
//
// The hub validates every board and schedule write (`boardspec.py`, `framecontrol.py`);
// this module mirrors the same rules so the editor can explain a problem in place
// before anything is sent, and so the page can build the request bodies. The layout
// and fit tables, the limits and the schedule cases are pinned to the hub's by
// `tests/js/boards-model.test.js` (against `tests/python/fixtures/boardspec-table.json`).
// A refusal from the hub is always shown as written.

export const LAYOUT_NAMES = {
  focus: "Focus",
  "one-big-four": "One big, four",
  six: "Six",
  "two-wide-four": "Two wide, four",
  dense: "Dense",
};

const LAYOUT_SIZES = {
  focus: ["large", "small", "small", "small", "small"],
  "one-big-four": ["large", "small", "small", "small", "small"],
  six: ["small", "small", "small", "small", "small", "small"],
  "two-wide-four": ["wide", "wide", "small", "small", "small", "small"],
  dense: ["large", "small", "small", "small", "small", "small", "small"],
};

export const BLOCKS = ["time", "weather", "temp", "calendar", "garage", "litter", "printer", "claude"];

// What the owner reads, never the block id.
export const BLOCK_NAMES = {
  time: "Time and date",
  weather: "Weather",
  temp: "Temperature",
  calendar: "Calendar",
  garage: "Garage",
  litter: "Litter box",
  printer: "3D printer",
  claude: "Claude Code",
};

const FITS = { calendar: ["large", "wide"] };

export const LIMITS = {
  boardsMax: 12,
  nameMax: 40,
  calendarsMax: 6,
  scheduleMax: 14,
  gapMin: 5,
  gapMax: 60,
  gapStep: 5,
  gapDefault: 5,
  alternateMin: 5,
  alternateMax: 240,
  alternateStep: 5,
  holdMinutes: 10,
};

export const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
export const DAY_LABELS = { mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat", sun: "Sun" };

const ID_RE = /^[a-z][a-z0-9-]{0,31}$/;
const SOURCE_ID_RE = /^[a-z0-9-]{1,32}$/;
const TIME_RE = /^([01]\d|2[0-3]):([0-5]\d)$/;
const DURATIONS = ["1h", "4h", "morning", "forever"];

export function layoutSizes(layout) {
  return Object.hasOwn(LAYOUT_SIZES, layout) ? LAYOUT_SIZES[layout].slice() : null;
}

export function fits(block, size) {
  if (!BLOCKS.includes(block)) return false;
  return !FITS[block] || FITS[block].includes(size);
}

// The blocks a slot offers, and why calendar is missing from a small one.
export function slotChoices(layout, index) {
  const sizes = layoutSizes(layout);
  if (!sizes || !Number.isInteger(index) || index < 0 || index >= sizes.length) return null;
  const size = sizes[index];
  return {
    size,
    blocks: BLOCKS.filter((b) => fits(b, size)),
    note: size === "small" ? "Calendar is not offered here because it needs a large or wide slot." : null,
  };
}

export function defaultOptions(block) {
  if (block === "calendar") return { calendars: null };
  if (block === "printer") return { printer: null };
  return {};
}

export function blankBoard() {
  return { id: null, name: "", layout: "focus", slots: Array(LAYOUT_SIZES.focus.length).fill(null) };
}

// Move a board to another layout, keeping each slot's block where it still fits.
// Never mutates; an unknown layout returns the board as it was.
export function changeLayout(board, layout) {
  const sizes = layoutSizes(layout);
  if (!sizes) return board;
  const slots = sizes.map((size, i) => {
    const slot = board.slots[i];
    return slot && fits(slot.block, size) ? { block: slot.block, options: { ...slot.options } } : null;
  });
  return { ...board, layout, slots };
}

function cleanOptions(block, options) {
  const base = defaultOptions(block);
  if (!options || typeof options !== "object" || Array.isArray(options)) return base;
  if (block === "calendar") {
    const c = options.calendars;
    if (Array.isArray(c)) return { calendars: c.filter((id) => typeof id === "string" && SOURCE_ID_RE.test(id)) };
    return base;
  }
  if (block === "printer") {
    return { printer: typeof options.printer === "string" && SOURCE_ID_RE.test(options.printer) ? options.printer : null };
  }
  return base;
}

// The boards of a frame-control document. A board that would not validate is left out.
export function parseBoards(raw) {
  if (!Array.isArray(raw)) return [];
  const out = [];
  for (const item of raw) {
    if (!item || typeof item !== "object" || Array.isArray(item)) continue;
    if (typeof item.id !== "string" || !ID_RE.test(item.id)) continue;
    if (typeof item.name !== "string" || !item.name.trim()) continue;
    const sizes = layoutSizes(item.layout);
    if (!sizes || !Array.isArray(item.slots) || item.slots.length !== sizes.length) continue;
    const slots = item.slots.map((slot, i) => {
      if (!slot || typeof slot !== "object" || typeof slot.block !== "string" || !fits(slot.block, sizes[i])) return null;
      return { block: slot.block, options: cleanOptions(slot.block, slot.options) };
    });
    out.push({ id: item.id, name: item.name.trim(), layout: item.layout, slots });
  }
  return out;
}

function gapValid(value) {
  return Number.isInteger(value) && value >= LIMITS.gapMin && value <= LIMITS.gapMax && value % LIMITS.gapStep === 0;
}

function alternateValid(value) {
  return (
    Number.isInteger(value) && value >= LIMITS.alternateMin && value <= LIMITS.alternateMax && value % LIMITS.alternateStep === 0
  );
}

// One frame's entry of the frame-control document: its schedule and gap, with the
// hub's defaults for a missing or unusable value (no schedule, 5 minutes).
export function parseFrameBoards(raw) {
  const src = raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};
  const schedule = [];
  if (Array.isArray(src.schedule)) {
    for (const e of src.schedule) {
      if (!e || typeof e !== "object") continue;
      if (typeof e.id !== "string" || !ID_RE.test(e.id) || typeof e.board !== "string") continue;
      if (!Array.isArray(e.days) || e.days.length === 0 || e.days.some((d) => !DAYS.includes(d))) continue;
      if (typeof e.start !== "string" || !TIME_RE.test(e.start) || typeof e.end !== "string" || !TIME_RE.test(e.end)) continue;
      const alternate = e.alternate_art_minutes;
      if (alternate !== null && !alternateValid(alternate)) continue;
      schedule.push({
        id: e.id,
        board: e.board,
        days: DAYS.filter((d) => e.days.includes(d)),
        start: e.start,
        end: e.end,
        alternate,
      });
    }
  }
  return { schedule, gap: gapValid(src.gap_minutes) ? src.gap_minutes : LIMITS.gapDefault };
}

// ---- boards ------------------------------------------------------------- //

const NAME_ERROR = `A board name is 1 to ${LIMITS.nameMax} characters.`;

export function checkBoard(draft) {
  const name = typeof draft.name === "string" ? draft.name.trim() : "";
  if (!name || name.length > LIMITS.nameMax) return { ok: false, error: NAME_ERROR };
  const sizes = layoutSizes(draft.layout);
  if (!sizes) return { ok: false, error: "That is not one of the board layouts." };
  if (!Array.isArray(draft.slots) || draft.slots.length !== sizes.length) {
    return { ok: false, error: `That layout has ${sizes.length} slots.` };
  }
  for (let i = 0; i < sizes.length; i += 1) {
    const slot = draft.slots[i];
    if (!slot) continue;
    if (!BLOCKS.includes(slot.block)) return { ok: false, error: "That is not a block a board can show." };
    if (!fits(slot.block, sizes[i])) return { ok: false, error: `The ${slot.block} block does not fit a ${sizes[i]} slot.` };
    if (slot.block === "calendar") {
      const list = slot.options && slot.options.calendars;
      if (Array.isArray(list)) {
        if (list.length === 0) return { ok: false, error: "Pick at least one calendar, or show them all." };
        if (list.length > LIMITS.calendarsMax) {
          return { ok: false, error: `A calendar block can show at most ${LIMITS.calendarsMax} calendars.` };
        }
      }
    }
  }
  return { ok: true };
}

// The save request body. A board without an id is new; the hub makes its id.
export function boardBody(draft) {
  const board = {
    name: draft.name.trim(),
    layout: draft.layout,
    slots: draft.slots.map((slot) => (slot ? { block: slot.block, options: cleanOptions(slot.block, slot.options) } : null)),
  };
  if (draft.id) board.id = draft.id;
  return { board };
}

export function deleteBody(id) {
  return typeof id === "string" && ID_RE.test(id) ? { id } : null;
}

export function showBoardBody(frame, board) {
  if (typeof frame !== "string" || !ID_RE.test(frame) || typeof board !== "string" || !ID_RE.test(board)) return null;
  return { action: "show_board", board, frame };
}

export function pinBoardBody(frame, board, duration) {
  if (typeof frame !== "string" || !ID_RE.test(frame) || typeof board !== "string" || !ID_RE.test(board)) return null;
  if (!DURATIONS.includes(duration)) return null;
  return { frame, what: "board", board, duration };
}

// ---- schedule ----------------------------------------------------------- //

function minutesOf(hhmm) {
  const [h, m] = hhmm.split(":");
  return Number(h) * 60 + Number(m);
}

const WEEK = 7 * 1440;

// The entry's windows as [start, end) minutes into the week. A window that wraps
// midnight belongs to its start day and spills into the next; Sunday's spills into
// Monday, so it is split where it crosses the end of the week.
function segments(entry) {
  const start = minutesOf(entry.start);
  const end = minutesOf(entry.end);
  const duration = (((end - start) % 1440) + 1440) % 1440;
  const out = [];
  for (const day of entry.days) {
    const begin = DAYS.indexOf(day) * 1440 + start;
    const stop = begin + duration;
    if (stop > WEEK) {
      out.push([begin, WEEK], [0, stop - WEEK]);
    } else {
      out.push([begin, stop]);
    }
  }
  return out;
}

function overlaps(a, b) {
  const sa = segments(a);
  return segments(b).some(([bs, be]) => sa.some(([as, ae]) => as < be && bs < ae));
}

function shapeError(entry, boards) {
  if (typeof entry.board !== "string" || !boards.some((b) => b.id === entry.board)) {
    return "That schedule entry names a board that does not exist.";
  }
  const days = entry.days;
  if (!Array.isArray(days) || days.length === 0 || days.some((d) => !DAYS.includes(d)) || new Set(days).size !== days.length) {
    return "Pick one or more days, each only once.";
  }
  for (const t of [entry.start, entry.end]) {
    if (typeof t !== "string" || !TIME_RE.test(t)) return "That is not a valid time (use HH:MM).";
  }
  if (entry.start === entry.end) return "A schedule window needs a start and an end that differ.";
  if (entry.alternate !== null && entry.alternate !== undefined && !alternateValid(entry.alternate)) {
    return `Alternating with art is ${LIMITS.alternateMin} to ${LIMITS.alternateMax} minutes, in steps of ${LIMITS.alternateStep}.`;
  }
  return null;
}

function gapError(gap) {
  return gapValid(gap) ? null : `The gap is ${LIMITS.gapMin} to ${LIMITS.gapMax} minutes, in steps of ${LIMITS.gapStep}.`;
}

function shorterThanGap(alternate, gap) {
  return `Alternating with art every ${alternate} minutes is shorter than the ${gap} minute gap. Use ${gap} or more, or shorten the gap.`;
}

// A whole schedule against the boards and the gap, as one unit (the hub does the same).
export function checkSchedule(entries, boards, gap) {
  if (entries.length > LIMITS.scheduleMax) {
    return { ok: false, error: `A frame can have at most ${LIMITS.scheduleMax} schedule entries.` };
  }
  for (const entry of entries) {
    const error = shapeError(entry, boards);
    if (error) return { ok: false, error };
  }
  const bad = gapError(gap);
  if (bad) return { ok: false, error: bad };
  for (const entry of entries) {
    if (entry.alternate !== null && entry.alternate !== undefined && entry.alternate < gap) {
      return { ok: false, error: shorterThanGap(entry.alternate, gap) };
    }
  }
  const name = (id) => (boards.find((b) => b.id === id) || { name: id }).name;
  for (let i = 0; i < entries.length; i += 1) {
    for (let j = i + 1; j < entries.length; j += 1) {
      if (overlaps(entries[i], entries[j])) {
        const a = entries[i];
        const b = entries[j];
        return { ok: false, error: `"${name(a.board)}" ${a.start} to ${a.end} overlaps "${name(b.board)}" ${b.start} to ${b.end}.` };
      }
    }
  }
  return { ok: true };
}

// One new entry against what the frame already has: {boards, schedule, gap}.
export function checkEntry(entry, { boards, schedule, gap }) {
  return checkSchedule([...schedule, entry], boards, gap);
}

// Move the gap one step, clamped.
export function gapSteps(gap, direction) {
  const next = gap + (direction < 0 ? -LIMITS.gapStep : LIMITS.gapStep);
  return Math.max(LIMITS.gapMin, Math.min(LIMITS.gapMax, next));
}

export function checkGap(schedule, gap) {
  const bad = gapError(gap);
  if (bad) return { ok: false, error: bad };
  for (const entry of schedule) {
    if (entry.alternate !== null && entry.alternate !== undefined && entry.alternate < gap) {
      return { ok: false, error: shorterThanGap(entry.alternate, gap) };
    }
  }
  return { ok: true };
}

// The POST body for /api/frame/schedule. `gap` is left out unless it is a number, so a
// write that is not about the gap keeps the stored one.
export function scheduleBody(frame, schedule, gap) {
  if (typeof frame !== "string" || !ID_RE.test(frame)) return null;
  const body = {
    frame,
    schedule: schedule.map((e) => {
      const out = {
        board: e.board,
        days: DAYS.filter((d) => e.days.includes(d)),
        start: e.start,
        end: e.end,
        alternate_art_minutes: e.alternate === undefined ? null : e.alternate,
      };
      return e.id ? { id: e.id, ...out } : out;
    }),
  };
  if (typeof gap === "number") body.gap_minutes = gap;
  return body;
}

// ---- words -------------------------------------------------------------- //

export function daysLabel(days) {
  const set = DAYS.filter((d) => days.includes(d));
  if (set.length === 7) return "Every day";
  if (set.join() === "mon,tue,wed,thu,fri") return "Weekdays";
  if (set.join() === "sat,sun") return "Weekends";
  return set.map((d) => DAY_LABELS[d]).join(", ");
}

export function windowLine(entry) {
  const wraps = minutesOf(entry.end) < minutesOf(entry.start);
  return `${entry.start} to ${entry.end}${wraps ? " (ends the next day)" : ""}`;
}

export function entryLine(entry) {
  return entry.alternate ? `Alternates with art every ${entry.alternate} min` : "Board all window";
}

// ---- deleting ----------------------------------------------------------- //

// Where a board is used. `frames` is { id: { schedule, pin } }, `labels` { id: name }.
export function usageOf(boardId, frames, labels) {
  const scheduled = [];
  const pinned = [];
  for (const [id, frame] of Object.entries(frames || {})) {
    const label = (labels && labels[id]) || id;
    const count = (frame.schedule || []).filter((e) => e.board === boardId).length;
    if (count > 0) scheduled.push({ frame: label, count });
    if (frame.pin && frame.pin.what === "board" && frame.pin.board === boardId) pinned.push(label);
  }
  return { scheduled, pinned, total: scheduled.reduce((n, s) => n + s.count, 0) + pinned.length };
}

function joinNames(names) {
  if (names.length <= 1) return names.join("");
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

// The hub refuses to delete a board a schedule or a pin uses, and nothing cascades, so
// the page says where it is used instead of offering a delete.
export function deleteWarning(name, usage) {
  if (usage.total === 0) return null;
  const sched = usage.scheduled;
  const pins = usage.pinned;
  if (sched.length > 0 && pins.length > 0) {
    const one = sched.length === 1 ? `the ${sched[0].frame} schedule (${sched[0].count} ${sched[0].count === 1 ? "entry" : "entries"})` : `the ${joinNames(sched.map((s) => s.frame))} schedules`;
    return `${name} is in ${one} and pinned on ${joinNames(pins)}. Remove it first.`;
  }
  if (pins.length > 0) return `${name} is pinned on ${joinNames(pins)}. Unpin it first.`;
  if (sched.length === 1) {
    const s = sched[0];
    return `${name} is in the ${s.frame} schedule${s.count > 1 ? ` (${s.count} entries)` : ""}. Remove it from the schedule first.`;
  }
  return `${name} is in the ${joinNames(sched.map((s) => s.frame))} schedules. Remove it from them first.`;
}
