// The Mac controls on the now-playing card and the guarded Play path. No DOM: the post,
// the clock and every screen effect are injected, so the rules run under node. The
// sentences come from music-model.js.
import {
  confirmText,
  controlBody,
  errorLine,
  needsConfirm,
  playNextHint,
  roomsOffNotice,
} from "./music-model.js";

export const NOTICE_MS = 6000;
const COMMAND = "/api/music/command";

// The room to turn on when everything is off: the rooms.json entry flagged for the
// machine that serves this page. Null when no entry carries the flag.
export function livingRoomIdOf(rooms) {
  const room = Array.isArray(rooms) ? rooms.find((r) => r && r.hub === true) : null;
  return room && typeof room.id === "string" ? room.id : null;
}

function isSuperseded(text) {
  try {
    return JSON.parse(text).code === "superseded";
  } catch (_) {
    return false;
  }
}

// deps: post(path, body) -> { status, text }, nowTrack(), music(), rooms(), livingRoomId(),
// setRoomPower(id, on), ui { confirm(text|null), notice(text|null), error(text|null),
// macError(text|null) }, timers { setTimeout, clearTimeout }, afterSend().
export function createMusicFlows(deps) {
  const { post, ui, timers } = deps;
  let busy = false;
  let held = null;
  let noticeTimer = null;

  function showNotice(line) {
    if (noticeTimer !== null) timers.clearTimeout(noticeTimer);
    ui.notice(line);
    noticeTimer = timers.setTimeout(() => {
      noticeTimer = null;
      ui.notice(null);
    }, NOTICE_MS);
  }

  async function send(body) {
    try {
      return await post(COMMAND, body);
    } catch (_) {
      return { status: 0, text: "" };
    } finally {
      deps.afterSend();
    }
  }

  // Send one play body. Turns the living room on first when every room is off.
  async function run(body) {
    if (busy) return null;
    busy = true;
    try {
      const notice = roomsOffNotice(deps.rooms(), deps.livingRoomId());
      if (notice) deps.setRoomPower(notice.turnOn, true);
      const reply = await send(body);
      if (notice) showNotice(notice.line);
      return reply;
    } finally {
      busy = false;
    }
  }

  // host.play: ask first when a phone is playing, otherwise send.
  async function play(body) {
    if (busy) return null;
    if (needsConfirm(deps.nowTrack(), deps.music())) {
      held = body;
      ui.confirm(confirmText);
      return null;
    }
    return run(body);
  }

  function cancel() {
    held = null;
    ui.confirm(null);
  }

  async function confirm() {
    const body = held;
    if (!body) return null;
    held = null;
    ui.confirm(null);
    const reply = await run(body);
    if (!reply) return null;
    if (reply.status === 200) ui.error("");
    else if (!isSuperseded(reply.text)) ui.error(errorLine(reply.status, reply.text));
    return reply;
  }

  // host.playNext: no confirm, no rooms rule. A repeat that is not off gets its hint.
  async function playNext(body) {
    if (busy) return null;
    const hint = playNextHint((deps.music() || {}).repeat || "off");
    busy = true;
    try {
      const reply = await send(body);
      if (hint) showNotice(hint);
      return reply;
    } finally {
      busy = false;
    }
  }

  // A transport button on the now-playing card.
  async function control(action, arg) {
    if (busy) return null;
    const body = controlBody(action, arg);
    if (!body) return null;
    busy = true;
    try {
      const reply = await send(body);
      if (reply.status === 200) ui.macError("");
      else if (!isSuperseded(reply.text)) ui.macError(errorLine(reply.status, reply.text));
      return reply;
    } finally {
      busy = false;
    }
  }

  return { play, playNext, confirm, cancel, control, busy: () => busy };
}
