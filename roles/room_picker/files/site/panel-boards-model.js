// The wall panel's Boards screen, pure: which boards are listed, which buttons work and
// what the line says. The panel only chooses a board and pins or shows it. It never edits
// boards, schedules, the gap or calendars (phones and desktops do). panel-boards.js draws.
import { LIMITS } from "./boards-model.js";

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
export function boardsView({ control, frame, frameLabel, offline, selected }) {
  const entry = control && control.available && control.boardsAvailable && control.frames ? control.frames[frame] : null;
  if (!entry || offline) {
    return { visible: false, rows: [], pin: { enabled: false }, showNow: { enabled: false }, unpin: { enabled: false }, line: "" };
  }
  const boards = Array.isArray(control.boards) ? control.boards : [];
  const chosen = selectedBoard(selected, boards);
  const pin = entry.pin && entry.pin.what === "board" ? entry.pin : null;
  const pinnedId = pin ? pin.board : null;
  const nameOf = (id) => {
    const found = boards.find((b) => b.id === id);
    return found ? found.name : "a board";
  };
  const rows = boards.map((b) => {
    const pinned = b.id === pinnedId;
    const isChosen = b.id === chosen;
    return {
      id: b.id,
      name: b.name,
      board: b,
      selected: isChosen,
      pinned,
      line: pinned ? `Pinned on ${frameLabel}` : isChosen ? "Chosen" : "Tap to choose",
    };
  });
  let line = "Tap a board, then Pin or Show now.";
  if (boards.length === 0) line = "No boards yet. Make one on a phone.";
  else if (chosen) line = `${nameOf(chosen)} is chosen. Pin it or show it now.`;
  if (pin && (!chosen || chosen === pinnedId)) line = `Pinned: ${nameOf(pinnedId)}. The frame keeps it until you unpin.`;
  return {
    visible: true,
    rows,
    pin: { enabled: Boolean(chosen) && chosen !== pinnedId },
    showNow: { enabled: Boolean(chosen) },
    unpin: { enabled: Boolean(pin) },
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
