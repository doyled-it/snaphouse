// Page navigation: which tabs exist, which are visible, and what a URL hash
// resolves to. Pure; rooms.js owns the DOM.
import { screenFromHash } from "./rooms-model.js";

export const TAB_LABELS = {
  listen: "Listen",
  frame: "Frame",
  gallery: "Gallery",
  climate: "Climate",
  garage: "Garage",
  litter: "Litter",
  settings: "Settings",
};

const TAB_ORDER = ["listen", "frame", "gallery", "climate", "garage", "litter", "settings"];

// visible: { frame, climate, garage, litter: boolean }. Listen, Gallery and Settings
// are always present.
function isVisible(screen, visible) {
  if (screen === "frame") {
    return Boolean(visible && visible.frame);
  }
  if (screen === "climate") {
    return Boolean(visible && visible.climate);
  }
  if (screen === "garage") {
    return Boolean(visible && visible.garage);
  }
  if (screen === "litter") {
    return Boolean(visible && visible.litter);
  }
  return true;
}

export function visibleTabs(visible) {
  return TAB_ORDER.filter((screen) => isVisible(screen, visible));
}

// The screen a hash selects, plus the canonical hash for it. "#art" aliases to
// "#gallery"; a hidden or unknown screen falls back to Listen. "#frame/<id>" is
// kept as written while the Frame tab is visible.
export function resolveScreen(hash, visible) {
  const screen = screenFromHash(hash);
  if (!isVisible(screen, visible)) {
    return { screen: "listen", hash: "#listen" };
  }
  if (screen === "listen") {
    // "#listen/<album|playlist|artist>/<id>" is a page inside Listen, kept while the music
    // section may show. `visible.music` false (the section is known to be hidden) drops it.
    const view = musicView(hash);
    if (view.kind !== "home" && !(visible && visible.music === false)) {
      return { screen, hash: musicHash(view.kind, view.id) };
    }
    return { screen, hash: "#listen" };
  }
  if (screen === "frame") {
    const text = typeof hash === "string" ? hash : "";
    return { screen, hash: text.startsWith("#") ? text : `#${text}` };
  }
  if (screen === "gallery") {
    // "#gallery/<id>" opens the viewer and is kept; "#art/<id>" is its old name.
    const rest = (typeof hash === "string" ? hash : "").replace(/^#/, "").split("/").slice(1).join("/");
    return { screen, hash: rest ? `#gallery/${rest}` : "#gallery" };
  }
  return { screen, hash: `#${screen}` };
}

// Whether the Frame tab shows, from the signals the Frame screen already uses:
// the frame-control document (it lists frames on the current contract) and the
// frame mirrors (frame.json). Until the first probe of the mirrors finishes the
// answer is yes, so a deep link to #frame is not rewritten while data loads.
export function frameTabVisible(control, mirrors, probed) {
  if (!probed) {
    return true;
  }
  if (control && control.available && !control.legacy) {
    return true;
  }
  return Object.values(mirrors || {}).some((mirror) => mirror);
}

// Whether the Climate tab shows: the hub's homebody.json answered with a
// document the page can read. Until the first read finishes the answer is yes,
// so a deep link to #climate is not rewritten while it loads; a missing or
// malformed file hides the tab.
export function climateTabVisible(doc, probed) {
  if (!probed) {
    return true;
  }
  return Boolean(doc);
}

// Whether the Garage tab shows: the hub's homebody.json carries a usable garage
// block (null or missing means the garage module is off). Until the first read
// finishes the answer is yes, so a deep link to #garage is not rewritten while
// it loads.
export function garageTabVisible(garage, probed) {
  if (!probed) {
    return true;
  }
  return Boolean(garage);
}

// Whether the Litter tab shows: the hub's homebody.json carries a usable litter
// block (null or missing means the litter module is off). A signed-out block still
// shows the tab, with its "Sign in under Settings" line. Until the first read
// finishes the answer is yes, so a deep link to #litter is not rewritten while it
// loads.
export function litterTabVisible(litter, probed) {
  if (!probed) {
    return true;
  }
  return Boolean(litter);
}

// The Frame tab has one sub-view: the board editor, at #frame/<id>/boards/<board>
// (or /boards/new for a board that does not exist yet). The ids are checked against
// the same pattern the hub uses, so nothing else in a hash is ever built into a
// request or a path. Anything that is not exactly that shape is the Frame tab itself.
const ID_RE = /^[a-z][a-z0-9-]{0,31}$/;

export function frameView(hash) {
  const text = typeof hash === "string" ? hash.replace(/^#/, "") : "";
  const parts = text.split("/");
  if (parts[0] !== "frame") {
    return { kind: "main", frame: null };
  }
  const frame = parts[1] !== undefined && ID_RE.test(parts[1]) ? parts[1] : null;
  if (frame && parts[2] === "boards" && parts.length === 4 && (parts[3] === "new" || ID_RE.test(parts[3]))) {
    return { kind: "editor", frame, board: parts[3] };
  }
  return { kind: "main", frame };
}

// The hash that opens the editor for `board` (null for a new board) from `frame`.
export function boardEditorHash(frame, board) {
  if (typeof frame !== "string" || !ID_RE.test(frame)) {
    return "#frame";
  }
  if (board === null || board === undefined) {
    return `#frame/${frame}/boards/new`;
  }
  if (typeof board !== "string" || !ID_RE.test(board)) {
    return `#frame/${frame}`;
  }
  return `#frame/${frame}/boards/${board}`;
}

// Unsaved changes in the board editor. Every way out of it is a hash change (the Boards
// link, a tab, a frame, Back), so one rule holds them all: with changes pending, only the
// editor's own hash is let through. `here` is { frame, board } of the open editor, or null.
export function guardLeave({ here, dirty, nextHash }) {
  if (!here || !dirty) {
    return { allow: true };
  }
  const next = frameView(nextHash);
  const same = next.kind === "editor" && next.frame === here.frame && next.board === here.board;
  return { allow: same };
}

// An editor hash that names a frame the page does not know is the selected frame's editor
// instead, so Show now and Back never use a frame that is not there. Null when the hash is
// fine, or while the frames are not known yet.
export function normalizeEditorHash(view, knownFrames, selected) {
  if (!view || view.kind !== "editor" || !Array.isArray(knownFrames) || knownFrames.length === 0) {
    return null;
  }
  if (knownFrames.includes(view.frame)) {
    return null;
  }
  return boardEditorHash(knownFrames.includes(selected) ? selected : knownFrames[0], view.board === "new" ? null : view.board);
}

// The music pages inside Listen: #listen/album/<id>, #listen/playlist/<id>,
// #listen/artist/<id>. An id is 16 uppercase hex characters, checked here so nothing else
// in a hash is ever built into a request. Anything else is the Listen home.
const MUSIC_ID_RE = /^[0-9A-F]{16}$/;
const MUSIC_KINDS = ["album", "playlist", "artist"];

export function musicView(hash) {
  const text = typeof hash === "string" ? hash.replace(/^#/, "") : "";
  const parts = text.split("/");
  if (parts.length === 3 && parts[0] === "listen" && MUSIC_KINDS.includes(parts[1]) && MUSIC_ID_RE.test(parts[2])) {
    return { kind: parts[1], id: parts[2] };
  }
  return { kind: "home", id: null };
}

export function musicHash(kind, id) {
  if (!MUSIC_KINDS.includes(kind) || typeof id !== "string" || !MUSIC_ID_RE.test(id)) {
    return "#listen";
  }
  return `#listen/${kind}/${id}`;
}
