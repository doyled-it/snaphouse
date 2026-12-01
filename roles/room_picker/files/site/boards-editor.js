// The board editor, a view of the Frame tab at #frame/<id>/boards/<board>. Name, layout,
// one block per slot (only blocks that fit that slot), the options of the chosen slot, a
// live preview, and Save, Delete and Show now. The rules are in boards-model.js, the flows
// in boards-flows.js and the drawing of the preview in board-preview.js.
import { LAYOUT_RECTS } from "./board-layouts.js";
import { createBoardPreview } from "./board-preview.js";
import { PREVIEW_NOTE, PRINTER_STATES } from "./board-preview-model.js";
import { deleteBoard, holdLine, saveBoard, sentLine } from "./boards-flows.js";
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
  };
  const preview = createBoardPreview(doc, q.preview, deps.window);

  let ed = null; // the board being edited
  let changeView = null;
  let sentText = null;
  let statusTimer = null;

  const control = () => deps.getControl();
  const dirty = () => ed && ed.draft && JSON.stringify(ed.draft) !== ed.base;
  const isNew = () => ed && ed.boardId === "new";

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

  // Start (or keep) editing what the hash names. The draft is taken from the hub's board
  // once, so a later poll never overwrites what is being typed.
  function open(view) {
    const key = `${view.frame}/${view.board}`;
    // Already editing this board: a poll of the frame-control document never redraws it.
    if (ed && ed.key === key && ed.draft) return;
    if (!ed || ed.key !== key) {
      ed = { key, frame: view.frame, boardId: view.board, draft: null, base: "", sel: 0, printerState: "printing", askDelete: false, calendars: null, calendarsError: null };
      sentText = null;
      showError("");
      q.ask.hidden = true;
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

  function loadCalendarsOnce() {
    if (ed.calendars || ed.calendarsLoading) return;
    ed.calendarsLoading = true;
    const key = ed.key;
    deps.loadCalendars().then((out) => {
      if (!ed || ed.key !== key) return;
      ed.calendarsLoading = false;
      if (out.ok) ed.calendars = out.rows;
      else ed.calendarsError = out.message;
      renderOptions();
    });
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
    q.pvNote.textContent = PREVIEW_NOTE;
    q.save.textContent = isNew() ? "Create board" : "Save board";
    q.save.disabled = !dirty();
    q.del.hidden = isNew();
    const showButton = `Show on ${label} now`;
    q.show.textContent = showButton;
    q.show.prepend(icon(doc, ICONS.play));
    q.show.disabled = isNew() || dirty();
    renderShowText();
  }

  function renderShowText() {
    let text = holdLine(deps.frameLabel(ed.frame));
    if (isNew() || (ed.draft && dirty())) text = "Save the board first, then show it on the frame.";
    else if (sentText && sentText.frame === ed.frame) text = sentText.text;
    if (changeView && changeView.board && !dirty()) text = changeView.text;
    q.showText.textContent = text;
  }

  function renderPreview() {
    preview.update(ed.draft, {
      selected: ed.sel,
      printerState: ed.printerState,
      onPick: (i) => {
        ed.sel = i;
        renderSlots();
        renderOptions();
        renderPreview();
      },
    });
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
    loadCalendarsOnce();
    q.options.append(make(doc, "div", "field-label", "Which calendars"));
    if (ed.calendarsError) {
      note(ed.calendarsError);
      return;
    }
    if (!ed.calendars) {
      note("Looking for calendars.");
      return;
    }
    if (ed.calendars.length === 0) {
      note("No calendars added yet.");
      const link = make(doc, "a", "link-btn", "Add one under Settings");
      link.href = "#settings";
      q.options.append(link);
      return;
    }
    const all = slot.options.calendars === null;
    const allBox = checkRow("All calendars", all, (checked) => {
      slot.options = { calendars: checked ? null : ed.calendars.map((r) => r.id) };
      touched();
    });
    q.options.append(allBox);
    for (const row of ed.calendars) {
      const on = all || slot.options.calendars.includes(row.id);
      const box = checkRow(rowLabel(row), on, (checked) => {
        const set = new Set(slot.options.calendars === null ? ed.calendars.map((r) => r.id) : slot.options.calendars);
        if (checked) set.add(row.id);
        else set.delete(row.id);
        slot.options = { calendars: ed.calendars.map((r) => r.id).filter((id) => set.has(id)) };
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
        deps.navigate(`#frame/${ed.frame}`, { replace: false });
      });
      row.append(go);
    }
    row.append(cancel);
    q.ask.append(row);
  }

  async function showNow() {
    sentText = null;
    showError("");
    const result = await deps.sendShowBoard(ed.frame, ed.boardId);
    if (result && !result.ok) {
      showError(result.error);
    } else if (result) {
      const hold = result.data && result.data.command ? result.data.command.hold_until : null;
      sentText = { frame: ed.frame, text: sentLine(deps.frameLabel(ed.frame), hold, deps.clock) };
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
    });
    q.save.addEventListener("click", save);
    q.del.addEventListener("click", askDelete);
    q.show.addEventListener("click", showNow);
  }

  return {
    wire,
    open,
    close() {
      ed = null;
    },
    // The editor is showing (a board named by the hash), so the page leaves it be.
    active: () => ed !== null,
    hasUnsaved: () => Boolean(ed && dirty()),
    onChange(view) {
      changeView = view && view.action === "show_board" ? { ...view, board: true } : null;
      if (ed && ed.draft) renderShowText();
    },
  };
}
