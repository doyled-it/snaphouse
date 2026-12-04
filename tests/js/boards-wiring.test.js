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
const NEW = ["boards-model.js", "boards-flows.js", "boards-card.js", "boards-editor.js", "board-preview.js", "board-preview-model.js", "board-preview-live.js", "board-preview-live-model.js", "board-layouts.js", "calendars-model.js", "calendars-card.js"];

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
  // The field's value is never written to the DOM as text.
  assert.doesNotMatch(src, /textContent\s*=\s*[^;]*link/);
});

test("the link field has no form around it and asks the browser to keep nothing", () => {
  const html = read("index.html");
  const start = html.indexOf('id="calendars"');
  const section = html.slice(start, html.indexOf('id="feed-status"'));
  // A password field in a submitted <form> invites Chrome's "Save password?" offer, which would
  // keep the calendar link. A button and the Enter key do the job instead.
  assert.doesNotMatch(section, /<form\b/);
  assert.doesNotMatch(section, /type="submit"/);
  const input = section.match(/<input id="cal-link"[^>]*>/)[0];
  assert.match(input, /type="password"/);
  assert.match(input, /autocomplete="new-password"/);
  assert.doesNotMatch(input, /name=/);
  const card = read("calendars-card.js");
  assert.doesNotMatch(card, /addEventListener\("submit"/);
  assert.match(card, /event\.key === "Enter"/);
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

test("the panel and phone chrome are untouched: the panel files carry no boards editing, card or calendar code", () => {
  for (const f of readdirSync(SITE).filter((n) => n.startsWith("panel"))) {
    assert.doesNotMatch(readFileSync(path.join(SITE, f), "utf8"), /boards-editor|boards-card|calendars-|board-editor/, f);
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

test("a calendar or board write that cannot reach the house says so, not 'the art service'", () => {
  const src = read("rooms.js");
  assert.match(src, /const HOUSE_UNREACHABLE = "Could not reach the house\. Try again\.";/);
  assert.match(src, /async function postApi\(path, body, unreachable = "Could not reach the art service\."\)/);
  const uses = src.match(/postApi\(path, body, HOUSE_UNREACHABLE\)/g) || [];
  assert.ok(uses.length >= 3, "the board writes, the schedule writer and the calendar writes pass the neutral sentence");
});

test("every way out of a dirty editor goes through the hash guard, and the page warns before unload", () => {
  const src = read("rooms.js");
  assert.match(src, /function onHashChange\(\) \{\s*if \(holdEditorLeave\(\)\) \{\s*return;/);
  assert.match(src, /guardLeave\(\{ here, dirty: boardEditor\.hasUnsaved\(\), nextHash: next \}\)/);
  assert.match(src, /boardEditor\.askLeave\(next\)/);
  assert.match(src, /onDirty: \(dirty\) => setLeaveWarning\(dirty\)/);
  assert.match(src, /window\[on \? "addEventListener" : "removeEventListener"\]\("beforeunload", warnBeforeUnload\)/);
  // The tabs and the frame switcher navigate by hash, so the same guard holds them.
  assert.match(src, /window\.location\.hash = `#frame\/\$\{row\.id\}`/);
});

test("an editor hash naming an unknown frame is rewritten to the selected frame", () => {
  const src = read("rooms.js");
  assert.match(src, /normalizeEditorHash\(view, frameIds\(\), state\.selectedFrame\)/);
  assert.match(src, /history\.replaceState\(null, "", fixed\)/);
});
