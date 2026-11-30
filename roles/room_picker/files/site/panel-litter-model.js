// The panel's Litter rules, pure. panel-litter.js draws. The main screen is the box
// now on the left (two buttons that need two taps) and the cats and recent on the
// right; the robot settings are a second screen. Sign-in is never offered here: the
// panel has no keyboard, so it points to the phone.
import { ARM_MS } from "./panel-garage-model.js";
import { NIGHT_MODES, WAIT_CHOICES } from "./litter-model.js";

export { ARM_MS };

const RECENT_LINES = 3;
const NIGHT_LABELS = { auto: "Auto", on: "On", off: "Off" };
const BUTTONS = [
  { action: "clean", label: "Clean now" },
  { action: "reset_drawer", label: "Empty reset" },
];
const ARM_LABELS = { clean: "Tap to clean", reset_drawer: "Tap to reset" };

const IDLE = { armed: false, action: null, label: null, expiresMs: null, send: false };

// The two-tap button, as the panel's garage button: the first tap arms for ARM_MS,
// a second tap for the same action inside it sends, anything else re-arms or
// disarms. Nothing is sent without the armed tap before it, and a send leaves it idle.
export function litterArm(prev, event, nowMs) {
  const armed = prev && prev.armed && nowMs < prev.expiresMs ? prev : null;
  if (event.type === "tick") return armed ? prev : IDLE;
  if (event.disabled || !ARM_LABELS[event.action]) return IDLE;
  if (armed && armed.action === event.action) {
    return { ...IDLE, send: true, sendAction: event.action };
  }
  return { armed: true, action: event.action, label: ARM_LABELS[event.action], expiresMs: nowMs + ARM_MS, send: false };
}

// `view` is litterView's result.
export function mainView(view) {
  if (view.mode === "signedout") {
    return { mode: "signedout", word: "Not signed in", tone: "dim", sub: "Sign in from your phone under Settings", gauges: [], buttons: [], cats: [], recent: [], settingsEnabled: false };
  }
  if (view.mode === "norobot") {
    return { mode: "norobot", word: "No litter box", tone: "dim", sub: view.line, gauges: [], buttons: [], cats: [], recent: [], settingsEnabled: false };
  }
  const facts = view.facts
    .split(" · ")
    .filter((part) => part && !part.startsWith("wait "))
    .join(" · ");
  return {
    mode: "ready",
    word: view.word,
    tone: view.tone,
    sub: view.lastSeen || facts,
    gauges: [
      { name: "Drawer", pct: view.drawer.pct, warn: view.drawer.warn },
      { name: "Litter", pct: view.litter.pct, warn: false },
    ],
    buttons: BUTTONS.map((b) => ({
      ...b,
      disabled: b.action === "clean" ? view.clean.disabled : view.reset.disabled,
    })),
    cats: view.cats.map((c) => ({ name: c.name, weightText: c.weight === null ? "--" : `${c.weight} lb`, lastVisit: c.lastVisit })),
    recent: view.recent.slice(0, RECENT_LINES),
    settingsEnabled: view.controlsEnabled,
  };
}

// A percentage one step of 5 up or down, snapped and kept in 0 to 100; null stays null.
export function stepPercent(value, dir) {
  if (typeof value !== "number") return null;
  const next = dir > 0 ? (Math.floor(value / 5) + 1) * 5 : (Math.ceil(value / 5) - 1) * 5;
  return Math.max(0, Math.min(100, next));
}

function percentTile(value) {
  return {
    value,
    text: value === null ? "n/a" : `${value}%`,
    minusDisabled: value === null || value <= 0,
    plusDisabled: value === null || value >= 100,
  };
}

// The four tiles of the robot settings screen.
export function settingsView(view) {
  const off = view.mode !== "ready" || !view.controlsEnabled;
  if (view.mode !== "ready") {
    return { disabled: true, night: { chips: [] }, brightness: percentTile(null), wait: { chips: [] }, volume: percentTile(null), lock: { on: false, disabled: true }, sleep: { label: "Sleep mode", on: false, disabled: true } };
  }
  const sleepLabel = view.sleep.text ? (view.sleep.text === "varies by day" ? "Sleep varies by day" : `Sleep ${view.sleep.text}`) : "Sleep mode";
  return {
    disabled: off,
    night: { chips: NIGHT_MODES.map((m) => ({ value: m, label: NIGHT_LABELS[m], on: view.nightMode === m })) },
    brightness: percentTile(view.brightness),
    wait: { chips: WAIT_CHOICES.map((m) => ({ value: m, label: String(m), on: view.waitMinutes === m })) },
    volume: percentTile(view.volume),
    lock: { on: view.panelLock, disabled: off },
    sleep: { label: sleepLabel, on: view.sleep.on, disabled: view.sleep.disabled },
  };
}
