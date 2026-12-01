// Wiring checks for the Boards page: the cards find every element they use, the link never
// reaches storage or logs, polling sleeps with the page, and the panel and phone chrome are
// untouched. rooms.js is bound to the DOM, so these read the source.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const SITE = fileURLToPath(new URL("../../roles/room_picker/files/site/", import.meta.url));
const read = (f) => readFileSync(path.join(SITE, f), "utf8");
const NEW = ["boards-model.js", "boards-flows.js", "boards-card.js", "boards-editor.js", "board-preview.js", "board-preview-model.js", "board-layouts.js", "calendars-model.js", "calendars-card.js"];

test("every element id the Boards and Calendars cards look up exists once in index.html", () => {
  const html = read("index.html");
  const ids = new Set([...html.matchAll(/\bid="([^"]+)"/g)].map((m) => m[1]));
  for (const file of ["boards-card.js", "boards-editor.js", "calendars-card.js"]) {
    const src = read(file);
    for (const m of src.matchAll(/\$\("([^"]+)"\)/g)) {
      assert.ok(ids.has(m[1]), `${file} looks up #${m[1]}, which index.html does not have`);
    }
  }
});

test("no new module uses storage, cookies, the URL or the console", () => {
  for (const file of NEW) {
    const src = read(file);
    for (const bad of [/localStorage/, /sessionStorage/, /indexedDB/, /document\.cookie/, /console\./, /location\.(search|hash)\s*=/]) {
      assert.doesNotMatch(src, bad, `${file} uses ${bad}`);
    }
  }
});

test("the calendar link is read once, sent through addBody and cleared in a finally", () => {
  const src = read("calendars-card.js");
  assert.match(src, /const link = q\.link\.value;/);
  assert.match(src, /finally \{\s*q\.link\.value = "";/);
  assert.equal((src.match(/q\.link\.value/g) || []).length, 2, "the field is read once and cleared once");
  assert.match(src, /addBody\(link\)/);
  // addBody is the only builder: no other module puts a link in a body.
  for (const file of NEW.filter((f) => f !== "calendars-card.js" && f !== "calendars-model.js")) {
    assert.doesNotMatch(read(file), /\blink:/, `${file} builds a link body`);
  }
  const html = read("index.html");
  assert.match(html, /id="cal-link"[^>]*type="password"|type="password"[^>]*id="cal-link"/);
  assert.match(html, /id="cal-link"[^>]*autocomplete="off"/);
  // The field's value is never written to the DOM as text.
  assert.doesNotMatch(src, /textContent\s*=\s*[^;]*link/);
});

test("rooms.js shows boards on phone and desktop only, and polls the feed through page-timers", () => {
  const src = read("rooms.js");
  assert.match(src, /if \(!PANEL_MODE\) \{\s*boardsCard\.render\(\);/);
  assert.match(src, /timers\.add\(refreshCalendars, FEED_POLL_MS\)/);
  assert.match(src, /function refreshCalendars\(\) \{\s*if \(PANEL_MODE \|\| state\.screen !== "settings"\)/);
  assert.match(src, /function syncFrameView\(\) \{\s*if \(PANEL_MODE\)/);
});

test("Show now goes through the same send and confirm flow as Next and Back", () => {
  const src = read("rooms.js");
  assert.match(src, /sendFrameCommand\(frameId, "show_board", null, boardId\)/);
  assert.match(src, /label: boardName \? boardName\.name : null/);
});

test("the panel and phone chrome are untouched: the panel files do not mention boards", () => {
  for (const f of readdirSync(SITE).filter((n) => n.startsWith("panel"))) {
    assert.doesNotMatch(readFileSync(path.join(SITE, f), "utf8"), /boards-|calendars-|board-editor/, f);
  }
  assert.doesNotMatch(read("nav-model.js"), /TAB_ORDER = \[[^\]]*boards/i);
});

test("UI copy never says hub, API, seq, ICS or MQTT, and no new file has an em dash", () => {
  const html = read("index.html");
  const start = html.indexOf('id="boards"');
  const mid = html.slice(start, html.indexOf("Frame settings: every field saves itself"));
  const cal = html.slice(html.indexOf('id="calendars"'), html.indexOf('id="needs-attention"'));
  for (const chunk of [mid, cal]) {
    assert.doesNotMatch(chunk.replace(/<!--[\s\S]*?-->/g, ""), /\b(hub|API|seq|ICS|MQTT|Gantry)\b/);
  }
  for (const file of [...NEW, "style.css", "index.html"]) {
    assert.doesNotMatch(read(file), /\u2014/, `${file} has an em dash`);
  }
});

test("the board editor hash is kept: no new top-level tab", () => {
  const html = read("index.html");
  assert.equal((html.match(/class="tab"/g) || []).length, 7);
});
