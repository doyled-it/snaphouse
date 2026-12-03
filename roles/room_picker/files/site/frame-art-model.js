// Per-frame art settings, pure: what each frame rotates and how often, the folder
// chips and write plan for one frame, and the Gallery home labels. rooms.js only
// draws and wires. Contract: docs/cross-repo-features.md, "Art control file".
//
// A frame reads its own entry in art-control.json `frames`, else the shared
// `settings` (both keys together). An old hub has no `frames` key, so every frame
// shows the shared values and the page writes the shared settings as before.

import { ALLOWED_INTERVALS, folderDisplayName } from "./rooms-model.js";

// `control` is a parseArtControl result (or null before the first read).
export function effectiveArt(control, frameId) {
  const own = control && control.frames ? control.frames[frameId] : undefined;
  if (own) {
    return { rotateMinutes: own.rotateMinutes, foldersEnabled: own.foldersEnabled.slice(), own: true };
  }
  return {
    rotateMinutes: control ? control.rotateMinutes : 60,
    foldersEnabled: control ? control.foldersEnabled.slice() : [],
    own: false,
  };
}

// The frames (of `frameIds`) that rotate a folder, from folders[].frames; a frame
// with no entry follows the folder's shared switch.
export function folderRotatingFrames(folder, frameIds) {
  const per = folder && folder.frames ? folder.frames : {};
  return frameIds.filter((id) => (typeof per[id] === "boolean" ? per[id] : Boolean(folder && folder.enabled)));
}

// "Rotating on Bedroom and Office". `names` are frame labels.
export function rotatingLabel(names) {
  if (names.length === 0) {
    return "Not rotating on any frame";
  }
  if (names.length === 1) {
    return `Rotating on ${names[0]}`;
  }
  return `Rotating on ${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

// One chip per folder for one frame, in index order. Ente folders are included:
// they are read-only for rename and delete but keep the rotation switch.
export function folderChips(index, control, frameId) {
  const enabled = new Set(effectiveArt(control, frameId).foldersEnabled);
  return (index ? index.folders : []).map((folder) => ({
    name: folder.name,
    label: folderDisplayName(folder),
    count: folder.count,
    on: enabled.has(folder.name),
  }));
}

// The autosave queue's object for one frame: the interval and one switch per folder.
export function seedFor(index, control, frameId) {
  const art = effectiveArt(control, frameId);
  const seed = { rotate_minutes: art.rotateMinutes };
  const enabled = new Set(art.foldersEnabled);
  for (const folder of index ? index.folders : []) {
    seed[`folder:${folder.name}`] = enabled.has(folder.name);
  }
  return seed;
}

// The requests for the keys that differ from what the hub holds, in key order.
// `legacy` is the old single-frame contract: no `frame`, the shared settings.
// On the current contract the first write for a frame makes the hub seed both
// keys, so each request carries only its own key plus the frame.
export function writePlan(written, obj, frameId, legacy) {
  const before = written && typeof written === "object" ? written : {};
  const plan = [];
  for (const key of Object.keys(obj || {})) {
    if (before[key] === obj[key]) {
      continue;
    }
    const frame = legacy ? {} : { frame: frameId };
    if (key === "rotate_minutes") {
      plan.push({ key, path: "/api/art/settings", body: { ...frame, rotate_minutes: obj[key] } });
    } else if (key.startsWith("folder:")) {
      plan.push({ key, path: "/api/art/folder/enable", body: { ...frame, name: key.slice(7), enabled: obj[key] } });
    }
  }
  return plan;
}

export function minutesLabel(minutes) {
  if (minutes < 60) {
    return `${minutes} min`;
  }
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return m === 0 ? `${h} h` : `${h} h ${m} min`;
}

// The "Change picture every" segments: every interval the hub accepts.
export function intervalSegments(current) {
  return ALLOWED_INTERVALS.map((minutes) => ({ minutes, label: minutesLabel(minutes), on: minutes === current }));
}

// What a frame card on Gallery home says. `current` is the frame's history
// `current` entry (title, optional id "Folder/file"), `updatedAt` its mirror's
// timestamp. A frame on another screen (weather, now playing) says so instead.
export function nowView({ isArt, caption, current, rotateMinutes, updatedAt, nowMs }) {
  if (!isArt) {
    return { title: "", sub: caption || "" };
  }
  if (!current) {
    return { title: "", sub: "" };
  }
  const parts = [];
  const id = typeof current.id === "string" ? current.id : "";
  const slash = id.indexOf("/");
  if (slash > 0) {
    parts.push(id.slice(0, slash));
  }
  const since = typeof updatedAt === "string" ? Date.parse(updatedAt) : NaN;
  if (Number.isFinite(since) && Number.isFinite(rotateMinutes)) {
    const left = Math.ceil((since + rotateMinutes * 60000 - nowMs) / 60000);
    if (left > 0) {
      parts.push(`changes in ${minutesLabel(left)}`);
    }
  }
  return { title: current.title, sub: parts.join(", ") };
}

// A refused write: the hub's own sentence. A 404 on a folder switch means the
// folder was removed since the page last read the library, so the page reads it
// again. A 404 anywhere else (the settings write) means the frame is unknown.
export const UNKNOWN_FRAME_SENTENCE = "That frame is not set up any more. Reload the page.";

export function frameArtError(result, step) {
  // The hub's "There is no frame with that id." is also a 404 on a folder switch. It is
  // not a removed folder, so it gets its own sentence and does not re-read the library.
  if (result.status === 404 && result.error === "There is no frame with that id.") {
    return { message: UNKNOWN_FRAME_SENTENCE, reread: false };
  }
  return { message: result.error, reread: result.status === 404 && Boolean(step) && step.path === "/api/art/folder/enable" };
}

// Send a frame's changed keys in order and fold each answer into the written map
// (what the hub holds), so a retry after a partial failure sends only what is
// left. `post(path, body)` returns { ok, status?, error? }. A folder that is gone
// is dropped and the run goes on (`refused` holds the hub's sentence); any other
// refusal stops the run (`failed`). Returns { written, failed, refused,
// rereadLibrary, rereadFrames }.
export async function runPlan(written, obj, frameId, legacy, post) {
  let held = { ...(written || {}) };
  const out = { written: held, failed: null, refused: null, rereadLibrary: false, rereadFrames: false };
  for (const step of writePlan(held, obj, frameId, legacy)) {
    const result = await post(step.path, step.body);
    if (!result.ok) {
      const failure = frameArtError(result, step);
      if (!failure.reread) {
        out.failed = failure.message;
        out.rereadFrames = result.status === 404;
        return out;
      }
      out.refused = failure.message;
      out.rereadLibrary = true;
    }
    held = { ...held, [step.key]: obj[step.key] };
    out.written = held;
  }
  return out;
}
