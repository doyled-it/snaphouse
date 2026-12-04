// Wiring checks for the Music section on Listen: the card finds every element it uses, the
// panel never builds it, polling sleeps with the page, and the copy stays plain. rooms.js is
// bound to the DOM, so these read the source.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const SITE = fileURLToPath(new URL("../../roles/room_picker/files/site/", import.meta.url));
const read = (f) => readFileSync(path.join(SITE, f), "utf8");

function musicMarkup() {
  const html = read("index.html");
  const a = html.indexOf('<section id="music-section"');
  const b = html.indexOf('<!-- The play history');
  const c = html.indexOf('<section id="music-detail"');
  const d = html.indexOf("</section>", c) + "</section>".length;
  assert.ok(a > 0 && b > a && c > b);
  return html.slice(a, b) + html.slice(c, d);
}

test("every element id the Music card looks up exists once in index.html", () => {
  const html = read("index.html");
  const src = read("music-card.js");
  const ids = [...src.matchAll(/\$\("([^"]+)"\)/g)].map((m) => m[1]);
  assert.ok(ids.length > 20);
  for (const id of ids) {
    assert.equal(html.split(`id="${id}"`).length - 1, 1, `#${id} appears once in index.html`);
  }
});

test("rooms.js builds the card only off the panel, polls status through page-timers and wires the command", () => {
  const src = read("rooms.js");
  assert.match(src, /import \{ createMusicCard \} from "\.\/music-card\.js";/);
  assert.match(src, /const musicCard = PANEL_MODE\s*\? null\s*: createMusicCard\(/);
  assert.match(src, /timers\.add\(\(\) => musicCard\.refreshStatus\(\), MUSIC_STATUS_MS\);/);
  assert.match(src, /MUSIC_STATUS_MS = 60000/);
  assert.match(src, /play: \(body\) => musicFlows\.play\(body\)/);
  assert.match(src, /playNext: \(body\) => musicFlows\.playNext\(body\)/);
});

test("the section and its page are hidden in the markup and under the wall panel", () => {
  assert.match(read("index.html"), /<section id="music-section"[^>]*\bhidden>/);
  assert.match(read("index.html"), /<section id="music-detail"[^>]*\bhidden>/);
  assert.match(read("style.css"), /html\[data-panel\] #music-section,\s*html\[data-panel\] #music-detail \{\s*display: none !important;/);
  assert.match(read("style.css"), /#screen-listen\[data-view="music"\] > :not\(#music-detail\)/);
});

test("the card uses no storage, cookies, console or location writes, and never imports rooms.js", () => {
  const src = read("music-card.js");
  for (const bad of [/localStorage/, /sessionStorage/, /indexedDB/, /document\.cookie/, /console\./, /location\./, /from "\.\/rooms\.js"/]) {
    assert.doesNotMatch(src, bad);
  }
});

test("the copy never says helper, hub, index or API and has no dashes", () => {
  const copy = musicMarkup().replace(/<[^>]*>/g, " ").replace(/\s+/g, " ");
  const strings = [...read("music-card.js").matchAll(/"([^"\n]{6,})"/g)].map((m) => m[1]).filter((t) => /\s/.test(t) && !t.startsWith("/"));
  for (const text of [copy, ...strings]) {
    assert.doesNotMatch(text, /\b(helper|hub|index|api)\b/i, text);
  }
  for (const file of ["music-card.js", "music-model.js", "nav-model.js", "style.css", "desktop.css", "index.html"]) {
    const src = read(file);
    assert.ok(!src.includes("\u2014") && !src.includes("\u2013"), `${file} has a dash`);
  }
  assert.match(copy, /Nothing here yet\./);
  assert.match(copy, /No matches\./);
});

test("the section follows the rooms and sits before the play history, with the page last", () => {
  const html = read("index.html");
  const at = (needle) => html.indexOf(needle);
  assert.ok(at('id="rooms-section"') < at('id="music-section"'));
  assert.ok(at('id="music-section"') < at('id="play-history-section"'));
  assert.ok(at('id="play-history-section"') < at('id="music-detail"'));
});

test("rooms.js finds every Mac control element once in index.html and wires the flows", () => {
  const html = read("index.html");
  const src = read("rooms.js");
  for (const id of ["np-mac", "np-shuffle", "np-repeat", "np-upnext", "np-mac-error", "md-confirm", "md-confirm-text", "md-confirm-play", "md-confirm-cancel", "md-notice"]) {
    assert.equal(html.split(`id="${id}"`).length - 1, 1, `#${id} appears once`);
    assert.ok(src.includes(`"${id}"`), `rooms.js looks up ${id}`);
  }
  assert.match(src, /import \{ createMusicFlows, livingRoomIdOf \} from "\.\/music-flows\.js";/);
  assert.match(src, /"\/music-state\.json"|music-state\.json/);
  assert.match(src, /livingRoomId: \(\) =>/);
  assert.match(src, /livingRoomIdOf\(state\.config\.rooms\)/);
});

test("the Mac state is polled through page-timers, fast only while a Mac track plays", () => {
  const src = read("rooms.js");
  assert.match(src, /MUSIC_STATE_MS = 2000/);
  assert.match(src, /MUSIC_STATE_IDLE_EVERY = 30/);
  assert.match(src, /timers\.add\(musicStateTick, MUSIC_STATE_MS\)/);
  assert.match(src, /macSource\(state\.nowTrack, state\.music, Date\.now\(\)\)/);
});

test("the Mac copy has no banned words or dashes", () => {
  const html = read("index.html");
  const a = html.indexOf('id="np-mac"');
  const b = html.indexOf('id="np-howto"');
  const c = html.indexOf('id="md-confirm"');
  const d = html.indexOf('id="md-hint"');
  const copy = (html.slice(a, b) + html.slice(c, d)).replace(/<[^>]*>/g, " ");
  assert.doesNotMatch(copy, /\b(helper|hub|index|api)\b/i);
  for (const file of ["music-flows.js", "now-model.js"]) {
    const text = read(file);
    assert.ok(!text.includes("\u2014") && !text.includes("\u2013"), `${file} has a dash`);
  }
});

test("the desktop Mac row has its own grid track, below the transport buttons", () => {
  const css = read("desktop.css");
  const rule = (selector) => {
    const at = css.indexOf(selector);
    assert.ok(at >= 0, `${selector} exists`);
    return css.slice(at, css.indexOf("}", at));
  };
  const row = (text) => Number(/grid-row:\s*(\d+)\s*;/.exec(text)[1]);
  const controls = rule("html:not([data-panel]) .np-controls:not([hidden])");
  const mac = rule("html:not([data-panel]) .np-mac:not([hidden])");
  assert.notEqual(row(mac), row(controls));
  assert.ok(row(mac) > row(controls));
  assert.match(rule("html:not([data-panel]) #now-playing:has(#np-mac:not([hidden]))"), /grid-template-rows:\s*auto auto auto;/);
  // The hero keeps one height in every state.
  assert.match(rule("html:not([data-panel]) #now-playing {"), /height: calc\(var\(--art\) \+ 2 \* var\(--pad\)\);/);
  // Shuffle and Repeat sit in the controls row, not the Mac row.
  const html = read("index.html");
  const controlsBlock = html.slice(html.indexOf('id="np-controls"'), html.indexOf('id="np-airplay"'));
  assert.ok(controlsBlock.includes('id="np-shuffle"') && controlsBlock.includes('id="np-repeat"'));
});
