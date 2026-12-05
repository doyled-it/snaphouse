// A fake document that holds every element id of the room picker's index.html, so a card
// that looks its elements up by id can run under node. Not a test file.
import { readFileSync } from "node:fs";
import { fakeDocument } from "./fake-dom.js";

const HTML = readFileSync(new URL("../../roles/room_picker/files/site/index.html", import.meta.url), "utf8");
const TAGS = { "cal-link": "input", "be-name": "input", "sc-start": "input", "sc-end": "input", "sc-alt-n": "input", "sc-alt": "input", "music-search": "input" };

export function pageDocument() {
  const doc = fakeDocument();
  const seen = new Set();
  for (const m of HTML.matchAll(/<(\w+)[^>]*\bid="([^"]+)"([^>]*)>/g)) {
    if (seen.has(m[2])) continue;
    seen.add(m[2]);
    const el = doc.add(m[2], TAGS[m[2]] || m[1]);
    // The markup's own `hidden` attribute is the starting state.
    el.hidden = /\bhidden\b/.test(m[0]);
  }
  doc.add("x-status-gap").setAttribute("data-status", "gap");
  doc.add("x-status-board").setAttribute("data-status", "board");
  return doc;
}

export const flush = () => new Promise((resolve) => setImmediate(resolve));
