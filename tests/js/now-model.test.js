import { test } from "node:test";
import assert from "node:assert/strict";
import {
  AMBIENT_PAUSE_MS,
  ROOMS_RETURN_MS,
  ambientWanted,
  nowView,
  pausedClock,
  returnDue,
  roomsButtonLabel,
  trackKey,
} from "../../roles/room_picker/files/site/now-model.js";

const bt = (over = {}) => ({ title: "Song", artist: "Band", album: "LP", source: "bluetooth", status: "playing", controllable: true, artUrl: "/cover/a.jpg", duration: 200, ...over });
const air = (over = {}) => ({ title: "Tune", artist: "Duo", album: null, source: "airplay", status: "playing", controllable: false, artUrl: null, duration: null, ...over });

test("constants match the spec", () => {
  assert.equal(AMBIENT_PAUSE_MS, 300000);
  assert.equal(ROOMS_RETURN_MS, 30000);
});

test("trackKey identifies title, artist and album", () => {
  assert.equal(trackKey(null), null);
  assert.notEqual(trackKey(bt()), trackKey(bt({ title: "Other" })));
  assert.equal(trackKey(bt({ status: "paused" })), trackKey(bt()));
});

test("pausedClock starts when a track is first seen paused and keeps that moment", () => {
  let c = pausedClock(null, bt(), 1000);
  assert.equal(c.since, null);
  c = pausedClock(c, bt({ status: "paused" }), 2000);
  assert.equal(c.since, 2000);
  c = pausedClock(c, bt({ status: "paused" }), 9000);
  assert.equal(c.since, 2000);
});

test("pausedClock resets on play, on a different track and on no track", () => {
  let c = pausedClock(null, bt({ status: "paused" }), 100);
  assert.equal(pausedClock(c, bt(), 200).since, null);
  assert.equal(pausedClock(c, bt({ title: "B", status: "paused" }), 300).since, 300);
  assert.deepEqual(pausedClock(c, null, 400), { key: null, since: null });
});

test("ambientWanted: playing, or paused under 5 minutes on the device's own clock", () => {
  assert.equal(ambientWanted(null, { since: null }, 0), false);
  assert.equal(ambientWanted(bt(), { since: null }, 5), true);
  const p = bt({ status: "paused" });
  assert.equal(ambientWanted(p, { since: 1000 }, 1000 + 299999), true);
  assert.equal(ambientWanted(p, { since: 1000 }, 1000 + 300000), false);
  assert.equal(ambientWanted(p, { since: null }, 5), true);
});

test("ambientWanted counts a held track the same way", () => {
  const held = bt({ status: "paused", held: true });
  assert.equal(ambientWanted(held, { since: 0 }, 299999), true);
  assert.equal(ambientWanted(held, { since: 0 }, 300000), false);
});

test("nowView for a playing Bluetooth track", () => {
  const v = nowView(bt(), { phoneName: "Pixel" });
  assert.equal(v.mode, "track");
  assert.equal(v.title, "Song");
  assert.equal(v.artist, "Band");
  assert.equal(v.paused, false);
  assert.equal(v.pausedLine, "");
  assert.equal(v.transport, "buttons");
  assert.equal(v.playing, true);
  assert.equal(v.art, "/cover/a.jpg");
});

test("nowView paused names the phone, or just Paused", () => {
  assert.equal(nowView(bt({ status: "paused" }), { phoneName: "Pixel" }).pausedLine, "Paused on Pixel");
  assert.equal(nowView(bt({ status: "paused" }), { phoneName: null }).pausedLine, "Paused");
  assert.equal(nowView(bt({ status: "paused" }), { phoneName: "" }).pausedLine, "Paused");
  assert.equal(nowView(bt({ status: "paused" }), {}).playing, false);
});

test("nowView transport: AirPlay says control from the phone, no player shows none", () => {
  const a = nowView(air(), {});
  assert.equal(a.transport, "airplay");
  assert.equal(a.airplayText, "Control from the phone");
  assert.equal(nowView(air({ status: "paused" }), {}).transport, "airplay");
  assert.equal(nowView(bt({ controllable: false, status: "paused" }), {}).transport, "none");
});

test("nowView copes with a title-only track", () => {
  const v = nowView({ title: "Radio", source: "bluetooth", status: "playing", controllable: true }, {});
  assert.equal(v.artist, "");
  assert.equal(v.art, null);
});

test("nowView with no track, and with the speaker banner", () => {
  assert.equal(nowView(null, {}).mode, "none");
  const b = nowView(bt(), { speakersDown: true });
  assert.equal(b.mode, "none");
});

test("roomsButtonLabel names the rooms that are on", () => {
  const rooms = [
    { label: "Office", on: true, reachable: true },
    { label: "Bedroom", on: true, reachable: true },
    { label: "Kitchen", on: false, reachable: true },
    { label: "Den", on: true, reachable: false },
  ];
  assert.equal(roomsButtonLabel(rooms), "Office, Bedroom");
  assert.equal(roomsButtonLabel([{ label: "Kitchen", on: false, reachable: true }]), "All rooms off");
  assert.equal(roomsButtonLabel([]), "All rooms off");
});

test("returnDue after 30 s without a touch", () => {
  assert.equal(returnDue(1000, 1000 + 29999), false);
  assert.equal(returnDue(1000, 1000 + 30000), true);
});

import { nextMusicView } from "../../roles/room_picker/files/site/now-model.js";

const ctx = (over = {}) => ({ hasTrack: true, hadTrack: true, justEntered: false, lastTouchMs: 0, nowMs: 1000, ...over });

test("nextMusicView: no track is the Rooms view", () => {
  assert.equal(nextMusicView("now", ctx({ hasTrack: false })), "rooms");
});

test("nextMusicView: a new track, or entering Music, lands on Now playing", () => {
  assert.equal(nextMusicView("rooms", ctx({ hadTrack: false })), "now");
  assert.equal(nextMusicView("rooms", ctx({ justEntered: true })), "now");
});

test("nextMusicView: Rooms returns to Now playing after 30 s without a touch", () => {
  assert.equal(nextMusicView("rooms", ctx({ nowMs: 29999 })), "rooms");
  assert.equal(nextMusicView("rooms", ctx({ nowMs: 30000 })), "now");
  assert.equal(nextMusicView("now", ctx({ nowMs: 99999 })), "now");
});

// ---- progress glide -------------------------------------------------------

import { GLIDE_JUMP_S, progressGlide } from "../../roles/room_picker/files/site/now-model.js";

test("progressGlide: the first reading has nothing to glide from", () => {
  const r = progressGlide(null, "a", 10);
  assert.equal(r.glide, false);
  assert.deepEqual(r.mem, { key: "a", elapsed: 10 });
});

test("progressGlide: the next second of the same track glides", () => {
  assert.equal(progressGlide({ key: "a", elapsed: 10 }, "a", 11).glide, true);
  assert.equal(progressGlide({ key: "a", elapsed: 10 }, "a", 10).glide, true);
});

test("progressGlide: a new track resets without a transition", () => {
  assert.equal(progressGlide({ key: "a", elapsed: 200 }, "b", 1).glide, false);
});

test("progressGlide: a position that goes backwards resets", () => {
  assert.equal(progressGlide({ key: "a", elapsed: 50 }, "a", 12).glide, false);
});

test("progressGlide: a jump forward of more than a few seconds resets", () => {
  assert.equal(progressGlide({ key: "a", elapsed: 10 }, "a", 10 + GLIDE_JUMP_S).glide, true);
  assert.equal(progressGlide({ key: "a", elapsed: 10 }, "a", 10 + GLIDE_JUMP_S + 1).glide, false);
});

test("progressGlide: no track clears the memory", () => {
  const r = progressGlide({ key: "a", elapsed: 10 }, null, 0);
  assert.equal(r.glide, false);
  assert.equal(r.mem, null);
});

// --- The Mac as the source (P3) ---------------------------------------------

const mac = (over = {}) => ({
  online: true, updatedAt: null, playing: true, paused: false, shuffle: false, repeat: "off",
  track: null, context: null, upNext: [], ...over,
});

test("mac transport replaces the airplay line only when macSource", async () => {
  const { nextRepeat } = await import("../../roles/room_picker/files/site/now-model.js");
  assert.equal(typeof nextRepeat, "function");
  const withMac = nowView(air(), { music: mac({ shuffle: true, repeat: "all" }) });
  assert.equal(withMac.transport, "mac");
  assert.equal(withMac.airplayText, "");
  assert.equal(withMac.shuffle, true);
  assert.equal(withMac.repeat, "all");
  // AirPlay with no Mac source is unchanged.
  for (const music of [null, mac({ online: false }), mac({ playing: false })]) {
    const plain = nowView(air(), { music });
    assert.equal(plain.transport, "airplay");
    assert.equal(plain.airplayText, "Control from the phone");
  }
  // Bluetooth is never the Mac.
  assert.equal(nowView(bt(), { music: mac() }).transport, "buttons");
});

test("repeat button cycles off all one off", async () => {
  const { nextRepeat } = await import("../../roles/room_picker/files/site/now-model.js");
  assert.equal(nextRepeat("off"), "all");
  assert.equal(nextRepeat("all"), "one");
  assert.equal(nextRepeat("one"), "off");
  assert.equal(nextRepeat("junk"), "all");
});

test("up next line hidden when the queue is empty", () => {
  assert.equal(nowView(air(), { music: mac({ upNext: [] }) }).upNext, "");
  const view = nowView(air(), { music: mac({ upNext: [{ kind: "album", id: "0123456789ABCDEF", label: "Invented Album" }, { kind: "album", id: "FEDCBA9876543210", label: "Later" }] }) });
  assert.equal(view.upNext, "Invented Album");
});

test("nowView drops the mac transport when the document is stale", () => {
  const fresh = "2026-12-04T10:00:00Z";
  const at = Date.parse(fresh);
  assert.equal(nowView(air(), { music: mac({ updatedAt: fresh }), nowMs: at + 10000 }).transport, "mac");
  assert.equal(nowView(air(), { music: mac({ updatedAt: fresh }), nowMs: at + 120000 }).transport, "airplay");
});
