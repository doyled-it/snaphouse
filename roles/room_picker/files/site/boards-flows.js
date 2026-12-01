// The request flows behind the Boards section. Pure of the DOM: the transport (`post`),
// the timers and the clock are passed in. Every write carries the hub's own sentence back
// when it refuses, and a write the page's own rules already refuse is never sent.
import { createAutosave } from "./autosave-queue.js";
import {
  LIMITS,
  boardBody,
  checkBoard,
  checkEntry,
  deleteBody,
  deleteWarning,
  pinBoardBody,
  scheduleBody,
} from "./boards-model.js";

// `post(path, body)` resolves { ok, data } or { ok:false, status?, error }.

export async function saveBoard(draft, post) {
  const check = checkBoard(draft);
  if (!check.ok) return { ok: false, message: check.error };
  const result = await post("/api/frame/boards/save", boardBody(draft));
  if (!result.ok) return { ok: false, message: result.error };
  const board = result.data && result.data.board;
  if (!board || typeof board.id !== "string") return { ok: false, message: "The board did not save. Try again." };
  return { ok: true, board };
}

// A board a schedule or a pin uses cannot be deleted (the hub refuses, nothing cascades),
// so a used board is not sent: the page says where it is used.
export async function deleteBoard(board, usage, post) {
  const warning = deleteWarning(board.name, usage);
  if (warning) return { ok: false, message: warning };
  const body = deleteBody(board.id);
  if (!body) return { ok: false, message: "That board cannot be deleted." };
  const result = await post("/api/frame/boards/delete", body);
  return result.ok ? { ok: true } : { ok: false, message: result.error };
}

function scheduleResult(result) {
  if (!result.ok) return { ok: false, message: result.error };
  const data = result.data || {};
  return { ok: true, schedule: data.schedule, gap: data.gap_minutes, data };
}

// The whole schedule is replaced on every write; the gap is left out so it stays as stored.
async function putSchedule(ctx, schedule, gap, post) {
  const body = scheduleBody(ctx.frame, schedule, gap);
  if (!body) return { ok: false, message: "That frame is not one the page knows." };
  return scheduleResult(await post("/api/frame/schedule", body));
}

export async function addEntry(entry, ctx, post) {
  const check = checkEntry(entry, ctx);
  if (!check.ok) return { ok: false, message: check.error };
  return putSchedule(ctx, [...ctx.schedule, entry], undefined, post);
}

export async function removeEntry(entryId, ctx, post) {
  if (!ctx.schedule.some((e) => e.id === entryId)) return { ok: false, message: "That entry is already gone." };
  const out = await putSchedule(ctx, ctx.schedule.filter((e) => e.id !== entryId), undefined, post);
  return out.ok ? { ...out, undo: ctx.schedule } : out;
}

// Put a schedule back (Undo for a removal).
export async function restoreSchedule(ctx, schedule, post) {
  return putSchedule(ctx, schedule, undefined, post);
}

export async function pinBoard(frame, board, duration, post) {
  const body = pinBoardBody(frame, board, duration);
  if (!body) return { ok: false, message: "Pick a board to pin." };
  const result = await post("/api/frame/pin", body);
  return result.ok ? { ok: true, data: result.data } : { ok: false, message: result.error };
}

// The gap saves through one autosave queue per frame: a stepper tap writes at once, two
// quick taps make one write with the latest value, and a failure keeps it for Retry.
export function createGapSaver({ frame, schedule, post, onState, onResult, onError, setTimer, clearTimer }) {
  let failure = null;
  const queue = createAutosave({
    delayMs: 0,
    setTimer,
    clearTimer,
    onState,
    write: async (obj) => {
      const out = await putSchedule({ frame }, schedule(), obj.gap, post);
      if (!out.ok) {
        failure = out.message;
        onError(out.message);
        throw new Error(out.message);
      }
      if (failure !== null) {
        failure = null;
        onError(null);
      }
      onResult(out);
    },
  });
  return {
    set(gap) {
      queue.edit({ gap }, { delayMs: 0 });
    },
    retry: () => queue.retry(),
    flush: () => queue.flush(),
    seed: (gap) => queue.seed({ gap }),
  };
}

// ---- Show now text ------------------------------------------------------- //

export function holdLine() {
  return `The frame redraws within about 25 seconds, ignoring the minimum gap and quiet hours. It holds the board for ${LIMITS.holdMinutes} minutes, then the schedule carries on.`;
}

// After the command was accepted: where the hold ends, as a clock time when the reply has one.
export function sentLine(frameLabel, holdUntilIso, clock) {
  const end = holdUntilIso && clock ? clock(holdUntilIso) : null;
  const hold = end ? `hold it until ${end}` : `hold it for ${LIMITS.holdMinutes} minutes`;
  return `Sent. ${frameLabel} will show it within about 25 seconds and ${hold}, then the schedule resumes.`;
}
