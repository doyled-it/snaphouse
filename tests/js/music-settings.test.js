// Favorite playlists in Settings under a fake DOM: the switch posts the whole id list once,
// a 13th pin is refused before any write, and a failed save keeps the switch and offers Retry.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createMusicSettings } from "../../roles/room_picker/files/site/music-settings.js";
import { pageDocument } from "./page-harness.js";

const id = (n) => n.toString(16).toUpperCase().padStart(16, "0");
const pl = (n, pinned) => ({ id: id(n), name: `Mix ${n}`, track_count: n, cover: null, pinned });

function setup({ lists, reply } = {}) {
  const doc = pageDocument();
  const posts = [];
  const changed = [];
  const library = lists || [pl(1, false), pl(2, true), pl(3, false)];
  const card = createMusicSettings({
    document: doc,
    get: async () => ({ status: 200, text: JSON.stringify({ playlists: library }) }),
    post: async (path, body) => {
      posts.push({ path, body });
      if (reply) return reply(body);
      return { status: 200, text: JSON.stringify({ pinned: library.filter((p) => body.ids.includes(p.id)) }) };
    },
    onChanged: () => changed.push(1),
    timers: { setTimeout: () => 0, clearTimeout: () => {} },
  });
  card.wire();
  return { doc, card, posts, changed };
}

const switches = (doc) => doc.getElementById("mp-list").querySelectorAll("button");

test("pinned playlists list first, and the section follows the music section", async () => {
  const { doc, card } = setup();
  card.setAvailable(false);
  assert.equal(doc.getElementById("music-pins").hidden, true);
  card.setAvailable(true);
  await card.refresh();
  assert.equal(doc.getElementById("music-pins").hidden, false);
  assert.match(doc.getElementById("mp-list").textContent, /^Mix 2/);
  assert.equal(switches(doc).length, 3);
  assert.equal(switches(doc)[0].getAttribute("aria-checked"), "true");
});

test("switch posts the whole id list once", async () => {
  const { doc, card, posts, changed } = setup();
  card.setAvailable(true);
  await card.refresh();
  await switches(doc)[1].click();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].path, "/api/music/pinned");
  assert.deepEqual(posts[0].body, { ids: [id(2), id(1)] });
  assert.equal(changed.length, 1);
});

test("13th pin is refused inline before any write", async () => {
  const lists = Array.from({ length: 13 }, (_, i) => pl(i + 1, i < 12));
  const { doc, card, posts } = setup({ lists });
  card.setAvailable(true);
  await card.refresh();
  const last = switches(doc)[12];
  await last.click();
  assert.equal(posts.length, 0);
  assert.equal(last.getAttribute("aria-checked"), "false");
  assert.equal(doc.getElementById("mp-error").textContent, "You can pin up to 12 playlists.");
  assert.equal(doc.getElementById("mp-error").hidden, false);
});

test("failed save keeps the switch and shows Retry", async () => {
  let fail = true;
  const { doc, card, posts } = setup({
    reply: (body) => (fail ? { status: 500, text: '{"error":"Something went wrong."}' } : { status: 200, text: JSON.stringify({ pinned: [] }) }),
  });
  card.setAvailable(true);
  await card.refresh();
  await switches(doc)[1].click();
  assert.equal(switches(doc)[1].getAttribute("aria-checked"), "true");
  assert.equal(doc.getElementById("mp-error").textContent, "Something went wrong.");
  const status = doc.getElementById("mp-status");
  assert.match(status.textContent, /Couldn't save\./);
  // a re-read while the write is failed never overwrites the owner's switch
  await card.refresh();
  assert.equal(switches(doc)[1].getAttribute("aria-checked"), "true");
  fail = false;
  await status.querySelector("button").click();
  await new Promise((r) => setImmediate(r));
  assert.equal(posts.length, 2);
  assert.match(status.textContent, /Saved/);
  assert.equal(doc.getElementById("mp-error").hidden, true);
});

test("a 403 reads the home Wi-Fi sentence", async () => {
  const { doc, card } = setup({ reply: () => ({ status: 403, text: "{}" }) });
  card.setAvailable(true);
  await card.refresh();
  await switches(doc)[0].click();
  assert.equal(doc.getElementById("mp-error").textContent, "Music can only be used from the home Wi-Fi.");
});

test("rooms.js builds the section off the panel only, and every id it looks up exists once", async () => {
  const { readFileSync } = await import("node:fs");
  const site = new URL("../../roles/room_picker/files/site/", import.meta.url);
  const html = readFileSync(new URL("index.html", site), "utf8");
  const src = readFileSync(new URL("music-settings.js", site), "utf8");
  for (const [, id] of src.matchAll(/\$\("([^"]+)"\)/g)) {
    assert.equal(html.split(`id="${id}"`).length - 1, 1, `#${id} appears once`);
  }
  const rooms = readFileSync(new URL("rooms.js", site), "utf8");
  assert.match(rooms, /const musicSettings = PANEL_MODE\s*\? null\s*: createMusicSettings\(/);
  assert.match(rooms, /onChanged: \(\) => musicCard\.reloadBrowse\(\)/);
  assert.match(rooms, /musicSettings\.setAvailable\(shown\)/);
});
