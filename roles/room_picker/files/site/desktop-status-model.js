// The Home status strip, pure (no DOM): which chips show, their text and how much
// they ask for attention. Built from the documents the page already parses
// (climate-model.js, garage-model.js); nothing new is read from the hub.
//
// state is "calm", "warn" (yellow) or "alert" (red). Only the garage door being
// open or moving, every person reading "Not sure yet", an obstruction or lockout,
// or a down opener link color a chip. Nothing else does.

import { peopleLines, staleness, thermostatView } from "./climate-model.js";
import { garageView } from "./garage-model.js";
import { eventTime, litterView } from "./litter-model.js";

function peopleChip(doc, now) {
  const lines = peopleLines(doc, now);
  if (lines.length === 0) {
    return null;
  }
  const home = lines.filter((line) => line.state === "home");
  if (home.length > 0) {
    return { text: home.map((line) => line.name).join(", "), state: "calm" };
  }
  if (lines.every((line) => line.state === "unknown")) {
    return { text: "Not sure who is home", state: "warn" };
  }
  if (lines.every((line) => line.state === "away")) {
    return { text: "Away", state: "calm" };
  }
  return { text: "Nobody home", state: "calm" };
}

function thermostatChip(doc, now) {
  const view = thermostatView(doc, staleness(doc, now).stale);
  if (view.status !== "ok") {
    return { text: view.message, state: "calm" };
  }
  let text = view.temperature;
  const mode = view.mode.toLowerCase();
  if (mode === "cooling" || mode === "heating") {
    text += view.setpoint === "--" ? `, ${mode}` : `, ${mode} to ${view.setpoint}`;
  } else if (mode) {
    text += `, ${mode}`;
  }
  if (doc.override) {
    text += ", held";
  }
  return { text, state: "calm" };
}

function garageChip(doc, now) {
  if (!doc.connected) {
    return { text: "Can't reach the garage door", state: "alert" };
  }
  const view = garageView(doc, now);
  const word = view.word.charAt(0) + view.word.slice(1).toLowerCase();
  let text;
  if (view.word === "UNKNOWN") {
    text = "Garage door state unknown";
  } else if (view.word === "OPENING" || view.word === "CLOSING") {
    text = word;
  } else {
    text = view.duration ? `${word} ${view.duration}` : word;
  }
  let state = "calm";
  if (view.word === "OPEN" || view.word === "OPENING" || view.word === "CLOSING") {
    state = "warn";
  }
  if (doc.obstruction === true) {
    text += ", something in the way";
    state = "alert";
  }
  if (doc.lockout === true) {
    text += ", remote lockout on";
    state = "alert";
  }
  return { text, state };
}

// The litter box: calm while it is fine, yellow for a full drawer (or any state that
// wants a look), red when it cannot be reached. Absent when signed out or with no
// robot, since there is nothing to say yet.
function litterChip(doc, now, formatTime) {
  const view = litterView(doc, now, formatTime);
  if (view.mode !== "ready") {
    return null;
  }
  if (!view.online) {
    if (view.lastSeen.startsWith("Offline")) {
      return { text: `Litter ${view.lastSeen.charAt(0).toLowerCase()}${view.lastSeen.slice(1)}`, state: "alert" };
    }
    const seen = view.lastSeen.charAt(0).toLowerCase() + view.lastSeen.slice(1);
    return { text: `Litter offline, ${seen}`, state: "alert" };
  }
  let text = `Litter ${view.word.toLowerCase()}`;
  if (view.drawer.pct !== null) {
    text += `, drawer ${view.drawer.pct}%`;
  }
  const visits = doc.cats.map((cat) => cat.lastVisitMs).filter((ms) => ms !== null);
  if (visits.length > 0) {
    text += `, visit ${eventTime(Math.max(...visits), now, formatTime)}`;
  }
  return { text, state: view.tone === "warn" || view.drawer.warn ? "warn" : "calm" };
}

// `climate` and `garage` are the parsed documents (or null). A chip is absent when
// its module is unavailable (the signals that hide its tab) or its document is.
export function statusChips({ climate, garage, litter = null, climateVisible, garageVisible, litterVisible = false, formatTime = String, now }) {
  const chips = [];
  if (climate && climateVisible) {
    const people = peopleChip(climate, now);
    if (people) {
      chips.push({ id: "people", target: "#climate", ...people });
    }
    chips.push({ id: "thermostat", target: "#climate", ...thermostatChip(climate, now) });
  }
  if (garage && garageVisible) {
    chips.push({ id: "garage", target: "#garage", ...garageChip(garage, now) });
  }
  if (litter && litterVisible) {
    const chip = litterChip(litter, now, formatTime);
    if (chip) {
      chips.push({ id: "litter", target: "#litter", ...chip });
    }
  }
  return chips;
}
