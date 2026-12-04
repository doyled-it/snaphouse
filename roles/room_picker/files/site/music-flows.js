// The Mac controls on the now-playing card and the guarded Play path. No DOM: the post,
// the clock and every screen effect are injected, so the rules run under node. The
// sentences come from music-model.js.
import { nextRepeat } from "./now-model.js";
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
// speakersDown(), now() (ms, or undefined), applyMusic(patch), setRoomPower(id, on) (a
// promise of true when the room was switched on), ui { confirm(text|null), notice(text|null), error(text|null),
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
      // While the speakers cannot be read the room controls are off: no toggle is sent,
      // the command still goes. A room turned on stays on if the command then fails.
      const notice = deps.speakersDown() ? null : roomsOffNotice(deps.rooms(), deps.livingRoomId());
      let turnedOn = false;
      if (notice) {
        try {
          turnedOn = (await deps.setRoomPower(notice.turnOn, true)) !== false;
        } catch (_) {
          turnedOn = false;
        }
      }
      const reply = await send(body);
      if (notice && turnedOn && reply.status === 200) showNotice(notice.line);
      return reply;
    } finally {
      busy = false;
    }
  }

  // host.play: ask first when a phone is playing, otherwise send.
  async function play(body) {
    if (busy) return null;
    if (needsConfirm(deps.nowTrack(), deps.music(), deps.now())) {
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
      if (reply.status === 200) {
        ui.macError("");
        // Show the sent value now, so a fast second tap builds on it.
        if (action === "shuffle") deps.applyMusic({ shuffle: arg });
        else if (action === "repeat") deps.applyMusic({ repeat: arg });
        else if (action === "pause") deps.applyMusic({ paused: true });
        else if (action === "resume") deps.applyMusic({ paused: false });
      } else if (!isSuperseded(reply.text)) ui.macError(errorLine(reply.status, reply.text));
      return reply;
    } finally {
      busy = false;
    }
  }

  const music = () => deps.music() || {};
  const toggleShuffle = () => control("shuffle", !music().shuffle);
  const cycleRepeat = () => control("repeat", nextRepeat(music().repeat));
  // Pause or resume follows the Mac's own paused flag, never the now-playing status.
  const playPause = () => control(music().paused === true ? "resume" : "pause");

  return { play, playNext, confirm, cancel, control, toggleShuffle, cycleRepeat, playPause, busy: () => busy };
}
