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
  let selected = null;
  let error = null;
  let busy = false;
  let rowsKey = "";
  const rowNodes = new Map();

  function info() {
    return host.boardsInfo();
  }
  function view() {
    return boardsView({ ...info(), selected });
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
    if (!out.ok) error = out.message;
    await host.refreshControl();
    render();
  }

  async function unpin() {
    if (!view().unpin.enabled || busy) return;
    busy = true;
    error = null;
    await host.unpin();
    busy = false;
    render();
  }

  function build(rows) {
    list.replaceChildren();
    rowNodes.clear();
    for (const row of rows) {
      const b = button("p-brow", "", () => {
        selected = row.id;
        error = null;
        render();
      });
      const thumb = el("span", "p-brow-thumb");
      const text = el("span", "p-brow-text");
      const name = el("span", "p-brow-name");
      const sub = el("span", "p-brow-line");
      text.append(name, sub);
      b.append(thumb, text);
      list.appendChild(b);
      createBoardPreview(document, thumb, window).update(row.board);
      rowNodes.set(row.id, { b, name, sub });
    }
  }

  function render() {
    const { frame } = info();
    const v = view();
    if (!v.visible) return;
    const key = JSON.stringify(v.rows.map((r) => r.board));
    if (key !== rowsKey) {
      rowsKey = key;
      build(v.rows);
    }
    for (const row of v.rows) {
      const n = rowNodes.get(row.id);
      setText(n.name, row.name);
      setText(n.sub, row.line);
      n.b.dataset.selected = row.selected ? "true" : "false";
      n.b.dataset.pinned = row.pinned ? "true" : "false";
      n.b.setAttribute("aria-pressed", row.selected ? "true" : "false");
    }
    const change = host.frameChange();
    const text = error || showNowText({ sent, view: change, frame, now: host.now(), fallback: v.line });
    if (showNowEnded(change)) sent = null;
    setText(line, text);
    line.dataset.tone = error ? "warn" : "ok";
    pinBtn.disabled = busy || !v.pin.enabled;
    showBtn.disabled = busy || !v.showNow.enabled;
    unpinBtn.disabled = busy || !v.unpin.enabled;
  }

  panel.register("boards", node, render);
}
