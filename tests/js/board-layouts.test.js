// The slot rectangles the page draws previews from, pinned to the layout table the
// hub and the frames share (tests/python/fixtures/boardspec-table.json).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { LAYOUT_RECTS, STAGE } from "../../roles/room_picker/files/site/board-layouts.js";

const TABLE = JSON.parse(readFileSync(new URL("../python/fixtures/boardspec-table.json", import.meta.url), "utf8"));

test("the page knows exactly the layouts in the spec table, with the same slot sizes in order", () => {
  assert.deepEqual(Object.keys(LAYOUT_RECTS), Object.keys(TABLE.layouts));
  for (const [name, sizes] of Object.entries(TABLE.layouts)) {
    assert.deepEqual(LAYOUT_RECTS[name].map((r) => r.size), sizes, name);
  }
});

test("every slot sits inside the 800 by 480 stage and no two slots overlap", () => {
  assert.deepEqual(STAGE, { w: 800, h: 480 });
  for (const [name, rects] of Object.entries(LAYOUT_RECTS)) {
    for (const r of rects) {
      assert.ok(r.x >= 0 && r.y >= 0 && r.x + r.w <= STAGE.w && r.y + r.h <= STAGE.h, `${name} slot is off the stage`);
    }
    rects.forEach((a, i) => {
      rects.slice(i + 1).forEach((b) => {
        const apart = a.x + a.w <= b.x || b.x + b.w <= a.x || a.y + a.h <= b.y || b.y + b.h <= a.y;
        assert.ok(apart, `${name} has overlapping slots`);
      });
    });
  }
});

import { slotAt, slotOutline } from "../../roles/room_picker/files/site/board-layouts.js";

test("slotOutline gives every slot's rectangle in percent of the 800 by 480 stage", () => {
  for (const [layout, rects] of Object.entries(LAYOUT_RECTS)) {
    rects.forEach((r, i) => {
      const o = slotOutline(layout, i);
      assert.equal(o.left, (r.x / 800) * 100);
      assert.equal(o.top, (r.y / 480) * 100);
      assert.equal(o.width, (r.w / 800) * 100);
      assert.equal(o.height, (r.h / 480) * 100);
    });
  }
  assert.equal(slotOutline("focus", 99), null);
  assert.equal(slotOutline("nope", 0), null);
});

test("slotAt hits the slot under a point (fractions of the picture), edges included, and nothing in a gap", () => {
  // focus: large slot 0 is x 12..788, y 12..312; small slot 1 starts at x 12, y 324.
  assert.equal(slotAt("focus", 12 / 800, 12 / 480), 0);
  assert.equal(slotAt("focus", 788 / 800, 312 / 480), 0);
  assert.equal(slotAt("focus", 100 / 800, 400 / 480), 1);
  assert.equal(slotAt("focus", 700 / 800, 400 / 480), 4);
  assert.equal(slotAt("focus", 100 / 800, 318 / 480), null); // the gap between rows
  assert.equal(slotAt("focus", 203 / 800, 400 / 480), null); // the gap between columns
  assert.equal(slotAt("focus", 2 / 800, 2 / 480), null); // the margin
  assert.equal(slotAt("focus", -0.1, 0.5), null);
  assert.equal(slotAt("focus", 1.2, 0.5), null);
});
