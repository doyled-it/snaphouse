// The wall panel's layout rules, pure (no DOM, no network). panel.js draws.

import { playbackControls, roomState } from "./listen-model.js";
import { speakerBanner } from "./health-model.js";
import { EMPTY_PEOPLE_TEXT, SETTING_LIMITS, peopleLines, thermostatView } from "./climate-model.js";

// Panel mode is the kiosk URL's panel=1, the same flag the screensaver reads.
export function isPanel(search) {
  return new URLSearchParams(search || "").get("panel") === "1";
}

export const BACK_HASH = "#more";

const SUB_SCREENS = ["frame", "boards", "gallery", "settings", "health", "screen", "screensaver", "screensaver-styles"];
const TOP_SCREENS = ["listen", "climate", "garage", "litter", "more"];
// The litter box's robot settings: its own screen with its own Back to Litter, so it is
// not one of More's sub-screens (no strip Back to More); Litter stays lit on the rail.
const LITTER_SCREENS = ["litter-settings"];

function present(screen, visible) {
  if (screen === "frame") return Boolean(visible && visible.frame);
  // Boards (the panel's subset) sits under Frames and needs the hub's boards.
  if (screen === "boards") return Boolean(visible && visible.frame && visible.boards);
  if (screen === "climate") return Boolean(visible && visible.climate);
  if (screen === "garage") return Boolean(visible && visible.garage);
  if (screen === "litter" || screen === "litter-settings") return Boolean(visible && visible.litter);
  // Screen and Screensaver need this panel's id (kiosk URL pid) to save anything.
  if (screen === "screen" || screen === "screensaver" || screen === "screensaver-styles") return Boolean(visible && visible.settings);
  return true;
}

// The screen a hash selects on the panel, plus its canonical hash. Music is
// #listen; More's sub-screens keep their phone hashes; #art aliases #gallery;
// a hidden or unknown hash (the play-history viewer included) is Music.
export function resolvePanelScreen(hash, visible) {
  const text = typeof hash === "string" ? hash.replace(/^#/, "") : "";
  const [head, ...rest] = text.split("/");
  const raw = head.toLowerCase();
  const screen = raw === "art" ? "gallery" : raw;
  // #frame/<id>/boards is the Boards screen; hidden, it is the Frames screen.
  if (screen === "frame" && rest.length === 2 && rest[1] === "boards" && present("frame", visible)) {
    return present("boards", visible) ? { screen: "boards", hash: `#frame/${rest[0]}/boards` } : { screen: "frame", hash: "#frame" };
  }
  if (screen === "boards") return { screen: "listen", hash: "#listen" };
  if (![...TOP_SCREENS, ...LITTER_SCREENS, ...SUB_SCREENS].includes(screen) || !present(screen, visible)) {
    return { screen: "listen", hash: "#listen" };
  }
  if ((screen === "frame" || screen === "gallery") && rest.length > 0) {
    return { screen, hash: `#${screen}/${rest.join("/")}` };
  }
  return { screen, hash: `#${screen}` };
}

const RAIL_LABELS = { listen: "Music", climate: "Climate", garage: "Garage", litter: "Litter", more: "More" };

export function railItems(visible) {
  return TOP_SCREENS.filter((s) => present(s, visible)).map((screen) => ({ screen, label: RAIL_LABELS[screen] }));
}

export function railActive(screen) {
  if (LITTER_SCREENS.includes(screen)) return "litter";
  return TOP_SCREENS.includes(screen) && screen !== "more" ? screen : "more";
}

export function isSubScreen(screen) {
  return SUB_SCREENS.includes(screen);
}

const GARAGE_WORDS = { CLOSED: "closed", OPEN: "open", OPENING: "opening", CLOSING: "closing", STOPPED: "stopped", UNKNOWN: "unknown" };

function whole(value) {
  return typeof value === "number" && Number.isFinite(value) ? String(Math.round(value)) : null;
}

// The status strip's parts. `thermostat` is the climate document's parsed
// thermostat ({ reachable, mode, setpointF, temperatureF }) or null when the
// feature is off; `garage` is garageView's result or null. Each part is null
// when it should not show. Mode wording: cool and heat name the target, anything
// else (off, auto, other) is "holding N".
export function stripParts({ thermostat = null, garage = null, now, locale } = {}) {
  let temp = null;
  let mode = null;
  if (thermostat) {
    if (thermostat.reachable === false) {
      mode = "Thermostat offline";
    } else {
      temp = whole(thermostat.temperatureF);
      const target = whole(thermostat.setpointF);
      if (temp !== null && target !== null) {
        if (thermostat.mode === "cool") mode = `cooling to ${target}`;
        else if (thermostat.mode === "heat") mode = `heating to ${target}`;
        else mode = `holding ${target}`;
      }
    }
  }
  const word = garage ? GARAGE_WORDS[garage.word] || "unknown" : null;
  return {
    temp,
    mode,
    garage: word ? `Garage ${word}` : null,
    time: (now || new Date()).toLocaleTimeString(locale, { hour: "numeric", minute: "2-digit" }),
  };
}

// Where a sub-screen's Back goes and what the button says: Boards returns to Frames
// (named for the screen it is on, as the approved mockup shows), the rest to More.
// With two or more frames the title also names the frame the buttons act on.
export function backTarget(screen, ctx) {
  if (screen !== "boards") return { hash: BACK_HASH, label: "More" };
  const named = ctx && ctx.frames >= 2 && ctx.frameLabel;
  return { hash: "#frame", label: named ? `Boards: ${ctx.frameLabel}` : "Boards" };
}

// More's sub-screens put a back button where the status lives and hide the time.
export function stripBack(screen) {
  return isSubScreen(screen);
}

// ---- Music ---------------------------------------------------------------- //

const STEP = 5;

// A tapped fill height snapped to steps of 5.
export function snapVolume(percent) {
  return Math.max(0, Math.min(100, Math.round(percent / STEP) * STEP));
}

// Plus and minus: the next multiple of 5 in that direction, clamped.
export function stepVolume(current, dir) {
  const next = dir > 0 ? (Math.floor(current / STEP) + 1) * STEP : (Math.ceil(current / STEP) - 1) * STEP;
  return Math.max(0, Math.min(100, next));
}

export function progressFraction(progress) {
  if (!progress || !(progress.total > 0)) return 0;
  return Math.max(0, Math.min(1, progress.elapsed / progress.total));
}

// The panel's idle line: it ends after connecting over Bluetooth (phones keep
// howToText, which goes on to "then play something").
export function panelHowTo(btName) {
  if (typeof btName === "string" && btName.length > 0) {
    return `Nothing is playing. Connect your phone to "${btName}" over Bluetooth.`;
  }
  return "Nothing is playing. Connect your phone over Bluetooth.";
}

// What the now-playing bar shows. The speaker banner takes the bar's place at
// the same height while the audio server cannot be read.
export function nowPlayingBar(track, { btName = null, speakersDown = false } = {}) {
  const banner = speakerBanner(speakersDown ? "down" : "up");
  if (banner) {
    return { mode: "banner", title: banner, artist: "", howTo: "", showTransport: false, playing: false };
  }
  if (!track) {
    return {
      mode: "idle",
      title: "Nothing playing",
      artist: "",
      howTo: panelHowTo(btName),
      showTransport: false,
      playing: false,
    };
  }
  const controls = playbackControls(track);
  return {
    mode: "track",
    title: track.title,
    artist: track.artist || "",
    howTo: "",
    showTransport: controls.visible && track.controllable === true,
    playing: track.status !== "paused",
  };
}

// One room's column. `room` is { id, label, on, reachable, volume }.
export function roomColumn(room, rooms, { speakersDown = false } = {}) {
  const st = roomState(room, rooms);
  const unreachable = !room.reachable;
  return {
    id: room.id,
    name: room.label,
    valueText: String(Math.round(room.volume)),
    fillPct: Math.max(0, Math.min(100, Math.round(room.volume))),
    greyed: unreachable || !room.on,
    disabled: st.disabled || speakersDown,
    power: Boolean(room.on) && !unreachable,
    status: unreachable ? st.label : "",
  };
}

const MIN_FILL_PX = 60;
const COLUMN_GAP = 10;
const COLUMN_CHROME = 72 + 10 + 16; // plus/minus width, gap, side padding
// 800 minus the 96 px rail and 14 px padding either side.
export const CONTENT_WIDTH = 676;

// Columns stay equal; flag (never shrink text) when one would leave under 60 px
// of fill.
export function columnFit(count, width = CONTENT_WIDTH) {
  const n = Math.max(1, count);
  const column = (width - COLUMN_GAP * (n - 1)) / n;
  const fillPx = Math.floor(column - COLUMN_CHROME);
  return { ok: fillPx >= MIN_FILL_PX, fillPx };
}

// ---- Climate -------------------------------------------------------------- //

// Who is home, on one line.
export function whoLine(people) {
  if (people.length === 0) return EMPTY_PEOPLE_TEXT;
  const home = people.filter((p) => p.state === "home").map((p) => p.name);
  if (home.length > 0) {
    const list = home.length === 2 ? `${home[0]} and ${home[1]}` : home.join(", ");
    return `Home: ${list}`;
  }
  return people.every((p) => p.state === "unknown") ? "Not sure yet" : "Everyone is away";
}

// The two cards. `doc` is parseClimate's result; `comfort` is the comfort
// setpoint to show (the draft, so a tap shows at once).
export function climateCards(doc, { now, comfort }) {
  const view = thermostatView(doc);
  const working = view.status === "ok" && (doc.thermostat.mode === "cool" || doc.thermostat.mode === "heat");
  let modeText = view.message;
  if (view.status === "ok") {
    modeText = working ? `${view.mode} to ${view.setpoint}` : `Holding ${view.setpoint}`;
  }
  const away = doc.settings.away_f;
  return {
    inside: {
      temp: view.temperature,
      modeText,
      modeAccent: working,
      who: whoLine(peopleLines(doc, now)),
    },
    comfort: {
      value: `${comfort}°`,
      minusDisabled: comfortStep(comfort, -1, away) === null,
      plusDisabled: comfortStep(comfort, 1, away) === null,
    },
  };
}

// One degree up or down, or null when it would leave the allowed range or reach
// the away temperature (comfort must stay below away).
export function comfortStep(current, dir, away) {
  const next = current + dir;
  const { min, max } = SETTING_LIMITS.comfort_f;
  if (next < min || next > max || next >= away) return null;
  return next;
}

// Re-exported for the panel tests; defined in rooms-model.js so phones never load
// this module.
export { pairInstructionPanel } from "./rooms-model.js";

// Switching panel screens crossfades for 150 ms: the new screen fades in while the
// old one fades out on top of it, untouchable, so a tap never waits.
export const SCREEN_FADE_MS = 150;

export function screenFade(prev, next) {
  if (!prev || prev === next) return { fade: false, leaving: null };
  return { fade: true, leaving: prev };
}
