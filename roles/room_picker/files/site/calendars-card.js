// The Calendars and Claude usage sections of Settings, drawn and wired. The rules are in
// calendars-model.js. A calendar link works like a password: it is read from the field into
// one local variable, sent once through `addBody`, and the field is cleared in a `finally`
// whatever the answer. It is never put in storage, the URL, a log or any text on the page.
import {
  ADD_NOTE,
  HOME_WIFI_SENTENCE,
  HOW_TO,
  addBody,
  addOutcome,
  checkLink,
  colorBody,
  feedBlockedView,
  feedView,
  parseCalendars,
  parseFeedStatus,
  removeBody,
  removeOutcome,
  rowLabel,
} from "./calendars-model.js";
import { ICONS, icon } from "./boards-card.js";

function make(doc, tag, className, text) {
  const node = doc.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// deps: document, post(path, body) -> { ok, data, status, error }, get(path) -> { status, text }
export function createCalendarsCard(deps) {
  const doc = deps.document;
  const $ = (id) => doc.getElementById(id);
  const q = {
    section: $("calendars"),
    list: $("cal-list"),
    empty: $("cal-empty"),
    form: $("cal-form"),
    kind: $("cal-kind"),
    link: $("cal-link"),
    how: $("cal-how"),
    go: $("cal-go"),
    ok: $("cal-ok"),
    error: $("cal-error"),
    feed: $("feed-status"),
    feedLine: $("fd-line"),
    feedNote: $("fd-note"),
  };

  let rows = [];
  let kind = "google";
  let confirming = null;
  let available = false; // the hub knows boards: the sections show
  let blocked = null; // the hub's sentence while it refuses the list (the tunnel)
  let blockedShown = false; // that sentence is what the error line shows now
  let busy = false;

  function showError(text) {
    q.error.textContent = text || "";
    q.error.hidden = !text;
  }

  function renderRows() {
    q.list.replaceChildren();
    q.empty.hidden = rows.length > 0 || blocked !== null;
    for (const row of rows) {
      const li = make(doc, "li", "bd-entry");
      const top = make(doc, "div", "bd-head");
      top.append(make(doc, "span", "bd-when", rowLabel(row)));
      const slot = make(doc, "span");
      if (confirming === row.id) {
        const ask = make(doc, "span", "bd-row", "Remove this calendar? ");
        const yes = make(doc, "button", "btn btn-small bd-btn", "Remove");
        yes.type = "button";
        yes.addEventListener("click", () => removeRow(row.id));
        const no = make(doc, "button", "btn btn-ghost btn-small bd-btn", "Cancel");
        no.type = "button";
        no.addEventListener("click", () => {
          confirming = null;
          renderRows();
        });
        ask.append(yes, no);
        slot.append(ask);
      } else {
        const rm = make(doc, "button", "btn btn-ghost btn-small bd-btn bd-danger");
        rm.type = "button";
        rm.append(icon(doc, ICONS.trash), doc.createTextNode("Remove"));
        rm.addEventListener("click", () => {
          confirming = row.id;
          renderRows();
        });
        slot.append(rm);
      }
      top.append(slot);
      li.append(top);
      const color = make(doc, "div", "bd-row");
      const label = make(doc, "label", "bd-sub", "Color on the board ");
      const input = make(doc, "input");
      input.type = "color";
      input.value = row.color || "#888888";
      input.setAttribute("aria-label", `Color for ${rowLabel(row)}`);
      input.addEventListener("change", () => setColor(row.id, input.value));
      label.append(input);
      color.append(label);
      if (row.colorSource === "owner") {
        const reset = make(doc, "button", "link-btn", "Use the calendar's own");
        reset.type = "button";
        reset.addEventListener("click", () => setColor(row.id, null));
        color.append(reset);
      }
      if (!row.ok) color.append(make(doc, "span", "bd-sub", "Not answering right now."));
      li.append(color);
      q.list.append(li);
    }
  }

  function renderKind() {
    for (const b of q.kind.querySelectorAll("button")) b.setAttribute("aria-pressed", String(b.dataset.kind === kind));
    q.how.textContent = HOW_TO[kind];
  }

  function renderBlocked() {
    q.form.hidden = blocked !== null;
    if (blocked) {
      showError(blocked);
      blockedShown = true;
    }
  }

  async function load() {
    const { status, text } = await deps.get("/api/boards/calendars");
    if (status === 404 || status === 0) {
      available = false;
      q.section.hidden = true;
      return;
    }
    available = true;
    q.section.hidden = false;
    if (status === 403) {
      blocked = HOME_WIFI_SENTENCE;
      rows = [];
    } else if (status === 200) {
      blocked = null;
      try {
        rows = parseCalendars(JSON.parse(text));
      } catch (_) {
        rows = [];
      }
      // An error from the owner's last action stays until their next one; only the
      // "home Wi-Fi" line that this read put up itself goes when the read works again.
      if (blockedShown) {
        showError("");
        blockedShown = false;
      }
    }
    renderRows();
    renderBlocked();
  }

  async function loadFeed() {
    let status = null;
    let blockedFeed = false;
    try {
      const res = await deps.get("/api/boards/feed/status");
      status = res.status === 200 ? parseFeedStatus(res.text) : null;
      blockedFeed = res.status === 403;
    } catch (_) {
      status = null;
    }
    const view = blockedFeed ? feedBlockedView() : feedView(status);
    q.feedLine.textContent = view.line;
    q.feedLine.dataset.tone = view.tone;
    q.feedNote.textContent = view.note;
  }

  async function add() {
    if (busy) return;
    showError("");
    q.ok.hidden = true;
    busy = true;
    q.go.disabled = true;
    try {
      const link = q.link.value;
      const check = checkLink(link);
      if (!check.ok) {
        showError(check.error);
        return;
      }
      const body = addBody(link);
      const result = await deps.post("/api/boards/calendars/add", body);
      const out = addOutcome(result, rows, link);
      if (out.ok) {
        rows = out.rows;
        q.ok.textContent = out.message;
        q.ok.hidden = false;
        renderRows();
      } else {
        showError(out.message);
      }
    } finally {
      q.link.value = "";
      busy = false;
      q.go.disabled = false;
    }
  }

  async function removeRow(id) {
    confirming = null;
    showError("");
    const body = removeBody(id);
    if (!body) return;
    const out = removeOutcome(await deps.post("/api/boards/calendars/remove", body));
    if (out.ok) {
      rows = out.rows;
      showError("");
    } else {
      showError(out.message);
    }
    renderRows();
  }

  async function setColor(id, color) {
    const body = colorBody(id, color);
    if (!body) return;
    showError("");
    const result = await deps.post("/api/boards/calendars/color", body);
    if (result.ok) {
      rows = parseCalendars(result.data);
      showError("");
    } else {
      showError(result.error);
    }
    renderRows();
  }

  function wire() {
    // No <form>: a password field in a submitted form invites the browser's "Save password?"
    // offer, which would keep the calendar link. A button and the Enter key do the same job.
    q.go.addEventListener("click", add);
    q.link.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        add();
      }
    });
    for (const b of q.kind.querySelectorAll("button")) {
      b.addEventListener("click", () => {
        kind = b.dataset.kind;
        renderKind();
      });
    }
    renderKind();
  }

  return {
    wire,
    // The hub knows boards (or does not): show or hide the sections. No request is made.
    setAvailable(on) {
      q.feed.hidden = !on;
      if (!on) q.section.hidden = true;
    },
    // Settings shows (or the hub's boards support changed): read what the hub holds.
    async refresh(boardsAvailable) {
      available = boardsAvailable;
      q.feed.hidden = !boardsAvailable;
      if (!boardsAvailable) {
        q.section.hidden = true;
        return;
      }
      await Promise.all([load(), loadFeed()]);
    },
    note: ADD_NOTE,
  };
}
