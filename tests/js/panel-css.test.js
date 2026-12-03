import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const site = new URL("../../roles/room_picker/files/site/", import.meta.url);
const css = readFileSync(new URL("panel.css", site), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");

// [{ selector, body }] for top-level rules, flattening @media and @keyframes bodies.
function rules(text) {
  const out = [];
  const re = /([^{}]+)\{([^{}]*)\}/g;
  let m;
  while ((m = re.exec(text))) out.push({ selector: m[1].trim(), body: m[2] });
  return out;
}
const all = rules(css).filter((r) => !/^\d+%|^from|^to$/.test(r.selector));

test("every panel rule is scoped under html[data-panel]", () => {
  for (const { selector } of all) {
    for (const part of selector.split(",")) {
      assert.match(part.trim(), /^html\[data-panel\]/, `unscoped selector: ${part.trim()}`);
    }
  }
});

test("no panel text is under 20px, except the rail labels (17px) and tile lines (19px), the two numbers the design fixes", () => {
  for (const { selector, body } of all) {
    for (const m of body.matchAll(/font-size:\s*(\d+(?:\.\d+)?)px/g)) {
      const px = Number(m[1]);
      if (px >= 20) continue;
      const allowed = (/\.p-rail-label/.test(selector) && px === 17) || (/\.p-tile-line/.test(selector) && px === 19);
      assert.ok(allowed, `${selector} uses ${px}px`);
    }
  }
});

test("the rail is 96px wide and the strip 48px tall", () => {
  const rail = all.find((r) => /\.p-rail$/.test(r.selector));
  assert.match(rail.body, /width:\s*96px/);
  const strip = all.find((r) => /\.p-strip$/.test(r.selector));
  assert.match(strip.body, /height:\s*48px/);
});

test("style.css keeps the existing landscape block untouched", () => {
  const style = readFileSync(new URL("style.css", site), "utf8");
  assert.match(style, /@media \(min-width: 720px\) and \(max-height: 540px\)/);
});

function rule(sel) {
  const found = all.find((r) => r.selector.split(",").some((p) => p.trim() === `html[data-panel] ${sel}`));
  assert.ok(found, `missing rule ${sel}`);
  return found.body;
}

test("Now playing sizes follow the design", () => {
  assert.match(rule(".p-now-art"), /width:\s*300px/);
  assert.match(rule(".p-now-art"), /height:\s*300px/);
  assert.match(rule(".p-now-title"), /font-size:\s*34px/);
  assert.match(rule(".p-now-title"), /-webkit-line-clamp:\s*2/);
  assert.match(rule(".p-now-artist"), /font-size:\s*24px/);
  assert.match(rule(".p-now-btn"), /height:\s*92px/);
  assert.match(rule(".p-now-rooms"), /height:\s*64px/);
  assert.match(rule(".p-now-paused"), /font-size:\s*20px/);
  assert.match(rule(".p-now[data-paused=\"1\"] .p-now-art"), /opacity:/);
});

test("ambient Now Playing sizes follow the design", () => {
  assert.match(rule(".p-amb-art"), /width:\s*340px/);
  assert.match(rule(".p-amb-title"), /font-size:\s*40px/);
  assert.match(rule(".p-amb-artist"), /font-size:\s*28px/);
});

test("settings rows are 72px tall and their buttons at least 72px square", () => {
  assert.match(rule(".p-srow"), /height:\s*72px/);
  const btn = rule(".p-sbtn");
  assert.match(btn, /width:\s*72px/);
  assert.match(btn, /height:\s*72px/);
  assert.match(rule(".p-schip"), /height:\s*72px/);
});

test("the settings pages and the screensaver preview are styled under html[data-panel]", () => {
  for (const sel of [".p-sset", ".p-hbar", ".p-tval", ".p-schips", ".p-schip.soon", ".p-saver-preview", ".p-sset-status"]) {
    assert.ok(typeof rule(sel) === "string", `missing rule for ${sel}`);
  }
});

test("More tiles put the icon beside the text so three rows fit the 422px stage", () => {
  const tile = rule(".p-tile");
  assert.match(tile, /display:\s*grid/);
  assert.match(tile, /grid-template-columns:\s*auto 1fr/);
  assert.match(rule(".p-tile > svg"), /grid-row:\s*1 \/ span 2/);
  assert.match(rule(".p-more"), /grid-auto-rows:\s*minmax\(0, 1fr\)/);
});

test("screens crossfade in 150ms without trapping taps, and reduced motion turns it off", () => {
  const raw = readFileSync(new URL("panel.css", site), "utf8");
  assert.match(raw, /\.p-screen-in\s*\{[^}]*animation:[^;}]*150ms/);
  const leaving = all.find((r) => /\.p-screen-out$/.test(r.selector));
  assert.ok(leaving, "no .p-screen-out rule");
  assert.match(leaving.body, /pointer-events:\s*none/);
  assert.match(leaving.body, /position:\s*absolute/);
  assert.match(raw, /prefers-reduced-motion:\s*reduce\)[\s\S]*\.p-screen-in/);
});

test("the progress fills glide for 1s linear only when marked, and not under reduced motion", () => {
  const raw = readFileSync(new URL("panel.css", site), "utf8");
  assert.match(raw, /\.p-np-progress-fill\[data-glide="1"\][^{]*\{[^}]*transition:\s*transform 1s linear/);
  assert.match(raw, /\.p-amb-fill\[data-glide="1"\]/);
  assert.match(raw, /\.p-now-fill\[data-glide="1"\]/);
  assert.match(raw, /prefers-reduced-motion:\s*reduce\)[\s\S]*data-glide/);
});

test("Boards screen: targets at least 76px, rows hold a 76px target, text at least 20px", () => {
  assert.match(rule(".p-boards-btn"), /min-height:\s*76px/);
  assert.match(rule(".p-boards-link"), /min-height:\s*76px/);
  const row = rule(".p-brow");
  assert.ok(Number(/min-height:\s*(\d+)px/.exec(row)[1]) >= 76);
  for (const sel of [".p-boards-line", ".p-brow-name", ".p-brow-line", ".p-boards-btn"]) {
    assert.ok(Number(/font-size:\s*(\d+)px/.exec(rule(sel))[1]) >= 20, sel);
  }
});

test("Boards list scrolls inside itself and the screen never scrolls the page", () => {
  assert.match(rule(".p-boards-list"), /overflow-y:\s*auto/);
  assert.match(rule(".p-boards"), /height:\s*100%/);
});

test("Boards status line takes two lines: no nowrap, clamp 2, at least 20px", () => {
  const body = rule(".p-boards-line");
  assert.doesNotMatch(body, /nowrap/);
  assert.match(body, /-webkit-line-clamp:\s*2/);
  assert.match(body, /max-height:\s*56px/);
  assert.match(body, /line-height:\s*28px/);
  assert.ok(Number(/font-size:\s*(\d+)px/.exec(body)[1]) >= 20);
});

test("Boards buttons let a frame name wrap to two lines", () => {
  const body = rule(".p-boards-btn");
  assert.doesNotMatch(body, /nowrap/);
  assert.ok(Number(/font-size:\s*(\d+)px/.exec(body)[1]) >= 20);
});

test("Boards fit 800x480: with the real row height, a one-line status, three rows and the buttons fit the 422px stage", () => {
  const px = (sel, prop) => Number(new RegExp(`(?:^|[\\s;])${prop}:\\s*(\\d+)px`).exec(rule(sel))[1]);
  const pad = Number(/padding:\s*(\d+)px/.exec(rule(".p-brow"))[1]);
  const border = Number(/border:\s*(\d+)px/.exec(rule(".p-brow"))[1]);
  // The thumbnail is a 5:3 preview at its CSS width.
  const thumbH = Math.ceil((px(".p-brow-thumb", "width") * 3) / 5);
  const row = Math.max(px(".p-brow", "min-height"), thumbH + 2 * pad + 2 * border);
  const gap = px(".p-boards", "gap");
  const total = px(".p-boards-line", "min-height") + gap + (3 * row + 2 * px(".p-boards-list", "gap")) + gap + px(".p-boards-btn", "min-height");
  assert.ok(total <= 480 - 48 - 10, `three boards need ${total}px (row ${row}px)`);
  assert.ok(row >= 76, "a row stays a 76px target");
});
