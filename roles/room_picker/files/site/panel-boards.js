// The wall panel's Boards screen (More > Frames > Boards). Tap a board to choose it, then
// Pin, Show now or Unpin; a tap alone never pins. Rules are in panel-boards-model.js and
// the request flows are the page's own (boards-flows.js); this file only draws and wires.
// The panel never edits a board or a schedule (phones and desktops do).
import { createBoardPreview } from "./board-preview.js";
import { pinBoard } from "./boards-flows.js";
import { boardsView, panelSentLine, showNowEnded, showNowText } from "./panel-boards-model.js";
import { button, el, setText } from "./panel-dom.js";

export function createBoardsScreen(panel) {
  const host = panel.host;
  const node = el("section", "p-boards");
  const line = el("div", "p-boards-line");
  line.setAttribute("role", "status");
  line.setAttribute("aria-live", "polite");
  const list = el("div", "p-boards-list");
  const actions = el("div", "p-boards-actions");
  const pinBtn = button("p-boards-btn p-accent", "Pin", () => pin());
  const showBtn = button("p-boards-btn", "Show now", () => showNow());
  const unpinBtn = button("p-boards-btn", "Unpin", () => unpin());
  actions.append(pinBtn, showBtn, unpinBtn);
  node.append(line, list, actions);

  let sent = null; // { frame, text, until } after a Show now the frame accepted
  let sawChange = false; // a board change was on the way at the last render
  let selected = null;
  let error = null;
  let busy = false;
  let orderKey = "";
  const rowNodes = new Map(); // board id -> { b, name, sub, preview, key }

  function info() {
    return host.boardsInfo();
  }
  function view() {
    return boardsView({ ...info(), selected, now: host.now() });
  }

  async function showNow() {
    const v = view();
    if (!v.showNow.enabled || busy) return;
    const { frame, frameLabel } = info();
    busy = true;
    error = null;
    sent = null;
    const result = await host.showBoard(selected);
    busy = false;
    if (result && !result.ok) {
      error = result.error || "That board cannot be shown.";
    } else if (result) {
      const hold = result.data && result.data.command ? result.data.command.hold_until : null;
      sent = { frame, text: panelSentLine(frameLabel, hold, host.clock), until: hold ? Date.parse(hold) : null };
    }
    render();
  }

  async function pin() {
    const v = view();
    if (!v.pin.enabled || busy) return;
    busy = true;
    error = null;
    const out = await pinBoard(info().frame, selected, "forever", host.post);
    busy = false;
    if (out.ok) sent = null;
    else error = out.message;
    await host.refreshControl();
    render();
  }

  async function unpin() {
    if (!view().unpin.enabled || busy) return;
    busy = true;
    error = null;
    const out = await host.unpin();
    busy = false;
    if (out && out.ok === false) error = out.error || "The frame could not be unpinned.";
    else sent = null;
    render();
  }

  // A row is a div role=button, not a button: its preview is made of divs, which a button
  // may not hold. The same nodes are kept for a board across list changes.
  function makeRow(id) {
    const choose = () => {
      selected = id;
      error = null;
      render();
    };
    const b = el("div", "p-brow");
    b.setAttribute("role", "button");
    b.setAttribute("tabindex", "0");
    b.addEventListener("click", choose);
    b.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        if (event.preventDefault) event.preventDefault();
        choose();
      }
    });
    const thumb = el("span", "p-brow-thumb");
    const text = el("span", "p-brow-text");
    const name = el("span", "p-brow-name");
    const sub = el("span", "p-brow-line");
    text.append(name, sub);
    b.append(thumb, text);
    return { b, name, sub, preview: createBoardPreview(document, thumb, window), key: "" };
  }

  function syncRows(rows) {
    const keep = new Set(rows.map((r) => r.id));
    for (const id of [...rowNodes.keys()]) if (!keep.has(id)) rowNodes.delete(id);
    for (const row of rows) {
      let n = rowNodes.get(row.id);
      if (!n) {
        n = makeRow(row.id);
        rowNodes.set(row.id, n);
      }
      const key = JSON.stringify(row.board);
      if (key !== n.key) {
        n.key = key;
        n.preview.update(row.board);
      }
    }
    const order = rows.map((r) => r.id).join("|");
    if (order !== orderKey) {
      orderKey = order;
      const top = list.scrollTop;
      list.replaceChildren(...rows.map((r) => rowNodes.get(r.id).b));
      list.scrollTop = top;
    }
  }

  function render() {
    const { frame } = info();
    const v = view();
    if (!v.visible) return;
    syncRows(v.rows);
    for (const row of v.rows) {
      const n = rowNodes.get(row.id);
      setText(n.name, row.name);
      setText(n.sub, row.line);
      n.b.dataset.selected = row.selected ? "true" : "false";
      n.b.dataset.pinned = row.pinned ? "true" : "false";
      n.b.setAttribute("aria-pressed", row.selected ? "true" : "false");
    }
    const change = host.frameChange();
    const boardChange = Boolean(change) && change.action === "show_board";
    // The Sent line belongs to the change in flight: it ends when the change ends, or
    // goes away without one (a render that missed the short "done" window).
    if (showNowEnded(change) || (sawChange && !boardChange)) sent = null;
    sawChange = boardChange;
    const text = error || showNowText({ sent, view: change, frame, now: host.now(), fallback: v.line });
    setText(line, text);
    line.dataset.tone = error ? "warn" : "ok";
    setText(pinBtn, v.pin.label);
    setText(showBtn, v.showNow.label);
    setText(unpinBtn, v.unpin.label);
    pinBtn.disabled = busy || !v.pin.enabled;
    showBtn.disabled = busy || !v.showNow.enabled;
    unpinBtn.disabled = busy || !v.unpin.enabled;
  }

  panel.register("boards", node, render);
}
