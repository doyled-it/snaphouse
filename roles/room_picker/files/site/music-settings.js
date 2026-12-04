// The "Favorite playlists" section of Settings: every playlist with a switch, the pinned
// ones first. Saving goes through one autosave queue that sends only the full id list.
// Transport is injected (get and post return { status, text }); onChanged runs after a
// write the hub accepted, so the favorites row on Listen follows.
import { createAutosave, saveStatus } from "./autosave-queue.js";
import { patchKeyed } from "./keyed-list.js";
import { errorLine, parsePlaylists } from "./music-model.js";

export const MAX_PINNED = 12;
export const LIMIT_SENTENCE = "You can pin up to 12 playlists.";
export const HOME_WIFI_SENTENCE = "Music can only be used from the home Wi-Fi.";
const NOT_LOADED = "The playlists did not load. Try again later.";

// Pinned first, each group in the library's order.
export function displayOrder(playlists, pinnedIds) {
  const pinned = new Set(pinnedIds);
  return [...playlists.filter((p) => pinned.has(p.id)), ...playlists.filter((p) => !pinned.has(p.id))];
}

// The ids of the reply's `pinned` list, or null when the body is not one.
function pinnedIdsOf(text) {
  let doc;
  try {
    doc = JSON.parse(text);
  } catch (_) {
    return null;
  }
  if (!doc || !Array.isArray(doc.pinned)) return null;
  const lists = parsePlaylists(JSON.stringify({ playlists: doc.pinned }));
  return lists ? lists.map((p) => p.id) : null;
}

function make(doc, tag, className, text) {
  const node = doc.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// deps: document, get(path), post(path, body), onChanged(), timers { setTimeout, clearTimeout }
export function createMusicSettings(deps) {
  const doc = deps.document;
  const $ = (id) => doc.getElementById(id);
  const q = {
    section: $("music-pins"),
    list: $("mp-list"),
    count: $("mp-count"),
    empty: $("mp-empty"),
    status: $("mp-status"),
    error: $("mp-error"),
  };

  let available = false;
  let playlists = []; // the library, in its order
  let order = []; // ids in the order drawn (fixed between reads, so a tap never moves a row)
  let pinned = []; // the ids the owner wants pinned, in the order they were chosen
  let queueState = "idle";
  let loaded = false;
  let editSeq = 0; // counts the owner's edits, so a reply for an older write is not applied
  let readError = false; // the sentence on show came from a read

  function showError(text, fromRead = false) {
    q.error.textContent = text || "";
    q.error.hidden = !text;
    readError = Boolean(text) && fromRead;
  }

  const settled = () => queueState === "idle" || queueState === "saved";

  function renderStatus() {
    const info = saveStatus(queueState);
    q.status.replaceChildren();
    q.status.classList.toggle("failed", info.retry);
    if (info.text) q.status.append(doc.createTextNode(info.text));
    if (info.retry) {
      const button = make(doc, "button", "save-retry", "Retry");
      button.type = "button";
      button.addEventListener("click", () => queue.retry());
      q.status.append(button);
    }
  }

  const queue = createAutosave({
    delayMs: 0,
    setTimer: (fn, ms) => deps.timers.setTimeout(fn, ms),
    clearTimer: (id) => deps.timers.clearTimeout(id),
    write: async (obj) => {
      const seq = editSeq;
      const reply = await deps.post("/api/music/pinned", { ids: obj.ids });
      if (reply.status === 403) {
        showError(HOME_WIFI_SENTENCE);
        throw new Error("home_only");
      }
      if (reply.status !== 200) {
        showError(errorLine(reply.status, reply.text));
        throw new Error("refused");
      }
      showError("");
      // The service's own list wins (it may have dropped an id), unless the owner has
      // already changed a switch since this write began.
      const accepted = pinnedIdsOf(reply.text);
      if (accepted && seq === editSeq) {
        pinned = accepted;
        renderList();
      }
      // The rest of the app (the favorites row on Listen) follows.
      if (deps.onChanged) deps.onChanged();
    },
    onState: (next) => {
      queueState = next;
      renderStatus();
    },
  });

  function makeRow(p) {
    const li = make(doc, "li", "bd-entry mp-row");
    const name = make(doc, "span", "bd-when", p.name || "Untitled");
    const toggle = make(doc, "button", "toggle");
    toggle.type = "button";
    toggle.setAttribute("role", "switch");
    toggle.setAttribute("aria-label", `Favorite: ${p.name || "Untitled"}`);
    toggle.dataset.id = p.id;
    toggle.addEventListener("click", () => toggleOne(p.id));
    li.append(name, toggle);
    paintRow(li, p);
    return li;
  }

  // The switch is patched on the row that is already there, so a tap keeps keyboard focus.
  function paintRow(li, p) {
    const toggle = li.children[1];
    const on = pinned.includes(p.id);
    toggle.setAttribute("aria-checked", on ? "true" : "false");
    toggle.textContent = on ? "On" : "Off";
  }

  function renderList() {
    const byId = new Map(playlists.map((p) => [p.id, p]));
    const rows = order.map((id) => byId.get(id)).filter(Boolean);
    q.empty.hidden = rows.length > 0 || !loaded;
    q.count.textContent = rows.length === 0 ? "" : `${pinned.length} of ${MAX_PINNED} pinned`;
    patchKeyed(q.list, rows, {
      key: (p) => p.id,
      sig: (p) => p.name,
      create: makeRow,
      update: paintRow,
    });
  }

  function toggleOne(id) {
    const turningOn = !pinned.includes(id);
    if (turningOn && pinned.length >= MAX_PINNED) {
      showError(LIMIT_SENTENCE);
      return;
    }
    showError("");
    editSeq += 1;
    pinned = turningOn ? [...pinned, id] : pinned.filter((x) => x !== id);
    renderList();
    queue.edit({ ids: pinned }, { delayMs: 0 });
  }

  async function refresh() {
    if (!available) return;
    // A queue that is pending, saving or failed owns the switches.
    if (!settled()) return;
    let lists = null;
    try {
      const reply = await deps.get("/api/music/playlists");
      if (reply.status === 403) {
        showError(HOME_WIFI_SENTENCE, true);
        return;
      }
      if (reply.status === 200) lists = parsePlaylists(reply.text);
      else if (reply.status !== 0) showError(errorLine(reply.status, reply.text), true);
    } catch (_) {
      return;
    }
    if (!lists) {
      if (!loaded && q.error.hidden) showError(NOT_LOADED, true);
      return;
    }
    if (!settled()) return; // an edit began while the read was out
    if (readError) showError("");
    playlists = lists;
    pinned = lists.filter((p) => p.pinned).map((p) => p.id);
    order = displayOrder(lists, pinned).map((p) => p.id);
    queue.seed({ ids: pinned });
    loaded = true;
    renderList();
  }

  function setAvailable(on) {
    available = Boolean(on);
    q.section.hidden = !available;
  }

  function wire() {
    renderStatus();
  }

  return { wire, refresh, setAvailable };
}
