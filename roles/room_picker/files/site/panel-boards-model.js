// The wall panel's Boards screen, pure: which boards are listed, which buttons work and
// what the line says. The panel only chooses a board and pins or shows it. It never edits
// boards, schedules, the gap or calendars (phones and desktops do). panel-boards.js draws.
import { LIMITS } from "./boards-model.js";
import { pinSummary } from "./rooms-model.js";

// The chosen board id, or null when it is not (or no longer) one of the boards.
export function selectedBoard(selected, boards) {
  return Array.isArray(boards) && boards.some((b) => b.id === selected) ? selected : null;
}

// After a Show now was accepted: where the hold ends, as a clock time when the reply has one.
export function panelSentLine(frameLabel, holdUntilIso, clock) {
  const end = holdUntilIso && clock ? clock(holdUntilIso) : null;
  const hold = end ? `held until ${end}` : `held for ${LIMITS.holdMinutes} minutes`;
  return `Sent. ${frameLabel} shows it within about 25 seconds, ${hold}.`;
}

// `control` is the parsed frame-control document (or null). The section is hidden when the
// document is missing, has no boards key, does not list the frame, or the frame is offline.
// `now` (ms) decides whether a timed pin is still live, by the page's own `pinSummary` rule.
export function boardsView({ control, frame, frameLabel, offline, selected, now }) {
  const entry = control && control.available && control.boardsAvailable && control.frames ? control.frames[frame] : null;
  if (!entry || offline) {
    const off = { enabled: false, label: "" };
    return { visible: false, rows: [], pin: off, showNow: off, unpin: off, line: "" };
  }
  const boards = Array.isArray(control.boards) ? control.boards : [];
  const chosen = selectedBoard(selected, boards);
  const names = Object.fromEntries(boards.map((b) => [b.id, b.name]));
  // Any live pin (a picture, weather, a board) is shown and can be removed; an expired one is none.
  const pinText = pinSummary(entry.pin, now, names);
  const live = pinText ? entry.pin : null;
  const boardPin = live && live.what === "board" ? live : null;
  const pinnedId = boardPin ? boardPin.board : null;
  const timed = Boolean(boardPin) && boardPin.until !== null && boardPin.until !== undefined;
  const nameOf = (id) => names[id] || "a board";
  const rows = boards.map((b) => {
    const pinned = b.id === pinnedId;
    return {
      id: b.id,
      name: b.name,
      board: b,
      selected: b.id === chosen,
      pinned,
      line: pinned ? `Pinned on ${frameLabel}` : b.id === chosen ? "Chosen" : "Tap to choose",
    };
  });
  let line = `Tap a board for ${frameLabel}, then Pin or Show now.`;
  if (boards.length === 0) line = "No boards yet. Make one on a phone.";
  else if (chosen && live && chosen !== pinnedId) line = `${nameOf(chosen)} is chosen. Pinning it to ${frameLabel} replaces what is pinned there.`;
  else if (chosen && !live) line = `${nameOf(chosen)} is chosen. Pin it to ${frameLabel} or show it there now.`;
  else if (live) line = `${pinText}.`;
  return {
    visible: true,
    rows,
    pin: { enabled: Boolean(chosen) && (chosen !== pinnedId || timed), label: `Pin to ${frameLabel}` },
    showNow: { enabled: Boolean(chosen), label: `Show now on ${frameLabel}` },
    unpin: { enabled: Boolean(live), label: `Unpin from ${frameLabel}` },
    line,
  };
}

// Whether the Boards route stays: yes until the first read of the frames finishes (so a
// reload on the Boards screen is not sent back to Frames while data loads), then as the
// view says.
export function boardsRouteVisible(input) {
  return !input.probed || boardsView({ ...input, selected: null }).visible;
}

const ENDED = ["failed", "timeout", "done"];

// The line under the list while a board is on its way. `sent` is { frame, text, until } from
// the accepted Show now. The sent line (it carries the 25 seconds and the hold end time) stays
// up while the frame is still changing; a failure, a timeout or the confirmation say their own
// words. A change that is not a board (Next, Back) is not this screen's business.
export function showNowText({ sent, view, frame, now, fallback }) {
  const board = view && view.action === "show_board" ? view : null;
  if (board && ENDED.includes(board.phase)) return board.text;
  if (sent && sent.frame === frame && (sent.until === null || now < sent.until)) return sent.text;
  if (board) return board.text;
  return fallback;
}

export function showNowEnded(view) {
  return Boolean(view) && view.action === "show_board" && ENDED.includes(view.phase);
}
