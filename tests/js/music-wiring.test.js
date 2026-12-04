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
  assert.match(src, /play: \(body\) => musicPost\("\/api\/music\/command", body\)/);
  assert.match(src, /playNext: \(body\) => musicPost\("\/api\/music\/command", body\)/);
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
