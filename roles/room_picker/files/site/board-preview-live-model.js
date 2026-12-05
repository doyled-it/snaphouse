// The rules behind the live board preview in the editor. Pure: no DOM, no network, no clock.
import { BLOCK_NAMES } from "./boards-model.js";

export const DEBOUNCE_MS = 300;
export const REFRESH_MS = 60000;
export const TIMEOUT_MS = 5000;

const UNAVAILABLE = "Sample preview. Live data is not available right now.";
const INVALID_FALLBACK = "This board cannot be drawn yet.";
const TUNNEL = "Live preview only works on the home Wi-Fi.";

// The request body: the draft's layout and slots only (never the name or id).
export function liveBody(draft) {
  return {
    layout: draft.layout,
    slots: draft.slots.map((slot) => (slot ? { block: slot.block, options: slot.options || {} } : null)),
  };
}

function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === "object") {
    const out = {};
    for (const key of Object.keys(value).sort()) out[key] = canonical(value[key]);
    return out;
  }
  return value;
}

// Two drafts with the same key draw the same picture.
export function draftKey(draft) {
  return JSON.stringify(canonical(liveBody(draft)));
}

// "live" shows the picture, "tunnel", "invalid" and "unavailable" show the stand-in, "retry" asks once more.
export function outcomeOf(status) {
  if (status === 200) return "live";
  if (status === 403) return "tunnel";
  if (status === 429 || status === 503) return "retry";
  if (status === 400) return "invalid";
  return "unavailable";
}

// One sentence per slot whose data is missing or old, from the reply's slot states.
export function slotNotes(header, draft) {
  let parsed;
  try {
    parsed = JSON.parse(header);
  } catch {
    return [];
  }
  const states = parsed && Array.isArray(parsed.slots) ? parsed.slots : null;
  if (!states) return [];
  const notes = [];
  states.forEach((state, i) => {
    const slot = draft.slots[i];
    if (!slot) return;
    const name = BLOCK_NAMES[slot.block] || "A block";
    if (state === "none") notes.push(`${name} has no data right now.`);
    else if (state === "stale") notes.push(`${name} data is out of date.`);
  });
  return notes;
}

// `error` is the hub's own sentence for a refused draft (outcome "invalid").
export function standInLabel(outcome, error) {
  if (outcome === "tunnel") return TUNNEL;
  if (outcome === "invalid") {
    return `Sample preview. ${typeof error === "string" && error.trim() ? error.trim() : INVALID_FALLBACK}`;
  }
  return UNAVAILABLE;
}

// A reply is a picture only when the server says PNG and the blob agrees.
export function isPng(contentType, blobType) {
  const png = (v) => typeof v === "string" && v.split(";")[0].trim().toLowerCase() === "image/png";
  return png(contentType) && png(blobType);
}
