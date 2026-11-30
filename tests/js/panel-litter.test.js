import { test } from "node:test";
import assert from "node:assert/strict";
import { fakeDocument } from "./fake-dom.js";

globalThis.document = fakeDocument();
const { chipRow } = await import("../../roles/room_picker/files/site/panel-litter.js");

const chips = (on) => [3, 7, 15].map((v) => ({ value: v, label: String(v), on: v === on }));

test("the settings chips are built once and updated in place, so a tick never replaces a button under a finger", () => {
  const picked = [];
  const row = chipRow((v) => picked.push(v));
  row.set(chips(7), false);
  const first = [...row.row.children];
  assert.equal(first.length, 3);
  row.set(chips(15), false);
  const second = [...row.row.children];
  assert.deepEqual(second, first, "same nodes");
  assert.deepEqual(second.map((b) => b.dataset.on), ["false", "false", "true"]);
  row.set(chips(15), true);
  assert.ok(row.row.children.every((b) => b.disabled));
});

test("a chip tap picks its value even after an update", async () => {
  const picked = [];
  const row = chipRow((v) => picked.push(v));
  row.set(chips(7), false);
  row.set(chips(3), false);
  await row.row.children[2].click();
  assert.deepEqual(picked, [15]);
});

test("a non-ready box clears the chips only when there were some", () => {
  const row = chipRow(() => {});
  row.set(chips(7), false);
  row.set([], true);
  assert.equal(row.row.children.length, 0);
});
