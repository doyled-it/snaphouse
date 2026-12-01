// Tests for the per-frame art model: what each frame rotates and how often, the
// chips and write plan for one frame, and the Gallery home labels.
import { test } from "node:test";
import assert from "node:assert/strict";

import {
  effectiveArt,
  folderRotatingFrames,
  rotatingLabel,
  folderChips,
  seedFor,
  writePlan,
  intervalSegments,
  nowView,
  frameArtError,
  runPlan,
  minutesLabel,
} from "../../roles/room_picker/files/site/frame-art-model.js";
import { parseArtControl, parseArtIndex } from "../../roles/room_picker/files/site/rooms-model.js";

const control = parseArtControl({
  settings: { rotate_minutes: 60, folders_enabled: ["Landscapes", "Abstract"] },
  frames: {
    office: { rotate_minutes: 30, folders_enabled: ["Abstract", "Posters"] },
    "bad id!": { rotate_minutes: 30, folders_enabled: [] },
    broken: "nope",
  },
});

const index = parseArtIndex({
  folders: [
    { name: "Landscapes", count: 48, enabled: true, frames: { office: false } },
    { name: "Abstract", count: 31, enabled: true, frames: { office: true } },
    { name: "Posters", count: 17, enabled: false, frames: { office: true } },
    { name: "ente-1", title: "Trips", count: 9, enabled: false, source: "ente", frames: {} },
  ],
  pieces: [],
});

test("parseArtControl keeps valid frame entries and drops bad ones", () => {
  assert.deepEqual(Object.keys(control.frames), ["office"]);
  assert.equal(control.frames.office.rotateMinutes, 30);
  assert.deepEqual(control.frames.office.foldersEnabled, ["Abstract", "Posters"]);
});

test("a document with no frames key parses to an empty map", () => {
  assert.deepEqual(parseArtControl({ settings: { rotate_minutes: 60, folders_enabled: [] } }).frames, {});
  assert.deepEqual(parseArtControl(null).frames, {});
});

test("an entry with a bad interval falls back to the shared one", () => {
  const c = parseArtControl({
    settings: { rotate_minutes: 120, folders_enabled: ["A"] },
    frames: { office: { rotate_minutes: 7, folders_enabled: ["B"] } },
  });
  assert.equal(c.frames.office.rotateMinutes, 120);
});

test("parseArtIndex reads folders[].frames booleans only", () => {
  assert.deepEqual(index.folders[0].frames, { office: false });
  const odd = parseArtIndex({ folders: [{ name: "X", count: 1, enabled: true, frames: { office: "yes", "Bad": true, hall: true } }] });
  assert.deepEqual(odd.folders[0].frames, { hall: true });
});

test("effectiveArt uses the frame's own entry, else the shared values", () => {
  assert.deepEqual(effectiveArt(control, "office"), {
    rotateMinutes: 30,
    foldersEnabled: ["Abstract", "Posters"],
    own: true,
  });
  assert.deepEqual(effectiveArt(control, "bedroom"), {
    rotateMinutes: 60,
    foldersEnabled: ["Landscapes", "Abstract"],
    own: false,
  });
  assert.equal(effectiveArt(null, "office").rotateMinutes, 60);
});

test("an old hub document with no frames shows shared values for every frame", () => {
  const old = parseArtControl({ settings: { rotate_minutes: 180, folders_enabled: ["A"] } });
  assert.deepEqual(effectiveArt(old, "office"), { rotateMinutes: 180, foldersEnabled: ["A"], own: false });
});

test("folderRotatingFrames reads folders[].frames, a missing frame follows the shared switch", () => {
  const ids = ["bedroom", "office"];
  assert.deepEqual(folderRotatingFrames(index.folders[0], ids), ["bedroom"]);
  assert.deepEqual(folderRotatingFrames(index.folders[1], ids), ["bedroom", "office"]);
  assert.deepEqual(folderRotatingFrames(index.folders[2], ids), ["office"]);
  assert.deepEqual(folderRotatingFrames(index.folders[3], ids), []);
});

test("rotatingLabel names the frames in words", () => {
  assert.equal(rotatingLabel([]), "Not rotating on any frame");
  assert.equal(rotatingLabel(["Office"]), "Rotating on Office");
  assert.equal(rotatingLabel(["Bedroom", "Office"]), "Rotating on Bedroom and Office");
  assert.equal(rotatingLabel(["A", "B", "C"]), "Rotating on A, B and C");
});

test("folderChips marks each folder on or off for one frame and keeps Ente", () => {
  const chips = folderChips(index, control, "office");
  assert.deepEqual(chips.map((c) => [c.name, c.on]), [
    ["Landscapes", false],
    ["Abstract", true],
    ["Posters", true],
    ["ente-1", false],
  ]);
  assert.equal(chips[3].label, "Trips");
  assert.equal(chips[0].count, 48);
});

test("seedFor holds the interval and one switch per folder", () => {
  assert.deepEqual(seedFor(index, control, "office"), {
    rotate_minutes: 30,
    "folder:Landscapes": false,
    "folder:Abstract": true,
    "folder:Posters": true,
    "folder:ente-1": false,
  });
});

test("writePlan sends only changed keys, each with the frame", () => {
  const written = seedFor(index, control, "office");
  const plan = writePlan(written, { ...written, rotate_minutes: 60, "folder:Landscapes": true }, "office", false);
  assert.deepEqual(plan, [
    { key: "rotate_minutes", path: "/api/art/settings", body: { frame: "office", rotate_minutes: 60 } },
    { key: "folder:Landscapes", path: "/api/art/folder/enable", body: { frame: "office", name: "Landscapes", enabled: true } },
  ]);
  assert.deepEqual(writePlan(written, written, "office", false), []);
});

test("writePlan on the old contract writes the shared settings without a frame", () => {
  const plan = writePlan({ rotate_minutes: 60, "folder:A": false }, { rotate_minutes: 30, "folder:A": true }, "nightstand", true);
  assert.deepEqual(plan, [
    { key: "rotate_minutes", path: "/api/art/settings", body: { rotate_minutes: 30 } },
    { key: "folder:A", path: "/api/art/folder/enable", body: { name: "A", enabled: true } },
  ]);
});

test("writePlan ignores keys it does not know", () => {
  assert.deepEqual(writePlan({}, { other: 1 }, "office", false), []);
});

test("intervalSegments lists every allowed interval and marks the current one", () => {
  const segs = intervalSegments(60);
  assert.deepEqual(segs.map((s) => s.label), ["15 min", "30 min", "1 h", "2 h", "3 h", "6 h", "12 h", "24 h"]);
  assert.deepEqual(segs.filter((s) => s.on).map((s) => s.minutes), [60]);
});

test("minutesLabel reads in plain words", () => {
  assert.equal(minutesLabel(1), "1 min");
  assert.equal(minutesLabel(22), "22 min");
  assert.equal(minutesLabel(60), "1 h");
  assert.equal(minutesLabel(85), "1 h 25 min");
});

const NOW = Date.parse("2026-11-30T12:00:00Z");

test("nowView names the title, folder and when it changes", () => {
  const view = nowView({
    isArt: true,
    caption: "",
    current: { title: "Fog over the ridge", id: "Landscapes/fog.jpg" },
    rotateMinutes: 30,
    updatedAt: "2026-11-30T11:52:00Z",
    nowMs: NOW,
  });
  assert.equal(view.title, "Fog over the ridge");
  assert.equal(view.sub, "Landscapes, changes in 22 min");
});

test("nowView drops the countdown when it is unknown or past due", () => {
  const base = { isArt: true, caption: "", current: { title: "T", id: "F/x.jpg" }, rotateMinutes: 30, nowMs: NOW };
  assert.equal(nowView({ ...base, updatedAt: null }).sub, "F");
  assert.equal(nowView({ ...base, updatedAt: "2026-11-30T10:00:00Z" }).sub, "F");
  assert.equal(nowView({ ...base, updatedAt: "garbage" }).sub, "F");
});

test("nowView without a history entry or another screen shows the caption", () => {
  assert.deepEqual(nowView({ isArt: true, caption: "", current: null, rotateMinutes: 30, updatedAt: null, nowMs: NOW }), {
    title: "",
    sub: "",
  });
  const other = nowView({
    isArt: false,
    caption: "Showing the weather. Art resumes shortly.",
    current: { title: "T", id: "F/x.jpg" },
    rotateMinutes: 30,
    updatedAt: null,
    nowMs: NOW,
  });
  assert.deepEqual(other, { title: "", sub: "Showing the weather. Art resumes shortly." });
});

test("frameArtError re-reads the library only for a folder switch 404", () => {
  const folder = { path: "/api/art/folder/enable" };
  const settings = { path: "/api/art/settings" };
  assert.deepEqual(frameArtError({ ok: false, status: 404, error: "That folder does not exist." }, folder), {
    message: "That folder does not exist.",
    reread: true,
  });
  assert.deepEqual(frameArtError({ ok: false, status: 404, error: "Unknown frame." }, settings), {
    message: "Unknown frame.",
    reread: false,
  });
  assert.deepEqual(frameArtError({ ok: false, status: 400, error: "Bad value." }, folder), { message: "Bad value.", reread: false });
  assert.deepEqual(frameArtError({ ok: false, error: "Could not reach the art service." }, folder), {
    message: "Could not reach the art service.",
    reread: false,
  });
});

test("a folder switch 404 for an unknown frame is not a removed folder: its own sentence, frames re-read", () => {
  const folder = { path: "/api/art/folder/enable" };
  const out = frameArtError({ ok: false, status: 404, error: "There is no frame with that id." }, folder);
  assert.deepEqual(out, { message: "That frame is not set up any more. Reload the page.", reread: false });
});

test("runPlan: an unknown frame on a folder switch stops the run and re-reads the frames, not the library", async () => {
  const out = await runPlan({}, { "folder:A": true }, "gone", false, async () => ({ ok: false, status: 404, error: "There is no frame with that id." }));
  assert.equal(out.failed, "That frame is not set up any more. Reload the page.");
  assert.equal(out.rereadLibrary, false);
  assert.equal(out.rereadFrames, true);
});

test("parseArtControl says whether the hub knows per-frame settings", () => {
  assert.equal(parseArtControl({ settings: { rotate_minutes: 60, folders_enabled: [] }, frames: {} }).perFrame, true);
  assert.equal(parseArtControl({ settings: { rotate_minutes: 60, folders_enabled: [] } }).perFrame, false);
  assert.equal(parseArtControl(null).perFrame, false);
});

const PLAN_WRITTEN = { rotate_minutes: 60, "folder:A": false, "folder:B": false, "folder:C": false };
const PLAN_NEXT = { rotate_minutes: 30, "folder:A": true, "folder:B": true, "folder:C": true };

test("runPlan writes every changed key and folds each one into the written map", async () => {
  const sent = [];
  const out = await runPlan(PLAN_WRITTEN, PLAN_NEXT, "office", false, async (path, body) => {
    sent.push([path, body]);
    return { ok: true };
  });
  assert.equal(sent.length, 4);
  assert.deepEqual(out.written, PLAN_NEXT);
  assert.equal(out.failed, null);
  assert.deepEqual(writePlan(out.written, PLAN_NEXT, "office", false), []);
});

test("runPlan drops a folder that is gone, keeps going, and asks for a re-read", async () => {
  const out = await runPlan(PLAN_WRITTEN, PLAN_NEXT, "office", false, async (path, body) =>
    body.name === "B" ? { ok: false, status: 404, error: "That folder does not exist." } : { ok: true }
  );
  assert.deepEqual(out.written, PLAN_NEXT);
  assert.equal(out.rereadLibrary, true);
  assert.equal(out.refused, "That folder does not exist.");
  assert.equal(out.failed, null);
});

test("runPlan stops at a failure and a retry sends only what is left", async () => {
  let calls = 0;
  const out = await runPlan(PLAN_WRITTEN, PLAN_NEXT, "office", false, async () => {
    calls += 1;
    return calls === 3 ? { ok: false, status: 503, error: "Try again." } : { ok: true };
  });
  assert.equal(out.failed, "Try again.");
  assert.deepEqual(out.written, { ...PLAN_WRITTEN, rotate_minutes: 30, "folder:A": true });
  const rest = writePlan(out.written, PLAN_NEXT, "office", false);
  assert.deepEqual(rest.map((step) => step.key), ["folder:B", "folder:C"]);
});

test("runPlan on an unknown frame is a failure, not a dropped key", async () => {
  const out = await runPlan(PLAN_WRITTEN, PLAN_NEXT, "gone", false, async () => ({ ok: false, status: 404, error: "Unknown frame." }));
  assert.equal(out.failed, "Unknown frame.");
  assert.equal(out.rereadFrames, true);
  assert.deepEqual(out.written, PLAN_WRITTEN);
});
