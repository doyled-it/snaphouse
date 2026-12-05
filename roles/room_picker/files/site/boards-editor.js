// The board editor, a view of the Frame tab at #frame/<id>/boards/<board>. Name, layout,
// one block per slot (only blocks that fit that slot), the options of the chosen slot, a
// live preview, and Save, Delete and Show now. The rules are in boards-model.js, the flows
// in boards-flows.js and the drawing of the preview in board-preview.js. When the page gives
// a `transport`, the preview is the picture the frame would draw (board-preview-live.js), with
// an outline over the chosen slot; otherwise, or when that picture is not available, the
// stand-in drawing shows with its own sentence.
import { LAYOUT_RECTS, slotAt, slotOutline } from "./board-layouts.js";
import { createBoardPreview } from "./board-preview.js";
import { createLivePreview } from "./board-preview-live.js";
import { draftKey } from "./board-preview-live-model.js";
import { PRINTER_STATES, previewNote } from "./board-preview-model.js";
import { createShowNowText, deleteBoard, editorHoldLine, editorSentLine, saveBoard } from "./boards-flows.js";
import {
  BLOCK_NAMES,
  LAYOUT_NAMES,
  blankBoard,
  changeLayout,
  checkBoard,
  defaultOptions,
  deleteWarning,
  slotChoices,
  usageOf,
} from "./boards-model.js";
import { boardEditorHash } from "./nav-model.js";
import { rowLabel } from "./calendars-model.js";
import { ICONS, icon } from "./boards-card.js";

const SVG = "http://www.w3.org/2000/svg";

function make(doc, tag, className, text) {
  const node = doc.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function miniLayout(doc, layout) {
  const svg = doc.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", "0 0 800 480");
  svg.setAttribute("aria-hidden", "true");
  for (const r of LAYOUT_RECTS[layout]) {
    const rect = doc.createElementNS(SVG, "rect");
    rect.setAttribute("x", r.x);
    rect.setAttribute("y", r.y);
    rect.setAttribute("width", r.w);
    rect.setAttribute("height", r.h);
    rect.setAttribute("rx", 10);
    svg.append(rect);
  }
  return svg;
}

function clone(board) {
  return JSON.parse(JSON.stringify(board));
}

export function createBoardEditor(deps) {
  const doc = deps.document;
  const $ = (id) => doc.getElementById(id);
  const q = {
    root: $("board-editor"),
    back: $("be-back"),
    title: $("be-title"),
    status: doc.querySelector('[data-status="board"]'),
    preview: $("be-preview"),
    live: $("be-live"),
    liveImg: $("be-live-img"),
    outline: $("be-outline"),
    pvNote: $("be-pv-note"),
    show: $("be-show"),
    showText: $("be-show-text"),
    name: $("be-name"),
    layouts: $("be-layouts"),
    layoutNote: $("be-layout-note"),
    slots: $("be-slots"),
    options: $("be-options"),
    save: $("be-save"),
    del: $("be-delete"),
    ask: $("be-delete-ask"),
    error: $("be-error"),
    leave: $("be-leave"),
  };
  const preview = createBoardPreview(doc, q.preview, deps.window);

  let ed = null; // the board being edited
  let live = null; // the live preview loader, made when a draft first needs it
  let liveState = { phase: "idle" };
  let askedKey = null; // the draft key of the last request, so a refused draft is not re-sent
  let blockedKey = null; // a draft key the hub refused (400); the minute refresh skips it
  let standLabel = "";
  let lastKey = null;
  const showText = createShowNowText();
  let statusTimer = null;
  let reportedDirty = false;
  const nowMs = () => (deps.now ? deps.now() : Date.now());

  const control = () => deps.getControl();
  const dirty = () => ed && ed.draft && JSON.stringify(ed.draft) !== ed.base;
  const isNew = () => ed && ed.boardId === "new";

  // Tell the page when there are unsaved changes, so it can warn before the tab closes.
  function syncDirty() {
    const now = Boolean(ed && ed.draft && dirty());
    if (now !== reportedDirty) {
      reportedDirty = now;
      if (deps.onDirty) deps.onDirty(now);
    }
  }

  function showError(text) {
    q.error.textContent = text || "";
    q.error.hidden = !text;
  }

  function setStatus(text) {
    q.status.textContent = text;
    if (statusTimer !== null) deps.clearTimer(statusTimer);
    if (text) {
      statusTimer = deps.setTimer(() => {
        statusTimer = null;
        q.status.textContent = "";
      }, 1500);
    }
  }

  // ---- live preview ----------------------------------------------------------- //

  const liveShowing = () => liveState.phase === "ready" || (liveState.phase === "loading" && Boolean(liveState.url));

  function ensureLive() {
    if (!live) {
      live = createLivePreview({
        doc,
        win: deps.window,
        transport: deps.transport,
        now: nowMs,
        timers: { set: deps.setTimer, clear: deps.clearTimer },
        onState: onLive,
      });
    }
    return live;
  }

  function stopLive() {
    if (live) live.stop();
    live = null;
    lastKey = null;
    askedKey = null;
    blockedKey = null;
    liveState = { phase: "idle" };
    standLabel = "";
    q.live.hidden = true;
    q.liveImg.src = "";
  }

  function onLive(state) {
    const before = liveShowing();
    liveState = state;
    if (state.phase === "stand-in" && state.outcome === "invalid" && askedKey !== null) blockedKey = askedKey;
    if (state.phase === "stand-in") standLabel = state.label;
    else if (state.phase === "ready") standLabel = "";
    if (!ed || !ed.draft) return;
    renderPreview();
    const slot = ed.draft.slots[ed.sel];
    if (before !== liveShowing() && slot && slot.block === "printer") renderOptions();
  }

  // Ask for a new picture only when what the frame would draw has changed.
  function syncLive() {
    if (!deps.transport || !ed || !ed.draft) return;
    const key = draftKey(ed.draft);
    if (key === lastKey) return;
    lastKey = key;
    askLive(key);
  }

  // The page's own rules come first: a draft the editor already refuses is never sent. The
  // name is not part of the picture, so a blank one does not count.
  function askLive(key) {
    const check = checkBoard({ ...ed.draft, name: "Preview" });
    if (!check.ok) {
      askedKey = null;
      blockedKey = null; // a refusal from the hub is forgotten once the page refuses something else
      ensureLive().reject(check.error);
      return;
    }
    if (key === blockedKey) return;
    blockedKey = null;
    if (standLabel) {
      standLabel = ""; // the refusal sentence does not outlive the draft it was about
      renderPreview();
    }
    askedKey = key;
    ensureLive().request(ed.draft);
  }

  // The picture on screen was drawn from its own copy of the draft; the outline, taps and the
  // alt text follow that copy, never the draft being edited.
  function shownDraft() {
    return liveState.snapshot || ed.draft;
  }

  function shownLayoutMatches() {
    return shownDraft().layout === ed.draft.layout;
  }

  function pick(i) {
    ed.sel = i;
    renderSlots();
    renderOptions();
    renderPreview();
  }

  function altText() {
    const parts = shownDraft().slots.map((slot, i) => `Slot ${i + 1}, ${slot ? BLOCK_NAMES[slot.block] : "empty"}`);
    return `Board preview. ${parts.join(". ")}.`;
  }

  // Start (or keep) editing what the hash names. The draft is taken from the hub's board
  // once, so a later poll never overwrites what is being typed.
  function open(view) {
    const key = `${view.frame}/${view.board}`;
    // Already editing this board: a poll of the frame-control document never redraws it.
    if (ed && ed.key === key && ed.draft) return;
    if (!ed || ed.key !== key) {
      stopLive();
      ed = { key, frame: view.frame, boardId: view.board, draft: null, base: "", sel: 0, printerState: "printing" };
      showText.reset();
      deps.calendarLoader.reset();
      showError("");
      q.ask.hidden = true;
      q.leave.hidden = true;
    }
    const c = control();
    if (!ed.draft && c && c.boardsAvailable) {
      if (view.board === "new") {
        ed.draft = blankBoard();
        ed.base = JSON.stringify(ed.draft);
      } else {
        const found = c.boards.find((b) => b.id === view.board);
        if (found) {
          ed.draft = clone(found);
          ed.base = JSON.stringify(ed.draft);
        }
      }
    }
    render();
  }

  // ---- drawing -------------------------------------------------------------- //

  function render() {
    q.back.href = `#frame/${ed.frame}`;
    const label = deps.frameLabel(ed.frame);
    if (!ed.draft) {
      const c = control();
      q.title.textContent = c && c.boardsAvailable ? "That board is not there any more." : "Loading the board.";
      for (const section of q.root.querySelectorAll("section")) section.hidden = true;
      return;
    }
    for (const node of q.root.querySelectorAll("section")) node.hidden = false;
    q.title.textContent = isNew() ? "New board" : "Edit board";
    if (doc.activeElement !== q.name) q.name.value = ed.draft.name;
    renderLayouts();
    renderSlots();
    renderOptions();
    renderPreview();
    syncLive();
    q.save.textContent = isNew() ? "Create board" : "Save board";
    q.save.disabled = !dirty();
    q.del.hidden = isNew();
    const showButton = `Show on ${label} now`;
    q.show.textContent = showButton;
    q.show.prepend(icon(doc, ICONS.play));
    q.show.disabled = isNew() || dirty();
    renderShowText();
    syncDirty();
  }

  function renderShowText() {
    let text;
    if (isNew() || (ed.draft && dirty())) text = "Save the board first, then show it on the frame.";
    else text = showText.text(ed.frame, nowMs(), editorHoldLine());
    q.showText.textContent = text;
  }

  function renderPreview() {
    const label = deps.frameLabel(ed.frame);
    if (liveShowing()) {
      q.live.hidden = false;
      q.preview.hidden = true;
      q.live.classList.toggle("is-loading", liveState.phase === "loading");
      if (liveState.url && q.liveImg.src !== liveState.url) q.liveImg.src = liveState.url;
      q.liveImg.alt = altText();
      const o = shownLayoutMatches() ? slotOutline(ed.draft.layout, ed.sel) : null;
      q.outline.hidden = !o;
      if (o) {
        q.outline.style.left = `${o.left}%`;
        q.outline.style.top = `${o.top}%`;
        q.outline.style.width = `${o.width}%`;
        q.outline.style.height = `${o.height}%`;
      }
      const notes = liveState.notes || [];
      q.pvNote.textContent = [`This is how ${label} will draw it now, with the house's live data.`, ...notes].join(" ");
      return;
    }
    q.live.hidden = true;
    q.preview.hidden = false;
    preview.update(ed.draft, { selected: ed.sel, printerState: ed.printerState, onPick: pick });
    q.pvNote.textContent = standLabel || previewNote(label);
  }

  function renderLayouts() {
    q.layouts.replaceChildren();
    for (const layout of Object.keys(LAYOUT_NAMES)) {
      const b = make(doc, "button", "bd-layout");
      b.type = "button";
      b.setAttribute("aria-pressed", String(ed.draft.layout === layout));
      b.append(miniLayout(doc, layout), doc.createTextNode(LAYOUT_NAMES[layout]));
      b.addEventListener("click", () => {
        ed.draft = changeLayout(ed.draft, layout);
        ed.sel = 0;
        touched();
      });
      q.layouts.append(b);
    }
    q.layoutNote.textContent = `${ed.draft.slots.length} slots. Changing layout keeps blocks that still fit.`;
  }

  function renderSlots() {
    q.slots.replaceChildren();
    ed.draft.slots.forEach((slot, i) => {
      const choice = slotChoices(ed.draft.layout, i);
      const row = make(doc, "div", i === ed.sel ? "bd-slot is-sel" : "bd-slot");
      const name = make(doc, "div", "bd-slot-name");
      name.append(doc.createTextNode(`Slot ${i + 1}`), make(doc, "br"), make(doc, "span", "bd-sub", choice.size));
      const select = make(doc, "select", "select");
      select.setAttribute("aria-label", `Slot ${i + 1} block`);
      const empty = make(doc, "option", "", "Empty");
      empty.value = "";
      select.append(empty);
      for (const block of choice.blocks) {
        const o = make(doc, "option", "", BLOCK_NAMES[block]);
        o.value = block;
        select.append(o);
      }
      select.value = slot ? slot.block : "";
      select.addEventListener("change", () => {
        ed.draft.slots[i] = select.value ? { block: select.value, options: defaultOptions(select.value) } : null;
        ed.sel = i;
        touched();
      });
      select.addEventListener("focus", () => {
        if (ed.sel !== i) {
          ed.sel = i;
          renderOptions();
          renderPreview();
          for (const [n, r] of [...q.slots.children].entries()) r.classList.toggle("is-sel", n === i);
        }
      });
      row.append(name, select);
      q.slots.append(row);
    });
  }

  function renderOptions() {
    q.options.replaceChildren();
    const slot = ed.draft.slots[ed.sel];
    const choice = slotChoices(ed.draft.layout, ed.sel);
    const head = make(doc, "h2", "bd-title", `Slot ${ed.sel + 1}: ${slot ? BLOCK_NAMES[slot.block] : "Empty"}`);
    q.options.append(head);
    const note = (text) => q.options.append(make(doc, "p", "settings-note", text));
    if (!slot) {
      note(`Choose a block for this ${choice.size} slot.${choice.note ? ` ${choice.note}` : ""}`);
      return;
    }
    if (slot.block === "calendar") return calendarOptions(slot, choice, note);
    if (slot.block === "printer") return printerOptions(slot, note);
    if (slot.block === "claude") return note("Shows the 5-hour and weekly limits, percent used and when each resets. No options.");
    note("No options for this block.");
  }

  function calendarOptions(slot, choice, note) {
    const loader = deps.calendarLoader;
    // One read when the editor opens; a failure is remembered and only Try again reads again.
    loader.ensure(renderOptions);
    const { rows, error, loading } = loader.state();
    q.options.append(make(doc, "div", "field-label", "Which calendars"));
    if (error) {
      note(error);
      const again = make(doc, "button", "link-btn", "Try again");
      again.type = "button";
      again.addEventListener("click", () => {
        loader.retry(renderOptions);
        renderOptions();
      });
      q.options.append(again);
      return;
    }
    if (!rows || loading) {
      note("Looking for calendars.");
      return;
    }
    if (rows.length === 0) {
      note("No calendars added yet.");
      const link = make(doc, "a", "link-btn", "Add one under Settings");
      link.href = "#settings";
      q.options.append(link);
      return;
    }
    const all = slot.options.calendars === null;
    const allBox = checkRow("All calendars", all, (checked) => {
      slot.options = { calendars: checked ? null : rows.map((r) => r.id) };
      touched();
    });
    q.options.append(allBox);
    for (const row of rows) {
      const on = all || slot.options.calendars.includes(row.id);
      const box = checkRow(rowLabel(row), on, (checked) => {
        const set = new Set(slot.options.calendars === null ? rows.map((r) => r.id) : slot.options.calendars);
        if (checked) set.add(row.id);
        else set.delete(row.id);
        slot.options = { calendars: rows.map((r) => r.id).filter((id) => set.has(id)) };
        touched();
      });
      box.querySelector("input").disabled = all;
      q.options.append(box);
    }
    note(`Shows the next ${choice.size === "wide" ? 3 : 5} events, merged by time.`);
  }

  function checkRow(text, checked, onChange) {
    const label = make(doc, "label", "bd-check");
    const input = make(doc, "input");
    input.type = "checkbox";
    input.checked = checked;
    input.addEventListener("change", () => onChange(input.checked));
    label.append(input, doc.createTextNode(text));
    return label;
  }

  function printerOptions(slot, note) {
    const field = make(doc, "label", "bd-field");
    field.append(make(doc, "span", "field-label", "Printer"));
    const select = make(doc, "select", "select");
    const any = make(doc, "option", "", "Whichever is printing");
    any.value = "";
    select.append(any);
    if (slot.options.printer) {
      const named = make(doc, "option", "", "The printer chosen before");
      named.value = slot.options.printer;
      select.append(named);
    }
    select.value = slot.options.printer || "";
    select.addEventListener("change", () => {
      slot.options = { printer: select.value || null };
      touched();
    });
    field.append(select);
    q.options.append(field);
    note("Live from the printer: idle, printing (percent and time left), paused, finished, or failed. A failed print redraws the frame at once.");
    // The live picture uses the printer as it really is, so the chooser is for the stand-in only.
    if (liveShowing()) return;
    q.options.append(make(doc, "div", "field-label", "Preview this state"));
    const seg = make(doc, "div", "seg");
    seg.setAttribute("role", "group");
    seg.setAttribute("aria-label", "Preview this state");
    for (const state of PRINTER_STATES) {
      const b = make(doc, "button", "seg-btn", state[0].toUpperCase() + state.slice(1));
      b.type = "button";
      b.setAttribute("aria-pressed", String(ed.printerState === state));
      b.addEventListener("click", () => {
        ed.printerState = state;
        renderOptions();
        renderPreview();
      });
      seg.append(b);
    }
    q.options.append(seg);
    note("Small slots show state, percent and time left. Wide and large slots add the print name.");
  }

  // The draft changed: redraw everything that shows it.
  function touched() {
    showError("");
    render();
  }

  // ---- actions ---------------------------------------------------------------- //

  async function save() {
    showError("");
    const check = checkBoard(ed.draft);
    if (!check.ok) {
      showError(check.error);
      return;
    }
    q.save.disabled = true;
    const out = await saveBoard(ed.draft, deps.post);
    if (!out.ok) {
      showError(out.message);
      q.save.disabled = !dirty();
      return;
    }
    const wasNew = isNew();
    await deps.refreshControl();
    ed.draft = clone(out.board);
    ed.base = JSON.stringify(ed.draft);
    setStatus("Saved");
    if (wasNew) {
      ed.boardId = out.board.id;
      ed.key = `${ed.frame}/${out.board.id}`;
      deps.navigate(boardEditorHash(ed.frame, out.board.id), { replace: true });
    }
    render();
  }

  function askDelete() {
    const c = control();
    const frames = {};
    const labels = {};
    for (const [id, f] of Object.entries(c.frames)) {
      frames[id] = f;
      labels[id] = deps.frameLabel(id);
    }
    const usage = usageOf(ed.boardId, frames, labels);
    q.ask.replaceChildren();
    q.ask.hidden = false;
    const warning = deleteWarning(ed.draft.name, usage);
    const row = make(doc, "div", "bd-row");
    const cancel = make(doc, "button", "btn btn-ghost bd-btn", warning ? "Got it" : "Cancel");
    cancel.type = "button";
    cancel.addEventListener("click", () => {
      q.ask.hidden = true;
    });
    if (warning) {
      q.ask.append(make(doc, "p", "", warning));
    } else {
      q.ask.append(make(doc, "p", "", `Delete ${ed.draft.name}? This cannot be undone.`));
      const go = make(doc, "button", "btn bd-btn", "Delete");
      go.type = "button";
      go.addEventListener("click", async () => {
        go.disabled = true;
        const out = await deleteBoard({ id: ed.boardId, name: ed.draft.name }, usage, deps.post);
        if (!out.ok) {
          q.ask.hidden = true;
          showError(out.message);
          return;
        }
        await deps.refreshControl();
        discard();
        deps.navigate(`#frame/${ed.frame}`, { replace: false });
      });
      row.append(go);
    }
    row.append(cancel);
    q.ask.append(row);
  }

  async function showNow() {
    showText.reset();
    showError("");
    const result = await deps.sendShowBoard(ed.frame, ed.boardId);
    if (result && !result.ok) {
      showError(result.error);
    } else if (result) {
      const hold = result.data && result.data.command ? result.data.command.hold_until : null;
      showText.sent(ed.frame, editorSentLine(), hold ? Date.parse(hold) : null);
    }
    renderShowText();
  }

  function wire() {
    q.name.addEventListener("input", () => {
      if (!ed || !ed.draft) return;
      ed.draft.name = q.name.value;
      showError("");
      q.save.disabled = !dirty();
      q.show.disabled = isNew() || dirty();
      renderShowText();
      syncDirty();
    });
    q.save.addEventListener("click", save);
    q.del.addEventListener("click", askDelete);
    q.show.addEventListener("click", showNow);
    q.liveImg.addEventListener("error", () => {
      if (!ed || !live || !liveShowing()) return;
      live.broken();
    });
    q.liveImg.addEventListener("click", (ev) => {
      if (!ed || !ed.draft) return;
      const rect = q.liveImg.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      if (!liveShowing() || !shownLayoutMatches()) return;
      const i = slotAt(shownDraft().layout, (ev.clientX - rect.left) / rect.width, (ev.clientY - rect.top) / rect.height);
      if (i !== null) pick(i);
    });
  }

  // Leaving with unsaved changes: ask first. Nothing is lost until the owner says Discard.
  function askLeave(target) {
    if (!ed || !dirty()) {
      deps.navigate(target, { replace: false });
      return;
    }
    q.leave.replaceChildren();
    q.leave.append(make(doc, "p", "", "Discard changes? This board has changes that are not saved."));
    const row = make(doc, "div", "bd-row");
    const go = make(doc, "button", "btn bd-btn", "Discard");
    go.type = "button";
    go.addEventListener("click", () => {
      discard();
      deps.navigate(target, { replace: false });
    });
    const keep = make(doc, "button", "btn btn-ghost bd-btn", "Keep editing");
    keep.type = "button";
    keep.addEventListener("click", () => {
      q.leave.hidden = true;
    });
    row.append(go, keep);
    q.leave.append(row);
    q.leave.hidden = false;
    keep.focus();
  }

  // Drop the unsaved changes: the draft goes back to what was last saved.
  function discard() {
    if (ed && ed.draft) ed.draft = JSON.parse(ed.base);
    q.leave.hidden = true;
    syncDirty();
  }

  return {
    wire,
    open,
    close() {
      stopLive();
      ed = null;
      syncDirty();
    },
    // The same draft again (the page's minute timer), so the tiles and the clock move on.
    refresh() {
      if (!deps.transport || !ed || !ed.draft) return;
      askLive(draftKey(ed.draft));
    },
    // The editor is showing (a board named by the hash), so the page leaves it be.
    active: () => ed !== null,
    here: () => (ed ? { frame: ed.frame, board: ed.boardId } : null),
    hasUnsaved: () => Boolean(ed && dirty()),
    askLeave,
    discard,
    onChange(view) {
      showText.onChange(view);
      if (ed && ed.draft) renderShowText();
    },
  };
}
