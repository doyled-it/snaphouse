// The Boards sections of the Frame tab: the board list, Show now and Pin, the chosen
// frame's schedule, and the minimum gap. The rules are in boards-model.js and the request
// flows in boards-flows.js; this only draws and wires. The editor is boards-editor.js.
import { saveStatus } from "./autosave-queue.js";
import { createBoardPreview } from "./board-preview.js";
import { createGapSaver, createShowNowText, deleteBoard, holdLine, pinBoard, sentLine } from "./boards-flows.js";
import {
  DAYS,
  DAY_LABELS,
  LAYOUT_NAMES,
  LIMITS,
  checkEntry,
  checkGap,
  daysLabel,
  deleteWarning,
  entryLine,
  gapSteps,
  usageOf,
  windowLine,
} from "./boards-model.js";
import { boardEditorHash } from "./nav-model.js";

const SVG = "http://www.w3.org/2000/svg";

export function icon(doc, path) {
  const svg = doc.createElementNS(SVG, "svg");
  svg.setAttribute("class", "g-icon");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const p = doc.createElementNS(SVG, "path");
  p.setAttribute("d", path);
  svg.append(p);
  return svg;
}

export const ICONS = {
  pencil: "M4 20h4L19 9l-4-4L4 16z",
  trash: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13",
  play: "M7 4l13 8-13 8z",
  pin: "M9 4h6l-1 6 3 3H7l3-3zM12 13v8",
};

function make(doc, tag, className, text) {
  const node = doc.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(doc, className, label, iconPath) {
  const b = make(doc, "button", className);
  b.type = "button";
  if (iconPath) b.append(icon(doc, iconPath));
  b.append(doc.createTextNode(label));
  return b;
}

export function createBoardsCard(deps) {
  const doc = deps.document;
  const $ = (id) => doc.getElementById(id);
  const q = {
    boards: $("boards"),
    newLink: $("bd-new"),
    list: $("bd-list"),
    empty: $("bd-empty"),
    error: $("bd-error"),
    now: $("boards-now"),
    nowHead: $("bn-h"),
    nowSelect: $("bn-select"),
    nowShow: $("bn-show"),
    nowPin: $("bn-pin"),
    nowText: $("bn-text"),
    nowError: $("bn-error"),
    schedule: $("schedule"),
    scHead: $("sc-h"),
    scAdd: $("sc-add"),
    scList: $("sc-list"),
    scEmpty: $("sc-empty"),
    scForm: $("sc-form"),
    scBoard: $("sc-board"),
    scDays: $("sc-days"),
    scStart: $("sc-start"),
    scEnd: $("sc-end"),
    scAlt: $("sc-alt"),
    scAltRow: $("sc-alt-row"),
    scAltN: $("sc-alt-n"),
    scErrors: $("sc-errors"),
    scCancel: $("sc-cancel"),
    scError: $("sc-error"),
    gap: $("gap"),
    gapStatus: doc.querySelector('[data-status="gap"]'),
    gapLess: $("gp-less"),
    gapMore: $("gp-more"),
    gapValue: $("gp-value"),
    gapError: $("gp-error"),
  };

  // Per frame: the gap queue, and the value the owner has asked for until the hub shows it.
  const gapSavers = new Map();
  const gapAsked = new Map();
  const gapStates = new Map();
  const gapErrors = new Map();
  const frameState = new Map(); // frame -> { schedule } the hub last answered with
  let askDelete = null; // board id with the inline delete panel open
  let deleteMessage = null; // { id, text }
  const showText = createShowNowText();
  let listSignature = "";
  let scheduleSignature = "";
  let labelCache = new Map();
  let days = new Set(["mon", "tue", "wed", "thu", "fri"]);

  const control = () => deps.getControl();
  const frameId = () => deps.getFrame();
  const available = () => Boolean(control() && control().available && control().boardsAvailable);
  const frameData = () => {
    const c = control();
    return (c && c.frames && c.frames[frameId()]) || { schedule: [], gap: LIMITS.gapDefault, pin: null };
  };
  const labels = () => {
    const out = {};
    for (const row of deps.frameRows()) out[row.id] = row.label;
    return out;
  };
  const showError = (node, text) => {
    node.textContent = text || "";
    node.hidden = !text;
  };

  // A control is rebuilt only when what it shows changed, and never while the owner has it
  // focused or open (a poll must not close a picker or drop keyboard focus). A rebuild that
  // had to wait is done when the control loses focus.
  function patchSelect(select, options, signature, which) {
    const keep = select.value;
    const sameOptions = which.sig === signature;
    if (sameOptions) return;
    if (doc.activeElement === select) {
      if (!which.waiting) {
        which.waiting = true;
        select.addEventListener("blur", () => {
          which.waiting = false;
          renderAll();
        });
      }
      return;
    }
    which.sig = signature;
    select.replaceChildren();
    for (const { value, label } of options) {
      const o = make(doc, "option", "", label);
      o.value = value;
      select.append(o);
    }
    if (options.some((o) => o.value === keep)) select.value = keep;
    else if (options.length) select.value = options[0].value;
  }

  // Set a button's words (and its icon) only when the words change.
  function setLabel(button, text, path) {
    if (labelCache.get(button) === text) return;
    labelCache.set(button, text);
    button.textContent = text;
    button.prepend(icon(doc, path));
  }

  const nowSelectState = { sig: null, waiting: false };
  const formSelectState = { sig: null, waiting: false };

  // ---- the board list ---------------------------------------------------- //

  function boardLine(board) {
    const n = board.slots.filter(Boolean).length;
    return `${n} ${n === 1 ? "block" : "blocks"}, ${LAYOUT_NAMES[board.layout]}`;
  }

  function renderList() {
    const c = control();
    const boards = c.boards;
    const frames = c.frames;
    const signature = JSON.stringify([boards, Object.entries(frames).map(([id, f]) => [id, f.schedule, f.pin && f.pin.board]), frameId(), askDelete, deleteMessage]);
    q.empty.hidden = boards.length > 0;
    const full = boards.length >= LIMITS.boardsMax;
    q.newLink.href = boardEditorHash(frameId(), null);
    q.newLink.hidden = full;
    if (signature === listSignature) return;
    listSignature = signature;
    q.list.replaceChildren();
    const frameLabels = labels();
    for (const board of boards) {
      const usage = usageOf(board.id, frames, frameLabels);
      const li = make(doc, "li", "bd-board");
      const pv = make(doc, "div", "bd-preview");
      li.append(pv);
      const body = make(doc, "div", "bd-board-body");
      body.append(make(doc, "h3", "", board.name), make(doc, "div", "bd-sub", boardLine(board)));
      const pill = make(doc, "span", "bd-pill");
      if (usage.pinned.length) {
        pill.classList.add("is-pinned");
        pill.textContent = `Pinned on ${usage.pinned.join(" and ")}`;
      } else if (usage.total > 0) {
        pill.classList.add("is-live");
        const count = usage.scheduled.reduce((n, s) => n + s.count, 0);
        pill.textContent = `In ${count} schedule ${count === 1 ? "entry" : "entries"}`;
      } else {
        pill.textContent = "Not scheduled";
      }
      body.append(pill);
      const actions = make(doc, "div", "bd-actions");
      const edit = make(doc, "a", "btn btn-ghost btn-small bd-btn");
      edit.href = boardEditorHash(frameId(), board.id);
      edit.append(icon(doc, ICONS.pencil), doc.createTextNode("Edit"));
      const del = button(doc, "btn btn-ghost btn-small bd-btn bd-danger", "Delete", ICONS.trash);
      del.addEventListener("click", () => {
        askDelete = askDelete === board.id ? null : board.id;
        deleteMessage = null;
        renderList();
      });
      actions.append(edit, del);
      body.append(actions);
      if (askDelete === board.id) body.append(deletePanel(board, usage));
      if (deleteMessage && deleteMessage.id === board.id) body.append(make(doc, "p", "fs-error", deleteMessage.text));
      li.append(body);
      q.list.append(li);
      createBoardPreview(doc, pv, deps.window).update(board, {});
    }
  }

  function deletePanel(board, usage) {
    const ask = make(doc, "div", "bd-ask");
    if (usage.total > 0) {
      // The hub refuses to delete a board something uses, and nothing cascades.
      ask.append(make(doc, "p", "", deleteWarning(board.name, usage)));
      const close = button(doc, "btn btn-ghost btn-small bd-btn", "Got it");
      close.addEventListener("click", () => {
        askDelete = null;
        renderList();
      });
      ask.append(close);
      return ask;
    }
    ask.append(make(doc, "p", "", `Delete ${board.name}? This cannot be undone.`));
    const row = make(doc, "div", "bd-row");
    const go = button(doc, "btn btn-small bd-btn", "Delete");
    const cancel = button(doc, "btn btn-ghost btn-small bd-btn", "Cancel");
    go.addEventListener("click", async () => {
      go.disabled = true;
      const out = await deleteBoard(board, usage, deps.post);
      askDelete = null;
      deleteMessage = out.ok ? null : { id: board.id, text: out.message };
      listSignature = "";
      await deps.refreshControl();
      renderAll();
    });
    cancel.addEventListener("click", () => {
      askDelete = null;
      renderList();
    });
    row.append(go, cancel);
    ask.append(row);
    return ask;
  }

  // ---- Show now and Pin ---------------------------------------------------- //

  function selectedBoardId() {
    return q.nowSelect.value || null;
  }

  function renderNow() {
    const c = control();
    const label = deps.frameLabel(frameId());
    const heading = `Show ${label} a board now`;
    if (q.nowHead.textContent !== heading) q.nowHead.textContent = heading;
    patchSelect(q.nowSelect, c.boards.map((b) => ({ value: b.id, label: b.name })), JSON.stringify(c.boards.map((b) => [b.id, b.name])), nowSelectState);
    const none = c.boards.length === 0;
    q.nowSelect.disabled = none;
    setLabel(q.nowShow, `Show on ${label} now`, ICONS.play);
    const pin = frameData().pin;
    const pinned = Boolean(pin && pin.what === "board");
    setLabel(q.nowPin, pinned ? `Unpin from ${label}` : `Pin to ${label}`, ICONS.pin);
    q.nowShow.disabled = none;
    q.nowPin.disabled = none && !pinned;
    const text = showText.text(frameId(), deps.now(), holdLine(label));
    if (q.nowText.textContent !== text) q.nowText.textContent = text;
  }

  async function showNow() {
    const board = selectedBoardId();
    if (!board) return;
    showError(q.nowError, "");
    showText.reset();
    const result = await deps.sendShowBoard(frameId(), board);
    if (result && !result.ok) {
      showError(q.nowError, result.error);
    } else if (result) {
      const hold = result.data && result.data.command ? result.data.command.hold_until : null;
      showText.sent(frameId(), sentLine(deps.frameLabel(frameId()), hold, deps.clock), hold ? Date.parse(hold) : null);
    }
    renderNow();
  }

  async function pinOrUnpin() {
    showError(q.nowError, "");
    const pin = frameData().pin;
    if (pin && pin.what === "board") {
      await deps.unpin();
      return;
    }
    const board = selectedBoardId();
    const out = await pinBoard(frameId(), board, "forever", deps.post);
    if (out.ok) {
      const name = control().boards.find((b) => b.id === board);
      deps.toast(`Keeping ${name ? name.name : "the board"} on ${deps.frameLabel(frameId())} until you unpin it.`);
    } else {
      showError(q.nowError, out.message);
    }
    await deps.refreshControl();
  }

  // ---- the schedule ------------------------------------------------------- //

  function scheduleCtx() {
    return { frame: frameId(), boards: control().boards, schedule: frameData().schedule, gap: frameData().gap };
  }

  function renderSchedule() {
    const c = control();
    const data = frameData();
    const heading = `${deps.frameLabel(frameId())} schedule`;
    if (q.scHead.textContent !== heading) q.scHead.textContent = heading;
    q.scAdd.disabled = c.boards.length === 0;
    q.scEmpty.hidden = data.schedule.length > 0;
    renderFormBoards();
    const names = Object.fromEntries(c.boards.map((b) => [b.id, b.name]));
    const signature = JSON.stringify([frameId(), data.schedule, names]);
    if (signature === scheduleSignature) return;
    scheduleSignature = signature;
    q.scList.replaceChildren();
    for (const entry of data.schedule) {
      const li = make(doc, "li", "bd-entry");
      const top = make(doc, "div", "bd-head");
      top.append(make(doc, "span", "bd-when", windowLine(entry)));
      const rm = button(doc, "btn btn-ghost btn-small bd-btn bd-danger", "Remove", ICONS.trash);
      rm.addEventListener("click", () => removeOne(entry.id));
      top.append(rm);
      li.append(top, make(doc, "div", "", names[entry.board] || "A board that is gone"));
      const chips = make(doc, "div", "bd-days");
      chips.setAttribute("aria-label", daysLabel(entry.days));
      for (const d of DAYS) chips.append(make(doc, "span", entry.days.includes(d) ? "on" : "", DAY_LABELS[d]));
      li.append(chips, make(doc, "div", "bd-sub", entryLine(entry)));
      q.scList.append(li);
    }
  }

  async function removeOne(id) {
    showError(q.scError, "");
    const frame = frameId();
    const boards = control().boards;
    const out = await deps.writer.remove(frame, id);
    if (!out.ok) {
      showError(q.scError, out.message);
      return;
    }
    deps.toast("Removed from the schedule.", async () => {
      const back = await deps.writer.reinsert(frame, out.removed, boards);
      if (!back.ok) deps.toast(back.message);
      await deps.refreshControl();
    });
    await deps.refreshControl();
  }

  function renderFormBoards() {
    const boards = control().boards;
    patchSelect(q.scBoard, boards.map((b) => ({ value: b.id, label: b.name })), JSON.stringify(boards.map((b) => [b.id, b.name])), formSelectState);
  }

  function renderDays() {
    q.scDays.replaceChildren();
    for (const d of DAYS) {
      const b = make(doc, "button", "", DAY_LABELS[d]);
      b.type = "button";
      b.setAttribute("aria-pressed", String(days.has(d)));
      b.addEventListener("click", () => {
        if (days.has(d)) days.delete(d);
        else days.add(d);
        renderDays();
      });
      q.scDays.append(b);
    }
  }

  function formEntry() {
    return {
      id: null,
      board: q.scBoard.value,
      days: DAYS.filter((d) => days.has(d)),
      start: q.scStart.value,
      end: q.scEnd.value,
      alternate: q.scAlt.checked ? Number(q.scAltN.value) : null,
    };
  }

  function showFormErrors(messages) {
    q.scErrors.replaceChildren();
    for (const m of messages) {
      const p = make(doc, "p", "bd-error-line", m);
      p.setAttribute("role", "alert");
      q.scErrors.append(p);
    }
  }

  async function submitEntry(event) {
    event.preventDefault();
    showError(q.scError, "");
    const entry = formEntry();
    const check = checkEntry(entry, scheduleCtx());
    if (!check.ok) {
      showFormErrors([check.error]);
      return;
    }
    showFormErrors([]);
    const out = await deps.writer.add(frameId(), entry, control().boards);
    if (!out.ok) {
      showFormErrors([out.message]);
      return;
    }
    q.scForm.hidden = true;
    await deps.refreshControl();
  }

  // ---- the gap -------------------------------------------------------------- //

  function saverFor(frame) {
    if (!gapSavers.has(frame)) {
      gapSavers.set(
        frame,
        createGapSaver({
          frame,
          writer: deps.writer,
          onState: (s) => {
            gapStates.set(frame, s);
            if (s === "saved" || s === "idle") gapAsked.delete(frame);
            renderGapStatus();
          },
          onResult: () => deps.refreshControl(),
          onError: (m) => {
            gapErrors.set(frame, m);
            renderGapStatus();
          },
          setTimer: deps.setTimer,
          clearTimer: deps.clearTimer,
        }),
      );
    }
    return gapSavers.get(frame);
  }

  function shownGap() {
    return gapAsked.has(frameId()) ? gapAsked.get(frameId()) : frameData().gap;
  }

  function renderGap() {
    q.gapValue.textContent = `${shownGap()} min`;
    q.gapLess.disabled = shownGap() <= LIMITS.gapMin;
    q.gapMore.disabled = shownGap() >= LIMITS.gapMax;
    renderGapStatus();
  }

  function renderGapStatus() {
    const f = frameId();
    const s = gapStates.get(f) || "idle";
    const info = saveStatus(s);
    q.gapStatus.replaceChildren();
    q.gapStatus.classList.toggle("failed", info.retry);
    if (info.text) q.gapStatus.append(doc.createTextNode(info.text));
    if (info.retry) {
      const b = make(doc, "button", "link-btn", "Retry");
      b.type = "button";
      b.addEventListener("click", () => saverFor(f).retry());
      q.gapStatus.append(doc.createTextNode(" "), b);
    }
    showError(q.gapError, gapErrors.get(f) || "");
  }

  function bumpGap(direction) {
    const f = frameId();
    const next = gapSteps(shownGap(), direction);
    if (next === shownGap()) return;
    // The page's own rule first: a gap above an alternation is refused here, in place, and
    // the stepper keeps the value it has (sending it could only fail and leave Retry useless).
    const check = checkGap(frameData().schedule, next);
    if (!check.ok) {
      gapErrors.set(f, check.error);
      renderGapStatus();
      return;
    }
    gapAsked.set(f, next);
    gapErrors.delete(f);
    saverFor(f).set(next);
    renderGap();
  }

  // ---- render and wire ------------------------------------------------------ //

  function renderAll() {
    const on = available();
    for (const node of [q.boards, q.now, q.schedule, q.gap]) node.hidden = !on;
    if (!on) return;
    renderList();
    renderNow();
    renderSchedule();
    renderGap();
  }

  function wire() {
    q.nowShow.addEventListener("click", showNow);
    q.nowPin.addEventListener("click", pinOrUnpin);
    q.scAdd.addEventListener("click", () => {
      q.scForm.hidden = false;
      showFormErrors([]);
      renderFormBoards();
      renderDays();
    });
    q.scCancel.addEventListener("click", () => {
      q.scForm.hidden = true;
    });
    q.scAlt.addEventListener("change", () => {
      q.scAltRow.hidden = !q.scAlt.checked;
    });
    q.scForm.addEventListener("submit", submitEntry);
    q.gapLess.addEventListener("click", () => bumpGap(-1));
    q.gapMore.addEventListener("click", () => bumpGap(1));
  }

  return {
    wire,
    render: renderAll,
    // The change in flight for the chosen frame (a Show now), or null. Drawn under the button.
    onChange(view) {
      showText.onChange(view);
      if (available()) renderNow();
    },
    flush: () => Promise.all([...gapSavers.values()].map((s) => s.flush())),
  };
}

