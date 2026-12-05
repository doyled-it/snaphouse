// The Music screen's rules (music-model.js). Titles in the fixture are invented.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  parseHome,
  parseSearch,
  parseAlbum,
  parseArtist,
  parsePlaylists,
  parseMusicState,
  macSource,
  playBody,
  queueBody,
  controlBody,
  errorLine,
  unreachableLine,
  needsConfirm,
  confirmText,
  roomsOffNotice,
  playNextHint,
  searchDebounceMs,
  musicVisible,
} from "../../roles/room_picker/files/site/music-model.js";

const homeText = readFileSync(new URL("./fixtures/music-home.json", import.meta.url), "utf8");

const stateDoc = (over = {}) => JSON.stringify({
  version: 1, online: true, updated_at: "2026-12-04T10:00:00Z", playing: true, paused: false,
  shuffle: false, repeat: "off", track: { id: null, position_s: 12.5, duration_s: 200 },
  context: { kind: "album", id: "A1B2C3D4E5F60718" }, up_next: [], ...over,
});

test("parseHome reads the three lists and drops unusable rows", () => {
  const home = parseHome(homeText);
  assert.equal(home.recentPlayed.length, 2);
  assert.equal(home.recentPlayed[0].title, "Paper Lanterns");
  assert.equal(home.recentPlayed[1].year, null);
  assert.equal(home.recentAdded.length, 1);
  assert.equal(home.pinned[0].name, "Sunday Kitchen");
  const bad = JSON.stringify({ recent_played: [{ id: "nope", title: "x" }, 5], recent_added: [], pinned: [] });
  assert.deepEqual(parseHome(bad).recentPlayed, []);
});

test("parseSearch, parseAlbum and parsePlaylists read their documents", () => {
  const search = parseSearch(JSON.stringify({
    albums: [{ id: "0000000000000002", title: "Salt and Signal", artist: "Marlow Tide" }],
    artists: [{ id: "0000000000000009", name: "Marlow Tide", album_count: 2 }],
    playlists: [],
  }));
  assert.equal(search.albums.length, 1);
  assert.equal(search.artists[0].albumCount, 2);
  const album = parseAlbum(JSON.stringify({
    id: "0000000000000002", title: "Salt and Signal", subtitle: "Marlow Tide", cover: null,
    tracks: [{ id: "0000000000000010", n: 1, title: "Opener", artist: "Marlow Tide", seconds: 181 }, { n: "x" }],
  }));
  assert.equal(album.tracks.length, 1);
  assert.equal(album.tracks[0].seconds, 181);
  const lists = parsePlaylists(JSON.stringify({ playlists: [{ id: "FFFFFFFFFFFFFFF1", name: "Sunday Kitchen", track_count: 3, cover: null, pinned: false }] }));
  assert.equal(lists[0].pinned, false);
});

test("parseMusicState rejects version 2 and keeps nulls", () => {
  assert.equal(parseMusicState(stateDoc({ version: 2 })), null);
  const state = parseMusicState(stateDoc());
  assert.equal(state.online, true);
  assert.equal(state.track.id, null);
  assert.equal(state.context.kind, "album");
  const offline = parseMusicState(JSON.stringify({ version: 1, online: false, updated_at: null }));
  assert.equal(offline.online, false);
  assert.equal(offline.track, null);
  assert.equal(offline.context, null);
  assert.deepEqual(offline.upNext, []);
});

test("parse functions return null for malformed text without throwing", () => {
  for (const fn of [parseHome, parseSearch, parseAlbum, parsePlaylists, parseMusicState]) {
    for (const text of ["", "not json", "null", "[]", "5", undefined, null, "{\"version\":1"]) {
      assert.equal(fn(text), null);
    }
  }
});

test("macSource true only when online playing and airplay", () => {
  const air = { source: "airplay", status: "playing" };
  const state = parseMusicState(stateDoc());
  assert.equal(macSource(air, state), true);
  assert.equal(macSource({ source: "bluetooth", status: "playing" }, state), false);
  assert.equal(macSource(air, parseMusicState(stateDoc({ playing: false }))), false);
  assert.equal(macSource(air, parseMusicState(stateDoc({ online: false }))), false);
  assert.equal(macSource(null, state), false);
  assert.equal(macSource(air, null), false);
});

test("needsConfirm false when the Mac is the source", () => {
  const state = parseMusicState(stateDoc());
  assert.equal(needsConfirm({ source: "airplay", status: "playing" }, state), false);
  assert.equal(needsConfirm({ source: "airplay", status: "playing" }, parseMusicState(stateDoc({ online: false }))), true);
  assert.equal(needsConfirm({ source: "bluetooth", status: "playing" }, state), true);
  assert.equal(needsConfirm({ source: "bluetooth", status: "paused" }, state), false);
  assert.equal(needsConfirm(null, state), false);
  assert.equal(confirmText, "A phone is playing. Play from the Mac instead?");
});

test("playBody carries track and shuffle only when set", () => {
  assert.deepEqual(playBody("album", "A1B2C3D4E5F60718", {}), { action: "play", kind: "album", id: "A1B2C3D4E5F60718" });
  assert.deepEqual(playBody("playlist", "FFFFFFFFFFFFFFF1", { track: "0000000000000010", shuffle: true }),
    { action: "play", kind: "playlist", id: "FFFFFFFFFFFFFFF1", track: "0000000000000010", shuffle: true });
  assert.deepEqual(playBody("album", "A1B2C3D4E5F60718", { shuffle: false }),
    { action: "play", kind: "album", id: "A1B2C3D4E5F60718", shuffle: false });
  assert.deepEqual(queueBody("album", "A1B2C3D4E5F60718"), { action: "play_next", kind: "album", id: "A1B2C3D4E5F60718" });
});

test("controlBody builds the transport commands", () => {
  assert.deepEqual(controlBody("pause"), { action: "pause" });
  assert.deepEqual(controlBody("clear_queue"), { action: "clear_queue" });
  assert.deepEqual(controlBody("shuffle", true), { action: "shuffle", on: true });
  assert.deepEqual(controlBody("repeat", "all"), { action: "repeat", mode: "all" });
  assert.equal(controlBody("repeat", "sideways"), null);
  assert.equal(controlBody("explode"), null);
});

test("errorLine uses the hub sentence and never shows the code", () => {
  const line = errorLine(409, JSON.stringify({ error: "That is no longer in the library.", code: "not_found" }));
  assert.equal(line, "That is no longer in the library.");
  assert.equal(errorLine(503, { error: "The Mac is not responding.", code: "helper_offline" }), "The Mac is not responding.");
  assert.equal(errorLine(500, "<html>"), "The Mac did not answer. Try again.");
  assert.equal(errorLine(500, { code: "mac_busy" }), "The Mac did not answer. Try again.");
  assert.ok(!errorLine(409, { error: "", code: "not_found" }).includes("not_found"));
});

test("unreachableLine shows only when the Mac cannot be reached", () => {
  const text = "The Mac is not responding.";
  assert.equal(unreachableLine(false, null), text);
  assert.equal(unreachableLine(true, parseMusicState(stateDoc({ online: false }))), text);
  assert.equal(unreachableLine(true, parseMusicState(stateDoc())), null);
  assert.equal(unreachableLine(true, null), null);
});

test("roomsOffNotice null when any room is on", () => {
  const off = [{ id: "r1", on: false, reachable: true }, { id: "r2", on: false, reachable: true }];
  assert.deepEqual(roomsOffNotice(off, "r2"), { turnOn: "r2", line: "Everything was off, so the living room is on." });
  assert.equal(roomsOffNotice([{ id: "r1", on: true, reachable: true }, off[1]], "r2"), null);
  assert.equal(roomsOffNotice(off, "missing"), null);
  assert.equal(roomsOffNotice([], "r2"), null);
  assert.equal(roomsOffNotice(null, "r2"), null);
});

test("roomsOffNotice skips unreachable rooms", () => {
  const down = { id: "r2", on: false, reachable: false };
  assert.equal(roomsOffNotice([{ id: "r1", on: false, reachable: true }, down], "r2"), null);
  const stale = { id: "r1", on: true, reachable: false };
  const living = { id: "r2", on: false, reachable: true };
  assert.deepEqual(roomsOffNotice([stale, living], "r2"), { turnOn: "r2", line: "Everything was off, so the living room is on." });
});

test("playNextHint only while repeat is not off", () => {
  assert.equal(playNextHint("off"), null);
  assert.equal(playNextHint("all"), "Turn off repeat and this will play next.");
  assert.equal(playNextHint("one"), "Turn off repeat and this will play next.");
});

test("searchDebounceMs and musicVisible", () => {
  assert.equal(searchDebounceMs, 250);
  assert.equal(musicVisible({ indexed: true }), true);
  assert.equal(musicVisible({ indexed: false }), false);
  assert.equal(musicVisible(null), false);
  assert.equal(musicVisible({}), false);
});

test("parseArtist reads the name and albums, and drops bad rows", () => {
  const out = parseArtist(JSON.stringify({ name: "Test Artist", albums: [{ id: "0123456789ABCDEF", title: "One" }, { id: "bad" }] }));
  assert.equal(out.name, "Test Artist");
  assert.deepEqual(out.albums.map((a) => a.id), ["0123456789ABCDEF"]);
  assert.equal(parseArtist("[]"), null);
  assert.equal(parseArtist("nope"), null);
});

test("macSource treats a document older than 90 s as no Mac source when given the clock", () => {
  const state = parseMusicState(stateDoc());
  const air = { source: "airplay", status: "playing" };
  const at = Date.parse("2026-12-04T10:00:00Z");
  assert.equal(macSource(air, state, at + 60000), true);
  assert.equal(macSource(air, state, at + 90000), true);
  assert.equal(macSource(air, state, at + 91000), false);
  assert.equal(needsConfirm(air, state, at + 91000), true);
  assert.equal(needsConfirm(air, state, at + 5000), false);
  // No clock, or no updated_at, is not stale.
  assert.equal(macSource(air, state), true);
  assert.equal(macSource(air, parseMusicState(stateDoc({ updated_at: null })), at + 999999), true);
});
