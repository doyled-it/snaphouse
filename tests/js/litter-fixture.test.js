// tests/js/fixtures/homebody-litter.json is a byte copy of homebody's
// tests/fixtures/litter_status_sample.json. This test pins its shape so a drifting
// copy fails loudly. Change the two files together (docs/cross-repo-features.md).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const sample = JSON.parse(readFileSync(new URL("./fixtures/homebody-litter.json", import.meta.url), "utf8"));
const keys = (o) => Object.keys(o).sort();

test("litter sample has the contract's top-level keys", () => {
  assert.deepEqual(keys(sample), ["cats", "link", "recent", "robot", "signed_in"]);
});

test("litter sample link and robot key sets", () => {
  assert.deepEqual(keys(sample.link), ["error", "last_seen", "ok"]);
  assert.deepEqual(keys(sample.robot), [
    "cat_detected", "cycles_today", "drawer_full", "drawer_percent", "last_clean", "litter_percent",
    "model", "night_light", "online", "panel_lock", "sleep", "state", "state_text", "volume", "wait_minutes",
  ]);
  assert.deepEqual(keys(sample.robot.night_light), ["brightness", "mode"]);
  assert.deepEqual(keys(sample.robot.sleep), ["end", "on", "start", "toggle_ok", "varies"]);
});

test("litter sample cats and recent key sets", () => {
  assert.ok(sample.cats.length >= 1);
  for (const cat of sample.cats) {
    assert.deepEqual(keys(cat), ["id", "last_visit", "name", "weight_lb", "weights"]);
    for (const w of cat.weights) assert.deepEqual(keys(w), ["at", "lb"]);
  }
  assert.ok(sample.recent.length >= 1);
  for (const r of sample.recent) assert.deepEqual(keys(r), ["at", "cat", "event", "label"]);
});

test("litter sample timestamps are UTC whole seconds", () => {
  const utc = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/;
  assert.match(sample.link.last_seen, utc);
  assert.match(sample.robot.last_clean, utc);
  for (const r of sample.recent) assert.match(r.at, utc);
  for (const c of sample.cats) for (const w of c.weights) assert.match(w.at, utc);
});
