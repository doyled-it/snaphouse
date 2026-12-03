// Draws a board preview into an element: the frame's 800 by 480 stage, scaled to fit the
// element's width. What each tile shows comes from board-preview-model.js; this only builds
// the nodes. Tapping a tile calls `onPick(index)` when given.
import { STAGE } from "./board-layouts.js";
import { boardTiles } from "./board-preview-model.js";

const COLORS = { blue: "#1b3dd6", yellow: "#f2d21b", green: "#1d9a3f" };

function el(doc, tag, className, text) {
  const node = doc.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function drawView(doc, tile) {
  const v = tile.view;
  const box = el(doc, "div", "bp-body");
  if (v.strip) {
    box.append(el(doc, "div", "bp-strip", v.strip));
  } else {
    box.append(el(doc, "div", "bp-title", v.title));
  }
  if (v.events.length) {
    const list = el(doc, "div", `bp-events bp-${v.layout}`);
    for (const ev of v.events) {
      const row = el(doc, "div", ev.next ? "bp-ev is-next" : "bp-ev");
      row.append(el(doc, "b", "", ev.time), el(doc, "span", "", ev.title));
      list.append(row);
    }
    box.append(list);
  }
  if (v.rows.length) {
    const list = el(doc, "div", `bp-rows bp-${v.layout}`);
    for (const r of v.rows) {
      const row = el(doc, "div", "bp-row");
      row.append(el(doc, "div", "bp-big", `${r.label} ${r.pct}%`), el(doc, "div", "bp-small", `resets ${r.resets}`));
      const bar = el(doc, "div", "bp-bar");
      const fill = el(doc, "i");
      fill.style.width = `${r.pct}%`;
      fill.style.background = "#1b3dd6";
      bar.append(fill);
      if (v.layout !== "across") row.append(bar);
      list.append(row);
    }
    box.append(list);
  }
  const stack = el(doc, "div", `bp-lines bp-${v.layout}`);
  for (const line of v.lines) {
    const node = el(doc, "div", `bp-line bp-${line.weight}`, line.text);
    node.style.fontSize = `${line.size}px`;
    stack.append(node);
  }
  if (v.lines.length) box.append(stack);
  if (v.bar) {
    const bar = el(doc, "div", "bp-bar");
    const fill = el(doc, "i");
    fill.style.width = `${v.bar.pct}%`;
    fill.style.background = COLORS[v.bar.color] || COLORS.blue;
    bar.append(fill);
    box.append(bar);
  }
  return box;
}

// opts: { selected, printerState, stale, onPick, label }. Returns { update(board, opts) }.
export function createBoardPreview(doc, host, win) {
  const wrap = el(doc, "div", "bp-wrap");
  const stage = el(doc, "div", "bp-stage");
  stage.style.width = `${STAGE.w}px`;
  stage.style.height = `${STAGE.h}px`;
  wrap.append(stage);
  host.replaceChildren(wrap);

  function fit() {
    const width = wrap.clientWidth || STAGE.w;
    stage.style.transform = `scale(${width / STAGE.w})`;
  }
  if (win && typeof win.ResizeObserver === "function") {
    new win.ResizeObserver(fit).observe(wrap);
  }

  function update(board, opts = {}) {
    stage.replaceChildren();
    for (const tile of boardTiles(board, opts)) {
      const node = el(doc, opts.onPick ? "button" : "div", "bp-tile");
      if (opts.onPick) node.type = "button";
      node.style.left = `${tile.x}px`;
      node.style.top = `${tile.y}px`;
      node.style.width = `${tile.w}px`;
      node.style.height = `${tile.h}px`;
      if (tile.selected) node.classList.add("is-sel");
      if (tile.empty) {
        node.classList.add("is-empty");
        node.append(el(doc, "span", "bp-empty", tile.label));
      } else {
        if (tile.view.tone === "fail") node.classList.add("is-fail");
        if (tile.view.edge === "green") node.classList.add("is-done");
        node.append(drawView(doc, tile));
      }
      if (opts.onPick) {
        node.setAttribute("aria-label", tile.empty ? `Slot ${tile.index + 1}, empty` : `Slot ${tile.index + 1}, ${tile.view.title}`);
        node.addEventListener("click", () => opts.onPick(tile.index));
      }
      stage.append(node);
    }
    fit();
  }
  return { update, fit };
}
