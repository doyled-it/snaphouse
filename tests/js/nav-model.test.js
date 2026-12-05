import { test } from "node:test";
import assert from "node:assert/strict";
import { resolveScreen, visibleTabs, TAB_LABELS, musicHash, musicView } from "../../roles/room_picker/files/site/nav-model.js";

const none = { frame: false, climate: false };
const withFrame = { frame: true, climate: false };

test("#art aliases to gallery", () => {
  assert.deepEqual(resolveScreen("#art", none), { screen: "gallery", hash: "#gallery" });
});
test("#art/x aliases to gallery", () => {
  assert.equal(resolveScreen("#art/x", none).screen, "gallery");
});
test("hidden climate falls back to listen", () => {
  assert.deepEqual(resolveScreen("#climate", none), { screen: "listen", hash: "#listen" });
});
test("hidden frame falls back to listen", () => {
  assert.equal(resolveScreen("#frame", none).screen, "listen");
  assert.equal(resolveScreen("#frame/office", none).screen, "listen");
});
test("frame id hash is kept when frame is visible", () => {
  assert.deepEqual(resolveScreen("#frame/office", withFrame), { screen: "frame", hash: "#frame/office" });
});
test("empty and unknown hashes give listen", () => {
  assert.deepEqual(resolveScreen("", none), { screen: "listen", hash: "#listen" });
  assert.deepEqual(resolveScreen("#bogus", none), { screen: "listen", hash: "#listen" });
});
test("visible tabs in bar order", () => {
  assert.deepEqual(visibleTabs(none), ["listen", "gallery", "settings"]);
  assert.deepEqual(visibleTabs(withFrame), ["listen", "frame", "gallery", "settings"]);
  assert.deepEqual(visibleTabs({ frame: true, climate: true }), ["listen", "frame", "gallery", "climate", "settings"]);
});
test("every tab has a label", () => {
  assert.deepEqual(TAB_LABELS, { listen: "Listen", frame: "Frame", gallery: "Gallery", climate: "Climate", garage: "Garage", litter: "Litter", settings: "Settings" });
});
test("climate resolves to itself once it is visible", () => {
  assert.deepEqual(resolveScreen("#climate", { frame: false, climate: true }), { screen: "climate", hash: "#climate" });
});

import { frameTabVisible } from "../../roles/room_picker/files/site/nav-model.js";

test("frame tab shows until the first probe finishes", () => {
  assert.equal(frameTabVisible(null, {}, false), true);
});
test("frame tab shows when the control document lists frames", () => {
  assert.equal(frameTabVisible({ available: true, legacy: false, frames: { office: {} } }, {}, true), true);
});
test("frame tab shows when a legacy mirror answers", () => {
  const legacy = { available: false, legacy: true, frames: { nightstand: {} } };
  assert.equal(frameTabVisible(legacy, { nightstand: { screen: "art" } }, true), true);
});
test("frame tab hides when nothing lists a frame and no mirror answers", () => {
  const legacy = { available: false, legacy: true, frames: { nightstand: {} } };
  assert.equal(frameTabVisible(legacy, { nightstand: null }, true), false);
  assert.equal(frameTabVisible(null, {}, true), false);
});

test("#gallery/<id> keeps the piece, and #art/<id> aliases to it", () => {
  assert.deepEqual(resolveScreen("#gallery/Trip%2Fa.jpg", none), { screen: "gallery", hash: "#gallery/Trip%2Fa.jpg" });
  assert.deepEqual(resolveScreen("#art/a.jpg", none), { screen: "gallery", hash: "#gallery/a.jpg" });
  assert.deepEqual(resolveScreen("#gallery/", none), { screen: "gallery", hash: "#gallery" });
});

import { climateTabVisible, garageTabVisible, litterTabVisible } from "../../roles/room_picker/files/site/nav-model.js";

test("climate tab shows until the first read finishes", () => {
  assert.equal(climateTabVisible(null, false), true);
});
test("climate tab shows when homebody.json parsed", () => {
  assert.equal(climateTabVisible({ enabled: true }, true), true);
});
test("climate tab hides when homebody.json is missing or malformed", () => {
  assert.equal(climateTabVisible(null, true), false);
  assert.equal(climateTabVisible(undefined, true), false);
});

test("six tabs in bar order when everything is visible", () => {
  assert.deepEqual(visibleTabs({ frame: true, climate: true, garage: true }), [
    "listen", "frame", "gallery", "climate", "garage", "settings",
  ]);
  assert.deepEqual(visibleTabs({ frame: true, climate: true, garage: true, litter: true }), [
    "listen", "frame", "gallery", "climate", "garage", "litter", "settings",
  ]);
});
test("litter is hidden unless visible.litter is true, and falls back to listen", () => {
  assert.equal(visibleTabs({ litter: false }).includes("litter"), false);
  assert.deepEqual(resolveScreen("#litter", none), { screen: "listen", hash: "#listen" });
  assert.deepEqual(resolveScreen("#litter", { litter: true }), { screen: "litter", hash: "#litter" });
});
test("litter tab shows until the first read, then follows the litter block", () => {
  assert.equal(litterTabVisible(null, false), true);
  assert.equal(litterTabVisible({ signedIn: false }, true), true);
  assert.equal(litterTabVisible(null, true), false);
});
test("garage is hidden unless visible.garage is true", () => {
  assert.deepEqual(visibleTabs({ frame: false, climate: true }), ["listen", "gallery", "climate", "settings"]);
  assert.equal(visibleTabs({ garage: false }).includes("garage"), false);
});
test("hidden garage falls back to listen", () => {
  assert.deepEqual(resolveScreen("#garage", none), { screen: "listen", hash: "#listen" });
});
test("garage resolves to itself once it is visible", () => {
  assert.deepEqual(resolveScreen("#garage", { garage: true }), { screen: "garage", hash: "#garage" });
});
test("garage tab shows until the first read finishes", () => {
  assert.equal(garageTabVisible(null, false), true);
});
test("garage tab shows when the garage block parsed", () => {
  assert.equal(garageTabVisible({ state: "closed" }, true), true);
});
test("garage tab hides when the block is null or missing", () => {
  assert.equal(garageTabVisible(null, true), false);
  assert.equal(garageTabVisible(undefined, true), false);
});

// ---- the board editor is a view inside the Frame tab ----------------------- //

import { boardEditorHash, frameView, resolveScreen as resolveForBoards } from "../../roles/room_picker/files/site/nav-model.js";

test("frameView: #frame and #frame/<id> are the Frame tab itself", () => {
  assert.deepEqual(frameView("#frame"), { kind: "main", frame: null });
  assert.deepEqual(frameView("#frame/office"), { kind: "main", frame: "office" });
  assert.deepEqual(frameView("#listen"), { kind: "main", frame: null });
});

test("frameView: #frame/<id>/boards/<board> opens the editor, /boards/new a new board", () => {
  assert.deepEqual(frameView("#frame/office/boards/desk"), { kind: "editor", frame: "office", board: "desk" });
  assert.deepEqual(frameView("#frame/office/boards/new"), { kind: "editor", frame: "office", board: "new" });
});

test("frameView: a malformed editor hash falls back to the Frame tab, never builds a path from it", () => {
  assert.deepEqual(frameView("#frame/office/boards"), { kind: "main", frame: "office" });
  assert.deepEqual(frameView("#frame/office/boards/"), { kind: "main", frame: "office" });
  assert.deepEqual(frameView("#frame/office/boards/Bad%20Id"), { kind: "main", frame: "office" });
  assert.deepEqual(frameView("#frame/office/boards/../x"), { kind: "main", frame: "office" });
  assert.deepEqual(frameView("#frame/Office/boards/desk"), { kind: "main", frame: null });
  assert.deepEqual(frameView("#frame/office/other/desk"), { kind: "main", frame: "office" });
});

test("boardEditorHash builds the editor hash, and only from valid ids", () => {
  assert.equal(boardEditorHash("office", "desk"), "#frame/office/boards/desk");
  assert.equal(boardEditorHash("office", null), "#frame/office/boards/new");
  assert.equal(boardEditorHash("Office", "desk"), "#frame");
  assert.equal(boardEditorHash("office", "x y"), "#frame/office");
});

test("the editor hash is kept while the Frame tab shows, and falls back to Listen when it is hidden", () => {
  assert.deepEqual(resolveForBoards("#frame/office/boards/desk", { frame: true }), { screen: "frame", hash: "#frame/office/boards/desk" });
  assert.deepEqual(resolveForBoards("#frame/office/boards/desk", { frame: false }), { screen: "listen", hash: "#listen" });
});

// ---- leaving the editor with unsaved changes -------------------------------------- //

import { guardLeave, normalizeEditorHash } from "../../roles/room_picker/files/site/nav-model.js";

const HERE = { frame: "office", board: "desk" };

test("guardLeave: every way out of a dirty editor is held, the editor's own hash is not", () => {
  const out = [
    "#frame/office",
    "#frame",
    "#frame/bedroom",
    "#frame/bedroom/boards/desk",
    "#frame/office/boards/glance",
    "#frame/office/boards/new",
    "#listen",
    "#gallery",
    "#gallery/folder/Landscapes",
    "#climate",
    "#settings",
    "",
  ];
  for (const next of out) assert.equal(guardLeave({ here: HERE, dirty: true, nextHash: next }).allow, false, next);
  assert.equal(guardLeave({ here: HERE, dirty: true, nextHash: "#frame/office/boards/desk" }).allow, true);
});

test("guardLeave: a clean editor, or no editor, never holds anything", () => {
  assert.equal(guardLeave({ here: HERE, dirty: false, nextHash: "#listen" }).allow, true);
  assert.equal(guardLeave({ here: null, dirty: true, nextHash: "#listen" }).allow, true);
});

test("normalizeEditorHash sends an unknown frame in an editor hash to the selected frame", () => {
  const view = frameView("#frame/garage/boards/desk");
  assert.equal(normalizeEditorHash(view, ["office", "bedroom"], "office"), "#frame/office/boards/desk");
  assert.equal(normalizeEditorHash(frameView("#frame/bedroom/boards/new"), ["office", "bedroom"], "office"), null);
  assert.equal(normalizeEditorHash(frameView("#frame/office"), ["office"], "office"), null);
  // Until the frames are known there is nothing to compare with.
  assert.equal(normalizeEditorHash(view, [], "office"), null);
  assert.equal(normalizeEditorHash(view, ["office"], null), "#frame/office/boards/desk");
  assert.equal(normalizeEditorHash(view, ["office", "bedroom"], "nightstand"), "#frame/office/boards/desk", "a selection that is not a known frame is not used");
});

test("#listen/album|playlist|artist/<id> keep the Listen screen with the id", () => {
  const id = "0123456789ABCDEF";
  for (const kind of ["album", "playlist", "artist"]) {
    assert.deepEqual(resolveScreen(`#listen/${kind}/${id}`, none), { screen: "listen", hash: `#listen/${kind}/${id}` });
  }
});

test("a malformed or unknown music sub-route is plain Listen", () => {
  assert.deepEqual(resolveScreen("#listen/album/not-an-id", none), { screen: "listen", hash: "#listen" });
  assert.deepEqual(resolveScreen("#listen/song/0123456789ABCDEF", none), { screen: "listen", hash: "#listen" });
  assert.deepEqual(resolveScreen("#listen/album/0123456789ABCDEF/x", none), { screen: "listen", hash: "#listen" });
});

test("a music sub-route falls back to Listen once the section is known to be hidden", () => {
  const id = "0123456789ABCDEF";
  assert.deepEqual(resolveScreen(`#listen/album/${id}`, { music: false }), { screen: "listen", hash: "#listen" });
  assert.equal(resolveScreen(`#listen/album/${id}`, { music: true }).hash, `#listen/album/${id}`);
});

test("musicView and musicHash round trip", () => {
  const id = "0123456789ABCDEF";
  assert.deepEqual(musicView(`#listen/playlist/${id}`), { kind: "playlist", id });
  assert.deepEqual(musicView("#listen"), { kind: "home", id: null });
  assert.deepEqual(musicView("#gallery/album/0123456789ABCDEF"), { kind: "home", id: null });
  assert.equal(musicHash("album", id), `#listen/album/${id}`);
  assert.equal(musicHash("album", "bad"), "#listen");
});
