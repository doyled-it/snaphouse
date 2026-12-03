// The request flows behind the Boards section. Pure of the DOM: the transport (`post`),
// the timers and the clock are passed in. Every write carries the hub's own sentence back
// when it refuses, and a write the page's own rules already refuse is never sent.
import { createAutosave } from "./autosave-queue.js";
import {
  LIMITS,
  boardBody,
  checkBoard,
  checkEntry,
  checkGap,
  deleteBody,
  deleteWarning,
  parseFrameBoards,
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

// ---- the schedule: one write at a time per frame ----------------------------- //

// The hub replaces a frame's whole schedule on every write, so a write built from a stale
// list would erase what an earlier write added. This writer runs the writes for one frame one
// at a time, builds each from the latest reply of the one before it (the page's last read
// only starts a run of writes), and checks every change with the page's own rules first.
// `base(frame)` gives { schedule, gap } as the page last read them. Other frames never wait.
export function createScheduleWriter({ post, base }) {
  const chains = new Map();
  const latest = new Map();
  const active = new Map();

  function run(frame, op) {
    const prior = chains.get(frame) || Promise.resolve();
    active.set(frame, (active.get(frame) || 0) + 1);
    const next = prior.then(async () => {
      try {
        const current = latest.get(frame) || base(frame);
        return await op(current);
      } finally {
        const left = active.get(frame) - 1;
        active.set(frame, left);
        if (left === 0) latest.delete(frame);
      }
    });
    chains.set(frame, next.catch(() => {}));
    return next;
  }

  async function put(frame, schedule, gap) {
    const body = scheduleBody(frame, schedule, gap);
    if (!body) return { ok: false, message: "That frame is not one the page knows." };
    const result = await post("/api/frame/schedule", body);
    if (!result.ok) return { ok: false, message: result.error };
    const data = result.data || {};
    const stored = Array.isArray(data.schedule) ? parseFrameBoards({ schedule: data.schedule, gap_minutes: data.gap_minutes }) : null;
    if (stored) latest.set(frame, { schedule: stored.schedule, gap: stored.gap });
    return { ok: true, schedule: stored ? stored.schedule : schedule, gap: stored ? stored.gap : gap, data };
  }

  return {
    add(frame, entry, boards) {
      return run(frame, async (cur) => {
        const check = checkEntry(entry, { boards, schedule: cur.schedule, gap: cur.gap });
        if (!check.ok) return { ok: false, message: check.error };
        return put(frame, [...cur.schedule, entry], undefined);
      });
    },
    remove(frame, id) {
      return run(frame, async (cur) => {
        const removed = cur.schedule.find((e) => e.id === id);
        if (!removed) return { ok: false, message: "That entry is already gone." };
        const out = await put(frame, cur.schedule.filter((e) => e.id !== id), undefined);
        return out.ok ? { ...out, removed } : out;
      });
    },
    // Undo for a removal: the entry goes back beside whatever was added since.
    reinsert(frame, entry, boards) {
      return run(frame, async (cur) => {
        const same = (e) => e.board === entry.board && e.start === entry.start && e.end === entry.end && e.days.join() === entry.days.join();
        if (cur.schedule.some(same)) return { ok: true, schedule: cur.schedule, gap: cur.gap };
        // The hub may have reused the id for an entry added since; then it gets a new one.
        const back = cur.schedule.some((e) => e.id === entry.id) ? { ...entry, id: null } : entry;
        const check = checkEntry(back, { boards, schedule: cur.schedule, gap: cur.gap });
        if (!check.ok) return { ok: false, message: check.error };
        return put(frame, [...cur.schedule, back], undefined);
      });
    },
    setGap(frame, gap) {
      return run(frame, async (cur) => {
        const check = checkGap(cur.schedule, gap);
        if (!check.ok) return { ok: false, message: check.error };
        return put(frame, cur.schedule, gap);
      });
    },
  };
}

export async function pinBoard(frame, board, duration, post) {
  const body = pinBoardBody(frame, board, duration);
  if (!body) return { ok: false, message: "Pick a board to pin." };
  const result = await post("/api/frame/pin", body);
  return result.ok ? { ok: true, data: result.data } : { ok: false, message: result.error };
}

// The gap saves through one autosave queue per frame: a stepper tap writes at once, two
// quick taps make one write with the latest value, and a failure keeps it for Retry.
export function createGapSaver({ frame, writer, onState, onResult, onError, setTimer, clearTimer }) {
  let failure = null;
  const queue = createAutosave({
    delayMs: 0,
    setTimer,
    clearTimer,
    onState,
    write: async (obj) => {
      const out = await writer.setGap(frame, obj.gap);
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

// ---- calendars for the editor ------------------------------------------------------ //

// One read per open. A refusal (the tunnel) or a failure is remembered, so redrawing the
// editor never starts another read; only `retry` does.
export function createCalendarLoader(load) {
  let rows = null;
  let error = null;
  let loading = false;
  function start(done) {
    loading = true;
    error = null;
    load().then(
      (out) => {
        loading = false;
        if (out.ok) rows = out.rows;
        else error = out.message || "The calendars could not be read right now.";
        done();
      },
      () => {
        loading = false;
        error = "The calendars could not be read right now.";
        done();
      },
    );
  }
  return {
    state: () => ({ rows, error, loading }),
    ensure(done) {
      if (rows || loading || error) return;
      start(done);
    },
    // A new editor opened: forget the last answer so the first redraw reads once.
    reset() {
      if (!loading) {
        rows = null;
        error = null;
      }
    },
    retry(done) {
      if (loading) return;
      rows = null;
      start(done);
    },
  };
}

// ---- Show now text ------------------------------------------------------- //

// The editor's own lines, as the mockup words them.
export function editorHoldLine() {
  return `Holds for ${LIMITS.holdMinutes} minutes, then the schedule resumes.`;
}

export function editorSentLine() {
  return "Sent. The frame shows it within about 25 seconds.";
}

// What the Show now line says. The optimistic "Sent" line is only true until the frame
// answers: a timeout or a failure leaves its own text up, a confirmation or the end of the
// hold clears it, and a line belongs to the frame it was sent to.
export function createShowNowText() {
  let sent = null; // { frame, text, until }
  let final = null; // { frame, text }
  let live = null; // the board change in flight or just ended
  let frame = null;
  return {
    sent(forFrame, text, untilMs) {
      frame = forFrame;
      sent = { frame: forFrame, text, until: Number.isFinite(untilMs) ? untilMs : null };
      final = null;
    },
    onChange(view) {
      if (!view || view.action !== "show_board") {
        live = null;
        return;
      }
      live = view;
      if (view.phase === "timeout" || view.phase === "failed") {
        final = { frame, text: view.text };
        sent = null;
      } else if (view.phase === "done") {
        sent = null;
        final = null;
      }
    },
    text(forFrame, nowMs, fallback) {
      if (live) return live.text;
      if (final && final.frame === forFrame) return final.text;
      if (sent && sent.frame === forFrame && (sent.until === null || nowMs < sent.until)) return sent.text;
      return fallback;
    },
    reset() {
      sent = null;
      final = null;
      live = null;
    },
  };
}

export function holdLine() {
  return `The frame redraws within about 25 seconds, ignoring the minimum gap and quiet hours. It holds the board for ${LIMITS.holdMinutes} minutes, then the schedule carries on.`;
}

// After the command was accepted: where the hold ends, as a clock time when the reply has one.
export function sentLine(frameLabel, holdUntilIso, clock) {
  const end = holdUntilIso && clock ? clock(holdUntilIso) : null;
  const hold = end ? `hold it until ${end}` : `hold it for ${LIMITS.holdMinutes} minutes`;
  return `Sent. ${frameLabel} will show it within about 25 seconds and ${hold}, then the schedule resumes.`;
}
