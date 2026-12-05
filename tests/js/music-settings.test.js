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

test("every element id the section looks up exists once in index.html", async () => {
  const { readFileSync } = await import("node:fs");
  const site = new URL("../../roles/room_picker/files/site/", import.meta.url);
  const html = readFileSync(new URL("index.html", site), "utf8");
  const src = readFileSync(new URL("music-settings.js", site), "utf8");
  const ids = [...src.matchAll(/\$\("([^"]+)"\)/g)].map((m) => m[1]);
  assert.ok(ids.length >= 6);
  for (const id of ids) assert.equal(html.split(`id="${id}"`).length - 1, 1, `#${id} appears once`);
});

test("a toggle keeps the same button node and its focus", async () => {
  const { doc, card } = setup();
  card.setAvailable(true);
  await card.refresh();
  const before = switches(doc);
  const target = before[1];
  doc.activeElement = target;
  await target.click();
  const after = switches(doc);
  assert.ok(after[1] === target, "same node");
  assert.ok(doc.activeElement === target, "focus kept");
  assert.equal(target.getAttribute("aria-checked"), "true");
  assert.equal(target.textContent, "On");
  assert.ok(after.every((node, i) => node === before[i]));
});

test("a refresh with no change replaces no node, and a changed row replaces only that row", async () => {
  let library = [pl(1, false), pl(2, true), pl(3, false)];
  const doc = pageDocument();
  const card = createMusicSettings({
    document: doc,
    get: async () => ({ status: 200, text: JSON.stringify({ playlists: library }) }),
    post: async () => ({ status: 200, text: "{}" }),
    timers: { setTimeout: () => 0, clearTimeout: () => {} },
  });
  card.wire();
  card.setAvailable(true);
  await card.refresh();
  const rows = doc.getElementById("mp-list").children.slice();
  await card.refresh();
  const same = doc.getElementById("mp-list").children;
  assert.ok(same.length === rows.length && same.every((node, i) => node === rows[i]));
  library = [pl(1, false), { ...pl(2, true), name: "Renamed" }, pl(3, false)];
  await card.refresh();
  const next = doc.getElementById("mp-list").children;
  assert.ok(next[0] !== rows[0], "renamed row replaced");
  assert.ok(next[1] === rows[1], "row 1 kept");
  assert.ok(next[2] === rows[2], "row 2 kept");
});

test("a good read clears a read error sentence", async () => {
  let status = 500;
  const doc = pageDocument();
  const card = createMusicSettings({
    document: doc,
    get: async () => (status === 200 ? { status, text: JSON.stringify({ playlists: [pl(1, false)] }) } : { status, text: '{"error":"Something went wrong."}' }),
    post: async () => ({ status: 200, text: "{}" }),
    timers: { setTimeout: () => 0, clearTimeout: () => {} },
  });
  card.setAvailable(true);
  await card.refresh();
  assert.equal(doc.getElementById("mp-error").textContent, "Something went wrong.");
  status = 200;
  await card.refresh();
  assert.equal(doc.getElementById("mp-error").hidden, true);
});

test("the reply's pinned list seeds the switches", async () => {
  // the service keeps only the first id, so the second switch falls back to off
  const { doc, card } = setup({
    lists: [pl(1, false), pl(3, false), pl(4, false)],
    reply: () => ({ status: 200, text: JSON.stringify({ pinned: [{ ...pl(1, true) }] }) }),
  });
  card.setAvailable(true);
  await card.refresh();
  await switches(doc)[0].click();
  await switches(doc)[1].click();
  await new Promise((r) => setImmediate(r));
  const on = switches(doc).map((b) => b.getAttribute("aria-checked"));
  assert.deepEqual(on, ["true", "false", "false"]);
});
