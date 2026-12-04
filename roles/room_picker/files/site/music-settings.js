// The "Favorite playlists" section of Settings: every playlist with a switch, the pinned
// ones first. Saving goes through one autosave queue that sends only the full id list.
// Transport is injected (get and post return { status, text }); onChanged runs after a
// write the hub accepted, so the favorites row on Listen follows.
import { createAutosave, saveStatus } from "./autosave-queue.js";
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

  function showError(text) {
    q.error.textContent = text || "";
    q.error.hidden = !text;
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
      // The rest of the app (the favorites row on Listen) follows.
      if (deps.onChanged) deps.onChanged();
    },
    onState: (next) => {
      queueState = next;
      renderStatus();
    },
  });

  function renderList() {
    const byId = new Map(playlists.map((p) => [p.id, p]));
    const rows = order.map((id) => byId.get(id)).filter(Boolean);
    q.empty.hidden = rows.length > 0 || !loaded;
    q.count.textContent = rows.length === 0 ? "" : `${pinned.length} of ${MAX_PINNED} pinned`;
    q.list.replaceChildren();
    for (const p of rows) {
      const on = pinned.includes(p.id);
      const li = make(doc, "li", "bd-entry");
      const name = make(doc, "span", "bd-when", p.name || "Untitled");
      const toggle = make(doc, "button", "toggle");
      toggle.type = "button";
      toggle.setAttribute("role", "switch");
      toggle.setAttribute("aria-checked", on ? "true" : "false");
      toggle.setAttribute("aria-label", `Favorite: ${p.name || "Untitled"}`);
      toggle.dataset.id = p.id;
      toggle.textContent = on ? "On" : "Off";
      toggle.addEventListener("click", () => toggleOne(p.id));
      li.append(name, toggle);
      q.list.append(li);
    }
  }

  function toggleOne(id) {
    const turningOn = !pinned.includes(id);
    if (turningOn && pinned.length >= MAX_PINNED) {
      showError(LIMIT_SENTENCE);
      return;
    }
    showError("");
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
        showError(HOME_WIFI_SENTENCE);
        return;
      }
      if (reply.status === 200) lists = parsePlaylists(reply.text);
      else if (reply.status !== 0) showError(errorLine(reply.status, reply.text));
    } catch (_) {
      return;
    }
    if (!lists) {
      if (!loaded) showError(NOT_LOADED);
      return;
    }
    if (!settled()) return; // an edit began while the read was out
    if (q.error.textContent === NOT_LOADED || q.error.textContent === HOME_WIFI_SENTENCE) showError("");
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
