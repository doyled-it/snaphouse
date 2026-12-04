// The Mac controls and the guarded Play path, with every dependency injected.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createMusicFlows, livingRoomIdOf } from "../../roles/room_picker/files/site/music-flows.js";
import { confirmText } from "../../roles/room_picker/files/site/music-model.js";

const ID = "0123456789ABCDEF";
const air = { title: "T", source: "airplay", status: "playing" };
const bt = { title: "T", source: "bluetooth", status: "playing" };
const mac = (over = {}) => ({ online: true, playing: true, paused: false, shuffle: false, repeat: "off", upNext: [], ...over });
const reply = (status, body = {}) => ({ status, text: JSON.stringify(body) });

function rig(over = {}) {
  const log = { posts: [], power: [], confirm: [], notice: [], error: [], macError: [], timers: [] };
  const env = {
    now: bt,
    music: null,
    rooms: [{ id: "living", on: true, reachable: true, volume: 30 }],
    living: "living",
    replies: [],
    ...over,
  };
  const flows = createMusicFlows({
    post: async (path, body) => {
      log.posts.push([path, body]);
      return env.replies.length ? env.replies.shift() : reply(200);
    },
    nowTrack: () => env.now,
    music: () => env.music,
    rooms: () => env.rooms,
    livingRoomId: () => env.living,
    setRoomPower: (id, on) => log.power.push([id, on]),
    ui: {
      confirm: (t) => log.confirm.push(t),
      notice: (t) => log.notice.push(t),
      error: (t) => log.error.push(t),
      macError: (t) => log.macError.push(t),
    },
    timers: { setTimeout: (fn, ms) => (log.timers.push([fn, ms]), log.timers.length), clearTimeout: () => {} },
    afterSend: () => {},
  });
  return { flows, log, env };
}
const playBody = { action: "play", kind: "album", id: ID };

test("phone playing asks before sending and cancel sends nothing", async () => {
  const { flows, log } = rig();
  assert.equal(await flows.play(playBody), null);
  assert.deepEqual(log.confirm, [confirmText]);
  assert.equal(log.posts.length, 0);
  flows.cancel();
  assert.equal(log.posts.length, 0);
  assert.equal(log.confirm.at(-1), null);
  // Confirming sends the held body once.
  await flows.play(playBody);
  await flows.confirm();
  await flows.confirm();
  assert.deepEqual(log.posts, [["/api/music/command", playBody]]);
});

test("rooms off turns the living room on once then plays", async () => {
  const { flows, log } = rig({ now: null, rooms: [{ id: "living", on: false, reachable: true }, { id: "office", on: false, reachable: true }] });
  await flows.play(playBody);
  assert.deepEqual(log.power, [["living", true]]);
  assert.equal(log.posts.length, 1);
  assert.deepEqual(log.notice, ["Everything was off, so the living room is on."]);
  assert.equal(log.timers.at(-1)[1], 6000);
  log.timers.at(-1)[0]();
  assert.equal(log.notice.at(-1), null);
});

test("no living room id means no power change and no notice", async () => {
  const { flows, log } = rig({ now: null, living: null, rooms: [{ id: "living", on: false, reachable: true }] });
  await flows.play(playBody);
  assert.equal(log.power.length, 0);
  assert.equal(log.notice.length, 0);
  assert.equal(log.posts.length, 1);
});

test("a second tap while a command is in flight is ignored", async () => {
  const { flows, log } = rig({ now: null });
  const first = flows.play(playBody);
  const second = await flows.play(playBody);
  await first;
  assert.equal(second, null);
  assert.equal(log.posts.length, 1);
});

test("a 503 shows \"The Mac is not responding.\" and leaves controls usable", async () => {
  const { flows, log } = rig({ now: air, music: mac(), replies: [reply(503, { error: "The Mac is not responding.", code: "helper_down" })] });
  await flows.control("next");
  assert.equal(log.macError.at(-1), "The Mac is not responding.");
  await flows.control("next");
  assert.equal(log.posts.length, 2);
  assert.equal(log.macError.at(-1), "");
});

test("a superseded 409 is ignored silently", async () => {
  const { flows, log } = rig({ now: air, music: mac(), replies: [reply(409, { error: "Another command came first.", code: "superseded" })] });
  await flows.control("pause");
  assert.deepEqual(log.macError, []);
});

test("shuffle and repeat send the next value", async () => {
  const { flows, log } = rig({ now: air, music: mac({ shuffle: true, repeat: "all" }) });
  await flows.control("shuffle", false);
  await flows.control("repeat", "one");
  assert.deepEqual(log.posts.map((p) => p[1]), [{ action: "shuffle", on: false }, { action: "repeat", mode: "one" }]);
});

test("play next shows the repeat hint and still sends", async () => {
  const { flows, log } = rig({ music: mac({ repeat: "all" }) });
  await flows.playNext({ action: "play_next", kind: "album", id: ID });
  assert.equal(log.posts.length, 1);
  assert.deepEqual(log.notice, ["Turn off repeat and this will play next."]);
  const quiet = rig({ music: mac() });
  await quiet.flows.playNext({ action: "play_next", kind: "album", id: ID });
  assert.equal(quiet.log.notice.length, 0);
});

test("the living room is the rooms.json entry flagged hub, else null", () => {
  assert.equal(livingRoomIdOf([{ id: "a" }, { id: "living", hub: true }, { id: "b" }]), "living");
  assert.equal(livingRoomIdOf([{ id: "a" }, { id: "b", hub: "yes" }]), null);
  assert.equal(livingRoomIdOf(undefined), null);
});
