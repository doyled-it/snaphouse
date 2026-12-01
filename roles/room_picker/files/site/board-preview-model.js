// What a board preview shows, as plain data. Pure: no DOM. The renderer (board-preview.js)
// draws it on an 800 by 480 stage scaled to fit. Every value is invented; the preview never
// reads the house. It is a close copy of the frame, not pixel identical to it.
import { LAYOUT_RECTS, STAGE } from "./board-layouts.js";

export function previewNote(frameLabel) {
  return `A close copy of the frame at 5:3. The real frame is six colors on paper, and it shows time as of the last redraw. Show on ${frameLabel} now pushes the real thing.`;
}

export const PRINTER_STATES = ["idle", "printing", "paused", "finished", "failed"];

const SAMPLE = {
  time: { asof: "9:40", date: "Mon 30 Nov" },
  weather: { now: "41°", cond: "Light rain", hl: "High 46  Low 38" },
  temp: { now: "68°", sub: "Inside, to 74°" },
  calendar: [
    ["9:30", "Planning sync"],
    ["11:00", "Dental cleaning"],
    ["13:30", "Design review"],
    ["15:00", "Parcel pickup"],
    ["17:30", "Dinner at home"],
  ],
  garage: { word: "Closed", sub: "for 3 h" },
  litter: { word: "Ready", pct: 42 },
  printer: { pct: 30, left: "2 h 45 min", name: "Phone stand v2", ago: "20 min ago" },
  claude: [
    ["5 h", 62, "12:10"],
    ["Week", 35, "Thu 08:00"],
  ],
};

const TITLES = {
  time: "as of",
  weather: "Weather",
  temp: "Temperature",
  calendar: "Today",
  garage: "Garage",
  litter: "Litter box",
  printer: "3D printer",
  claude: "Claude Code",
};

const STATE_WORD = { idle: "Idle", printing: "Printing", paused: "Paused", finished: "Finished", failed: "Failed" };

function line(text, size, weight = "big") {
  return { text, size: Math.max(10, Math.round(size)), weight };
}

function viewBase(block, title) {
  return { block, title, lines: [], events: [], rows: [], bar: null, tone: null, strip: null, layout: "stack" };
}

function calendarView(rect) {
  const v = viewBase("calendar", TITLES.calendar);
  if (rect.w > 500 && rect.size === "wide") {
    v.layout = "across";
    v.events = SAMPLE.calendar.slice(0, 3).map(([time, title], i) => ({ time, title, next: i === 0 }));
    return v;
  }
  v.layout = "column";
  const n = Math.max(3, Math.min(5, Math.floor((rect.h - 60) / 62)));
  v.events = SAMPLE.calendar.slice(0, n).map(([time, title], i) => ({ time, title, next: i === 0 }));
  return v;
}

function claudeView(rect) {
  const v = viewBase("claude", TITLES.claude);
  v.rows = SAMPLE.claude.map(([label, pct, resets]) => ({ label, pct, resets }));
  v.layout = rect.h < 125 ? "across" : "column";
  return v;
}

function printerView(rect, state) {
  const P = SAMPLE.printer;
  const v = viewBase("printer", TITLES.printer);
  const word = STATE_WORD[state] || STATE_WORD.printing;
  const live = state === "printing" || state === "paused";
  const pct = state === "finished" ? 100 : state === "idle" ? 0 : state === "failed" ? 60 : P.pct;
  const extra = { idle: "Ready", printing: `${P.left} left`, paused: `${P.left} left`, finished: P.ago, failed: `at ${pct}%, 4 min ago` }[state] || "Ready";
  const color = { printing: "blue", paused: "yellow", finished: "green" }[state] || null;
  if (color) v.bar = { pct, color };
  if (state === "failed") v.tone = "fail";
  if (state === "finished") v.edge = "green";
  const showName = state !== "idle" && (rect.size === "wide" || rect.size === "large");
  const pctText = color ? `${pct}%` : "";
  const big = rect.size === "large" ? 56 : rect.size === "wide" ? 48 : 22;
  v.lines.push(line(word, big));
  if (pctText) v.lines.push(line(pctText, big * (rect.size === "small" ? 1 : 0.8)));
  if (showName) v.lines.push(line(P.name, rect.size === "large" ? 26 : 22, "bold"));
  v.lines.push(line(extra, rect.size === "small" ? 17 : 22, "bold"));
  v.live = live;
  return v;
}

function plainView(block, rect) {
  const v = viewBase(block, TITLES[block]);
  let main;
  let sub;
  let sub2 = null;
  if (block === "time") {
    main = SAMPLE.time.asof;
    sub = SAMPLE.time.date;
  } else if (block === "weather") {
    main = SAMPLE.weather.now;
    sub = SAMPLE.weather.cond;
    sub2 = rect.h >= 200 ? SAMPLE.weather.hl : null;
  } else if (block === "temp") {
    main = SAMPLE.temp.now;
    sub = SAMPLE.temp.sub;
  } else if (block === "garage") {
    main = SAMPLE.garage.word;
    sub = SAMPLE.garage.sub;
  } else {
    main = SAMPLE.litter.word;
    sub = `Drawer ${SAMPLE.litter.pct}%`;
    v.bar = { pct: SAMPLE.litter.pct, color: "green" };
  }
  const row = rect.w > 2.2 * rect.h;
  v.layout = row ? "row" : "stack";
  const fit = (cap) => Math.min(cap, (rect.w - 30) / (main.length * 0.62));
  v.lines.push(line(main, row ? 78 : Math.min(rect.h < 170 ? 54 : 150, fit(150))));
  v.lines.push(line(sub, rect.w < 250 ? 22 : 30, "bold"));
  if (sub2) v.lines.push(line(sub2, 22, "bold"));
  return v;
}

// One block in a slot of this size and shape. `opts.printerState` picks the printer's state
// (default printing); `opts.stale` is a short phrase that puts the yellow strip on the tile
// while it keeps its old values.
export function tileView(block, rect, opts = {}) {
  let v;
  if (block === "calendar") v = calendarView(rect);
  else if (block === "claude") v = claudeView(rect);
  else if (block === "printer") v = printerView(rect, opts.printerState || "printing");
  else v = plainView(block, rect);
  if (opts.stale) v.strip = `${TITLES[block] === "as of" ? "Time" : block === "calendar" ? "Calendar" : TITLES[block]}: ${opts.stale}`;
  return v;
}

// The tiles of a board, at the layout's rectangles in percent of the stage.
export function boardTiles(board, opts = {}) {
  const rects = LAYOUT_RECTS[board.layout] || [];
  return rects.map((r, index) => {
    const slot = board.slots ? board.slots[index] : null;
    const tile = {
      index,
      size: r.size,
      left: (r.x / STAGE.w) * 100,
      top: (r.y / STAGE.h) * 100,
      width: (r.w / STAGE.w) * 100,
      height: (r.h / STAGE.h) * 100,
      x: r.x,
      y: r.y,
      w: r.w,
      h: r.h,
      selected: opts.selected === index,
      empty: !slot || !slot.block,
      label: slot && slot.block ? null : "Empty",
      view: null,
    };
    if (!tile.empty) {
      tile.view = tileView(slot.block, { size: r.size, w: r.w, h: r.h }, { printerState: opts.printerState, stale: opts.stale && opts.stale[slot.block] });
    }
    return tile;
  });
}
