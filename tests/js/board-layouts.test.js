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
