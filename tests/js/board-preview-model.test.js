// What the page draws for a board preview: tile rectangles from the layout geometry and
// simple invented content for each block. Never real data.
import { test } from "node:test";
import assert from "node:assert/strict";
import { LAYOUT_RECTS } from "../../roles/room_picker/files/site/board-layouts.js";
import { BLOCKS, fits } from "../../roles/room_picker/files/site/boards-model.js";
import {
  PRINTER_STATES,
  previewNote,
  boardTiles,
  tileView,
} from "../../roles/room_picker/files/site/board-preview-model.js";

const rect = (size) => ({ small: { size, w: 250, h: 222 }, wide: { size, w: 776, h: 150 }, large: { size, w: 456, h: 456 } })[size];

test("every layout becomes one tile per slot, in order, at the layout's rectangle in percent of the stage", () => {
  for (const [layout, rects] of Object.entries(LAYOUT_RECTS)) {
    const tiles = boardTiles({ layout, slots: Array(rects.length).fill(null) });
    assert.equal(tiles.length, rects.length, layout);
    tiles.forEach((t, i) => {
      assert.equal(t.index, i);
      assert.equal(t.size, rects[i].size);
      assert.ok(Math.abs(t.left - (rects[i].x / 800) * 100) < 1e-9);
      assert.ok(Math.abs(t.top - (rects[i].y / 480) * 100) < 1e-9);
      assert.ok(Math.abs(t.width - (rects[i].w / 800) * 100) < 1e-9);
      assert.ok(Math.abs(t.height - (rects[i].h / 480) * 100) < 1e-9);
      assert.equal(t.empty, true);
      assert.equal(t.view, null);
    });
  }
});

test("a slot holding a block gets a view, an empty slot reads Empty", () => {
  const tiles = boardTiles({ layout: "focus", slots: [{ block: "calendar", options: { calendars: null } }, { block: "time", options: {} }, null, null, null] });
  assert.equal(tiles[0].view.block, "calendar");
  assert.equal(tiles[1].view.block, "time");
  assert.equal(tiles[2].empty, true);
  assert.equal(tiles[2].label, "Empty");
});

test("every block that fits a size has a view with a title and something to show", () => {
  for (const block of BLOCKS) {
    for (const size of ["small", "wide", "large"]) {
      if (!fits(block, size)) continue;
      const v = tileView(block, rect(size), {});
      assert.equal(v.block, block);
      assert.ok(v.title, `${block} ${size} has a title`);
      assert.ok(v.lines.length > 0 || v.events.length > 0 || v.rows.length > 0, `${block} ${size} shows something`);
      for (const line of v.lines) assert.ok(line.size > 0 && line.text);
    }
  }
});

test("the time block says it is as of the last redraw, never a clock face", () => {
  const v = tileView("time", rect("small"), {});
  assert.equal(v.title, "as of");
  assert.equal(v.lines[0].text, "9:40");
});

test("a calendar lists events: three across in a wide slot, a column in a large one", () => {
  const wide = tileView("calendar", rect("wide"), {});
  assert.equal(wide.layout, "across");
  assert.equal(wide.events.length, 3);
  assert.equal(wide.events[0].next, true);
  const large = tileView("calendar", rect("large"), {});
  assert.equal(large.layout, "column");
  assert.ok(large.events.length >= 3 && large.events.length <= 5);
});

test("the printer shows its state: idle is Ready, printing has percent and time left, failed turns the tile red", () => {
  assert.deepEqual(PRINTER_STATES, ["idle", "printing", "paused", "finished", "failed"]);
  const text = (state, size = "small") => tileView("printer", rect(size), { printerState: state }).lines.map((l) => l.text).join(" | ");
  assert.match(text("idle"), /Idle/);
  assert.match(text("idle"), /Ready/);
  assert.match(text("printing"), /Printing/);
  assert.match(text("printing"), /30%/);
  assert.match(text("printing"), /2 h 45 min left/);
  assert.match(text("paused"), /Paused/);
  assert.match(text("finished"), /Finished/);
  assert.match(text("finished"), /20 min ago/);
  assert.match(text("failed"), /Failed/);
  assert.equal(tileView("printer", rect("small"), { printerState: "failed" }).tone, "fail");
  assert.equal(tileView("printer", rect("small"), { printerState: "printing" }).tone, null);
  assert.equal(tileView("printer", rect("small"), { printerState: "printing" }).bar.color, "blue");
  assert.equal(tileView("printer", rect("small"), { printerState: "paused" }).bar.color, "yellow");
  assert.equal(tileView("printer", rect("small"), { printerState: "finished" }).bar.pct, 100);
});

test("the print name appears only in wide and large slots, never in a small one", () => {
  const small = tileView("printer", rect("small"), { printerState: "printing" }).lines.map((l) => l.text).join(" ");
  const wide = tileView("printer", rect("wide"), { printerState: "printing" }).lines.map((l) => l.text).join(" ");
  const large = tileView("printer", rect("large"), { printerState: "printing" }).lines.map((l) => l.text).join(" ");
  assert.doesNotMatch(small, /Phone stand/);
  assert.match(wide, /Phone stand/);
  assert.match(large, /Phone stand/);
});

test("a stale block keeps its text under a yellow strip", () => {
  const v = tileView("claude", rect("small"), { stale: "no data since 9:12" });
  assert.equal(v.strip, "Claude Code: no data since 9:12");
  assert.ok(v.rows.length > 0 || v.lines.length > 0);
  assert.equal(tileView("claude", rect("small"), {}).strip, null);
});

test("sample values are invented and the note says it is a close copy", () => {
  assert.match(previewNote("Office"), /close copy/);
  assert.match(previewNote("Office"), /Show on Office now pushes the real thing\./);
  const all = BLOCKS.flatMap((b) => tileView(b, rect(fits(b, "small") ? "small" : "wide"), {}).lines.map((l) => l.text)).join(" ");
  assert.doesNotMatch(all, /@|https?:/);
});

test("a selected slot is marked", () => {
  const tiles = boardTiles({ layout: "six", slots: Array(6).fill(null) }, { selected: 3 });
  assert.deepEqual(tiles.map((t) => t.selected), [false, false, false, true, false, false]);
});
