// The Music section on Listen, run under a fake DOM with injected transport and timers.
// Every title in here is invented.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createMusicCard } from "../../roles/room_picker/files/site/music-card.js";
import { flush, pageDocument } from "./page-harness.js";

const A1 = "A1B2C3D4E5F60718";
const A2 = "0000000000000002";
const P1 = "FFFFFFFFFFFFFFF1";
const album = (id, title) => ({ id, title, artist: "Test Artist", year: 2020, cover: null, added: null, played: null });
const HOME = {
  recent_played: [album(A1, "Paper Lanterns")],
  recent_added: [album(A2, "Salt and Signal")],
  pinned: [{ id: P1, name: "Sunday Kitchen", track_count: 4, cover: null, pinned: true }],
};
const PLAYLISTS = { playlists: [{ id: P1, name: "Sunday Kitchen", track_count: 4, cover: null, pinned: true }] };
const ALBUM_DOC = {
  id: A1,
  title: "Paper Lanterns",
  subtitle: "Test Artist, 2020",
  cover: "/music-covers/0123456789abcdef0123456789abcdef01234567.jpg",
  tracks: [
    { id: "00000000000000A1", n: 1, title: "First Song", artist: "Test Artist", seconds: 200 },
    { id: "00000000000000A2", n: 2, title: "Second Song", artist: "Test Artist", seconds: 65 },
  ],
};
const ok = (doc) => ({ status: 200, text: JSON.stringify(doc) });
const STATUS = ok({ helper: { online: true, last_seen_s: 3 }, indexed: true, rev: 1 });

function deferred() {
  let resolve;
  const promise = new Promise((r) => (resolve = r));
  return { promise, resolve };
}

function setup(routes = {}, { play, playNext } = {}) {
  const doc = pageDocument();
  const calls = [];
  const table = {
    "/api/music/status": STATUS,
    "/api/music/home": ok(HOME),
    "/api/music/playlists": ok(PLAYLISTS),
    ...routes,
  };
  const get = async (path) => {
    calls.push(path);
    const r = table[path];
    if (typeof r === "function") return r(path);
    return r || { status: 404, text: "{}" };
  };
  const timers = { queue: [], next: 1 };
  timers.setTimeout = (fn, ms) => {
    const id = timers.next++;
    timers.queue.push({ id, fn, ms });
    return id;
  };
  timers.clearTimeout = (id) => {
    timers.queue = timers.queue.filter((t) => t.id !== id);
  };
  timers.fire = async () => {
    const due = timers.queue;
    timers.queue = [];
    for (const t of due) await t.fn();
    await flush();
  };
  const plays = [];
  const queued = [];
  const navs = [];
  const scrolls = [];
  const host = {
    play: play || (async (body) => (plays.push(body), { status: 200, text: '{"ok":true}' })),
    playNext: playNext || (async (body) => (queued.push(body), { status: 200, text: '{"ok":true}' })),
    navigate: (hash) => navs.push(hash),
    scrollY: () => 240,
    scrollTo: (y) => scrolls.push(y),
  };
  const card = createMusicCard({ doc, get, post: async () => ({ status: 200, text: "{}" }), host, timers, now: () => 0 });
  card.wire();
  return { doc, card, calls, timers, plays, queued, navs, scrolls, table };
}

const type = async (doc, timers, text) => {
  const input = doc.getElementById("music-search");
  input.value = text;
  await input.dispatch("input");
  return input;
};

test("search typing sends one request after the debounce and ignores a stale reply", async () => {
  const slow = deferred();
  const fast = deferred();
  const replies = [slow, fast];
  const { doc, card, calls, timers } = setup({ "/api/music/search?q=ab": () => replies.shift().promise });
  await card.refreshStatus();
  await flush();
  await type(doc, timers, "a");
  await type(doc, timers, "ab");
  assert.equal(timers.queue.length, 1, "one pending timer: the first keystroke was cancelled");
  assert.equal(calls.filter((c) => c.startsWith("/api/music/search")).length, 0, "nothing is sent before the debounce");
  await timers.fire();
  assert.equal(calls.filter((c) => c.startsWith("/api/music/search")).length, 1);
  // A second query goes out while the first is still unanswered; only the later reply is drawn.
  await type(doc, timers, "ab ");
  await timers.fire();
  const results = (title) => ok({ albums: [album(A1, title)], artists: [], playlists: [] });
  fast.resolve(results("Newer Result"));
  await flush();
  slow.resolve(results("Older Result"));
  await flush();
  const shown = doc.getElementById("music-albums").children.map((n) => n.textContent).join("|");
  assert.match(shown, /Newer Result/);
  assert.doesNotMatch(shown, /Older Result/);
});

test("an empty or whitespace query restores Recent and favorites", async () => {
  const { doc, card, timers } = setup({
    "/api/music/search?q=zz": ok({ albums: [], artists: [], playlists: [] }),
  });
  await card.refreshStatus();
  await flush();
  await type(doc, timers, "zz");
  await timers.fire();
  assert.equal(doc.getElementById("music-results").hidden, false);
  assert.equal(doc.getElementById("music-browse").hidden, true);
  assert.equal(doc.getElementById("music-nomatch").textContent, "No matches.");
  await type(doc, timers, "   ");
  await timers.fire();
  assert.equal(doc.getElementById("music-results").hidden, true);
  assert.equal(doc.getElementById("music-browse").hidden, false);
});

test("empty library shows an empty message not a blank card", async () => {
  const { doc, card } = setup({
    "/api/music/home": ok({ recent_played: [], recent_added: [], pinned: [] }),
    "/api/music/playlists": ok({ playlists: [] }),
  });
  await card.refreshStatus();
  await flush();
  assert.equal(doc.getElementById("music-section").hidden, false);
  assert.equal(doc.getElementById("music-empty").hidden, false);
  assert.equal(doc.getElementById("music-empty").textContent, "Nothing here yet.");
  assert.equal(doc.getElementById("music-browse").hidden, true);
});

test("section hidden on 403", async () => {
  const { doc, card, calls } = setup({ "/api/music/status": { status: 403, text: '{"error":"Music can only be used from the home Wi-Fi.","code":"home_only"}' } });
  await card.refreshStatus();
  await flush();
  assert.equal(doc.getElementById("music-section").hidden, true);
  assert.deepEqual(calls, ["/api/music/status"], "nothing else is read");
  assert.equal(card.visible(), false);
});

test("a 404, a malformed body and indexed false keep the section hidden", async () => {
  for (const reply of [
    { status: 404, text: "{}" },
    { status: 200, text: "not json" },
    ok({ helper: { online: true, last_seen_s: 1 }, indexed: false, rev: 0 }),
  ]) {
    const { doc, card } = setup({ "/api/music/status": reply });
    await card.refreshStatus();
    await flush();
    assert.equal(doc.getElementById("music-section").hidden, true);
  }
});

test("a body is parsed only on a 200", async () => {
  const { doc, card } = setup({ "/api/music/home": { status: 500, text: JSON.stringify(HOME) } });
  await card.refreshStatus();
  await flush();
  assert.equal(doc.getElementById("music-recent").children.length, 0);
});

test("rows keep their nodes across an identical poll", async () => {
  const { doc, card, table } = setup();
  await card.refreshStatus();
  await flush();
  const before = [...doc.getElementById("music-recent").children];
  const playlistsBefore = [...doc.getElementById("music-playlists").children];
  assert.ok(before.length >= 3, "pinned, played and added all show");
  table["/api/music/status"] = ok({ helper: { online: true, last_seen_s: 3 }, indexed: true, rev: 2 });
  await card.refreshStatus();
  await flush();
  const after = doc.getElementById("music-recent").children;
  assert.equal(after.length, before.length);
  after.forEach((node, i) => assert.equal(node, before[i], "same node"));
  doc.getElementById("music-playlists").children.forEach((node, i) => assert.equal(node, playlistsBefore[i]));
});

test("a poll with the same rev reads nothing more", async () => {
  const { card, calls } = setup();
  await card.refreshStatus();
  await flush();
  const n = calls.length;
  await card.refreshStatus();
  await flush();
  assert.deepEqual(calls.slice(n), ["/api/music/status"]);
});

test("tapping an album card goes to its page and remembers the scroll", async () => {
  const { doc, card, navs } = setup();
  await card.refreshStatus();
  await flush();
  const cardNode = doc.getElementById("music-recent").children.find((n) => n.dataset.id === A1);
  await cardNode.click();
  assert.deepEqual(navs, [`#listen/album/${A1}`]);
});

test("the album page shows the cover, title, subtitle and one row per track", async () => {
  const { doc, card } = setup({ [`/api/music/albums/${A1}`]: ok(ALBUM_DOC) });
  await card.refreshStatus();
  await card.show({ kind: "album", id: A1 });
  await flush();
  assert.equal(doc.getElementById("music-detail").hidden, false);
  assert.equal(doc.getElementById("md-title").textContent, "Paper Lanterns");
  assert.equal(doc.getElementById("md-sub").textContent, "Test Artist, 2020");
  assert.equal(doc.getElementById("md-cover").getAttribute("src"), ALBUM_DOC.cover);
  const rows = doc.getElementById("md-tracks").children;
  assert.equal(rows.length, 2);
  assert.match(rows[1].textContent, /Second Song/);
  assert.match(rows[1].textContent, /1:05/);
});

test("tapping a track sends play with that track id", async () => {
  const { doc, card, plays } = setup({ [`/api/music/albums/${A1}`]: ok(ALBUM_DOC) });
  await card.refreshStatus();
  await card.show({ kind: "album", id: A1 });
  await flush();
  await doc.getElementById("md-tracks").children[1].click();
  assert.deepEqual(plays, [{ action: "play", kind: "album", id: A1, track: "00000000000000A2" }]);
});

test("Play, Shuffle and Play next send their bodies", async () => {
  const { doc, card, plays, queued } = setup({ [`/api/music/playlists/${P1}`]: ok({ ...ALBUM_DOC, id: P1, title: "Sunday Kitchen" }) });
  await card.refreshStatus();
  await card.show({ kind: "playlist", id: P1 });
  await flush();
  await doc.getElementById("md-play").click();
  await doc.getElementById("md-shuffle").click();
  await doc.getElementById("md-next").click();
  assert.deepEqual(plays, [
    { action: "play", kind: "playlist", id: P1 },
    { action: "play", kind: "playlist", id: P1, shuffle: true },
  ]);
  assert.deepEqual(queued, [{ action: "play_next", kind: "playlist", id: P1 }]);
});

test("a failed play shows the service's sentence inline and a superseded one stays quiet", async () => {
  let reply = { status: 503, text: '{"error":"The Mac is not responding.","code":"helper_offline"}' };
  const { doc, card } = setup({ [`/api/music/albums/${A1}`]: ok(ALBUM_DOC) }, { play: async () => reply });
  await card.refreshStatus();
  await card.show({ kind: "album", id: A1 });
  await flush();
  await doc.getElementById("md-play").click();
  assert.equal(doc.getElementById("md-error").textContent, "The Mac is not responding.");
  assert.equal(doc.getElementById("md-error").hidden, false);
  reply = { status: 200, text: '{"ok":true}' };
  await doc.getElementById("md-play").click();
  assert.equal(doc.getElementById("md-error").hidden, true);
  reply = { status: 409, text: '{"error":"Replaced.","code":"superseded"}' };
  await doc.getElementById("md-play").click();
  assert.equal(doc.getElementById("md-error").hidden, true);
});

test("an unknown id says it is gone and offers Back", async () => {
  const { doc, card } = setup({});
  await card.refreshStatus();
  await card.show({ kind: "album", id: "00000000000000EE" });
  await flush();
  assert.equal(doc.getElementById("md-missing").hidden, false);
  assert.equal(doc.getElementById("md-missing").textContent, "That is no longer in the library.");
  assert.equal(doc.getElementById("md-back").hidden, false);
  assert.equal(doc.getElementById("md-tracks").hidden, true);
});

test("an artist page lists their albums", async () => {
  const { doc, card, navs } = setup({ "/api/music/artists/00000000000000B1": ok({ name: "Test Artist", albums: [album(A1, "Paper Lanterns")] }) });
  await card.refreshStatus();
  await card.show({ kind: "artist", id: "00000000000000B1" });
  await flush();
  assert.equal(doc.getElementById("md-title").textContent, "Test Artist");
  assert.equal(doc.getElementById("md-albums").children.length, 1);
  assert.equal(doc.getElementById("md-actions").hidden, true);
  await doc.getElementById("md-albums").children[0].click();
  assert.deepEqual(navs, [`#listen/album/${A1}`]);
});

test("going back to the home view restores the scroll the tap started from", async () => {
  const { doc, card, scrolls } = setup({ [`/api/music/albums/${A1}`]: ok(ALBUM_DOC) });
  await card.refreshStatus();
  await flush();
  await doc.getElementById("music-recent").children.find((n) => n.dataset.id === A1).click();
  await card.show({ kind: "album", id: A1 });
  await flush();
  await card.show({ kind: "home", id: null });
  assert.equal(scrolls.at(-1), 240);
  assert.equal(doc.getElementById("music-detail").hidden, true);
});

test("a surviving track row never sends another container's id", async () => {
  const P2 = "FFFFFFFFFFFFFFF2";
  const { doc, card, plays } = setup({
    [`/api/music/albums/${A1}`]: ok(ALBUM_DOC),
    [`/api/music/playlists/${P2}`]: ok({ ...ALBUM_DOC, id: P2, title: "Mixed" }),
  });
  await card.refreshStatus();
  await card.show({ kind: "album", id: A1 });
  await flush();
  await card.show({ kind: "home", id: null });
  await card.show({ kind: "playlist", id: P2 });
  await flush();
  await doc.getElementById("md-tracks").children[0].click();
  assert.deepEqual(plays, [{ action: "play", kind: "playlist", id: P2, track: "00000000000000A1" }]);
});

test("opening another page clears the old title and tracks before the reply lands", async () => {
  const slow = deferred();
  const { doc, card } = setup({ [`/api/music/albums/${A1}`]: ok(ALBUM_DOC), [`/api/music/playlists/${P1}`]: () => slow.promise });
  await card.refreshStatus();
  await card.show({ kind: "album", id: A1 });
  await flush();
  const pending = card.show({ kind: "playlist", id: P1 });
  assert.equal(doc.getElementById("md-tracks").children.length, 0);
  assert.equal(doc.getElementById("md-title").textContent, "");
  slow.resolve(ok({ ...ALBUM_DOC, id: P1, title: "Sunday Kitchen" }));
  await pending;
});

test("a song twice in one playlist keeps both rows", async () => {
  const dup = { ...ALBUM_DOC, id: P1, tracks: [ALBUM_DOC.tracks[0], ALBUM_DOC.tracks[1], { ...ALBUM_DOC.tracks[0], n: 3 }, { ...ALBUM_DOC.tracks[0], n: 4 }] };
  const { doc, card } = setup({ [`/api/music/playlists/${P1}`]: ok(dup) });
  await card.refreshStatus();
  await card.show({ kind: "playlist", id: P1 });
  await flush();
  assert.equal(doc.getElementById("md-tracks").children.length, 4);
});

test("a failed status read keeps the section and the open page", async () => {
  for (const bad of [{ status: 0, text: "" }, { status: 502, text: "" }, () => { throw new Error("net"); }]) {
    const { doc, card, table } = setup({ [`/api/music/albums/${A1}`]: ok(ALBUM_DOC) });
    await card.refreshStatus();
    await card.show({ kind: "album", id: A1 });
    await flush();
    table["/api/music/status"] = bad;
    await card.refreshStatus();
    await flush();
    assert.equal(card.visible(), true);
    assert.equal(doc.getElementById("music-section").hidden, false);
    assert.equal(doc.getElementById("music-detail").hidden, false);
  }
});
