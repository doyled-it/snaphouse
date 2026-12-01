// The Litter tab's rules. Pure: no DOM, no fetch, the clock and the time formatter
// are passed in. rooms.js and litter-card.js draw what these return. The input is
// the `litter` key of the hub's homebody.json (see the litter section of
// docs/cross-repo-features.md); a document that is not usable parses to null so
// the tab hides. The robot's serial and name are never in the document.

export const WAIT_CHOICES = [3, 7, 15, 25, 30];
export const NIGHT_MODES = ["auto", "on", "off"];
export const DRAWER_WARN_PERCENT = 90;

const MIN = 60 * 1000;
const SIGNED_OUT_LINE = "Sign in under Settings";
const NO_ROBOT_LINE = "No litter box was found on this account.";
const PENDING_LINE = "Sent. Waiting for the litter box to confirm.";
const HOME_ONLY_LINE = "Sign-in works from the house Wi-Fi only.";

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function stamp(value) {
  if (typeof value !== "string") return null;
  const ms = Date.parse(value);
  return Number.isNaN(ms) ? null : ms;
}

function flag(value) {
  return typeof value === "boolean" ? value : null;
}

function whole(value) {
  return Number.isInteger(value) ? value : null;
}

function text(value) {
  return typeof value === "string" && value !== "" ? value : null;
}

function parseRobot(raw) {
  if (!isObject(raw)) return null;
  const light = isObject(raw.night_light) ? raw.night_light : {};
  const sleep = isObject(raw.sleep) ? raw.sleep : {};
  return {
    online: raw.online === true,
    state: text(raw.state) || "unknown",
    stateText: text(raw.state_text),
    drawer: whole(raw.drawer_percent),
    drawerFull: raw.drawer_full === true,
    litter: whole(raw.litter_percent),
    lastCleanMs: stamp(raw.last_clean),
    lastSeenMs: stamp(raw.last_seen),
    cyclesToday: whole(raw.cycles_today),
    waitMinutes: whole(raw.wait_minutes),
    nightMode: NIGHT_MODES.includes(light.mode) ? light.mode : null,
    nightBrightness: whole(light.brightness),
    panelLock: flag(raw.panel_lock),
    sleep: {
      on: flag(sleep.on),
      start: text(sleep.start),
      end: text(sleep.end),
      varies: sleep.varies === true,
      toggleOk: sleep.toggle_ok === true,
    },
    volume: whole(raw.volume),
  };
}

function parseCats(raw) {
  if (!Array.isArray(raw)) return [];
  return raw.filter(isObject).map((cat) => ({
    id: text(cat.id),
    name: text(cat.name) || "Cat",
    weightLb: typeof cat.weight_lb === "number" ? cat.weight_lb : null,
    weights: (Array.isArray(cat.weights) ? cat.weights : [])
      .filter((w) => isObject(w) && typeof w.lb === "number")
      .map((w) => ({ atMs: stamp(w.at), lb: w.lb })),
    lastVisitMs: stamp(cat.last_visit),
  }));
}

function parseRecent(raw) {
  if (!Array.isArray(raw)) return [];
  return raw.filter(isObject).map((entry) => ({
    atMs: stamp(entry.at),
    event: text(entry.event) || "other",
    label: text(entry.label) || "Event",
    cat: text(entry.cat),
  }));
}

// The parsed litter block from the text of homebody.json, or null when the module
// is off (key null or missing) or the block is unusable.
export function parseLitterText(body) {
  let raw;
  try {
    raw = JSON.parse(body);
  } catch {
    return null;
  }
  if (!isObject(raw) || !isObject(raw.litter)) return null;
  const l = raw.litter;
  if (typeof l.signed_in !== "boolean" || !isObject(l.link)) return null;
  return {
    signedIn: l.signed_in,
    linkOk: l.link.ok === true,
    lastSeenMs: stamp(l.link.last_seen),
    linkError: text(l.link.error),
    robot: parseRobot(l.robot),
    cats: parseCats(l.cats),
    recent: parseRecent(l.recent),
  };
}

function span(ms) {
  const mins = Math.floor(Math.max(0, ms) / MIN);
  if (mins < 1) return null;
  if (mins < 60) return `${mins} min`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) {
    const rest = mins % 60;
    return rest ? `${hours} h ${rest} min` : `${hours} h`;
  }
  const days = Math.floor(hours / 24);
  const restHours = hours % 24;
  return restHours ? `${days} d ${restHours} h` : `${days} d`;
}

function lastSeenText(doc, now) {
  if (doc.lastSeenMs === null) return "Not seen yet";
  const t = span(now - doc.lastSeenMs);
  return `Last seen ${t ? `${t} ago` : "just now"}`;
}

// The robot's own offline line. Only the robot's last_seen counts here; the hub link
// time belongs to the link-error line alone. Null last_seen reads just "Offline".
function offlineSince(robot, now, formatTime) {
  if (robot.lastSeenMs === null) return "Offline";
  const when = eventTime(robot.lastSeenMs, now, formatTime);
  return `Offline since ${when.startsWith("Yesterday") ? `y${when.slice(1)}` : when}`;
}

const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

// An event's time in the viewer's local time: "14:32" today, "Yesterday 14:32", then
// "Thu 26 Nov, 00:08". `formatTime` gives the clock text, so the wording stays pure.
export function eventTime(ms, now, formatTime) {
  const then = new Date(ms);
  const today = new Date(now);
  const dayStart = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const clock = formatTime(ms);
  const daysAgo = Math.round((dayStart(today) - dayStart(then)) / (24 * 60 * MIN));
  if (daysAgo === 0) return clock;
  if (daysAgo === 1) return `Yesterday ${clock}`;
  return `${WEEKDAYS[then.getDay()]} ${then.getDate()} ${MONTHS[then.getMonth()]}, ${clock}`;
}

const TONES = { ready: "ok", cleaning: "busy", cat_detected: "busy", drawer_full: "warn", paused: "warn", fault: "warn" };

function factsLine(robot, now, formatTime) {
  const parts = [];
  if (robot.lastCleanMs !== null) parts.push(`Last clean ${eventTime(robot.lastCleanMs, now, formatTime)}`);
  if (robot.cyclesToday !== null) parts.push(`${robot.cyclesToday} ${robot.cyclesToday === 1 ? "cycle" : "cycles"} today`);
  if (robot.waitMinutes !== null) parts.push(`wait ${robot.waitMinutes} min`);
  return parts.join(" · ");
}

function sleepView(sleep, controlsEnabled) {
  let label = "";
  if (sleep.varies) label = "varies by day";
  else if (sleep.on && sleep.start && sleep.end) label = `${sleep.start} to ${sleep.end}`;
  return {
    on: sleep.on === true,
    text: label,
    disabled: !controlsEnabled || !sleep.toggleOk || sleep.on === null,
  };
}

// Whether the litter box is reachable: Whisker answered and the box is online.
export function isOffline(doc) {
  return !doc.robot || !doc.linkOk || !doc.robot.online || doc.robot.state === "offline";
}

// What the card shows. `formatTime` turns a timestamp in milliseconds into the
// clock text ("14:32"), so the rule stays pure. Event times go through eventTime.
export function litterView(doc, now, formatTime) {
  const empty = { cats: [], recent: [], controlsEnabled: false };
  if (!doc.signedIn) {
    return { ...empty, mode: "signedout", line: SIGNED_OUT_LINE };
  }
  const robot = doc.robot;
  if (!robot) {
    return { ...empty, mode: "norobot", line: doc.linkError || NO_ROBOT_LINE };
  }
  const offline = isOffline(doc);
  const controlsEnabled = !offline;
  const word = offline ? "Offline" : robot.stateText || "Unknown";
  const tone = offline ? "dim" : TONES[robot.state] || "dim";
  const catName = new Map(doc.cats.filter((c) => c.id).map((c) => [c.id, c.name]));
  return {
    mode: "ready",
    line: null,
    word,
    tone,
    state: offline ? "offline" : robot.state,
    online: !offline,
    lastSeen: offline ? (doc.linkOk ? offlineSince(robot, now, formatTime) : lastSeenText(doc, now)) : null,
    drawer: { pct: robot.drawer, warn: robot.drawerFull || (robot.drawer !== null && robot.drawer >= DRAWER_WARN_PERCENT) },
    litter: { pct: robot.litter },
    facts: factsLine(robot, now, formatTime),
    controlsEnabled,
    clean: { disabled: !controlsEnabled || robot.state === "cleaning" },
    reset: { disabled: !controlsEnabled },
    nightMode: robot.nightMode,
    brightness: robot.nightBrightness,
    panelLock: robot.panelLock === true,
    sleep: sleepView(robot.sleep, controlsEnabled),
    waitMinutes: robot.waitMinutes,
    volume: robot.volume,
    cats: doc.cats.map((cat) => ({
      id: cat.id,
      name: cat.name,
      weight: cat.weightLb === null ? null : cat.weightLb.toFixed(1),
      trend: cat.weights.length >= 2 ? cat.weights.map((w) => w.lb) : null,
      lastVisit: cat.lastVisitMs === null ? "no visits yet" : `last visit ${eventTime(cat.lastVisitMs, now, formatTime)}`,
    })),
    recent: doc.recent.map((entry) => {
      const when = entry.atMs === null ? "" : `${eventTime(entry.atMs, now, formatTime)} `;
      const who = entry.event === "visit" && entry.cat ? catName.get(entry.cat) : null;
      return who ? `${when}${who} ${entry.label.toLowerCase()}` : `${when}${entry.label}`;
    }),
  };
}

// The points of a trend line in a w by h box, "x,y x,y ...". The range is padded
// by 0.2 lb so a flat series sits in the middle.
export function sparkline(values, w, h) {
  if (values.length < 2) return "";
  const lo = Math.min(...values) - 0.2;
  const hi = Math.max(...values) + 0.2;
  return values
    .map((v, i) => `${((i / (values.length - 1)) * w).toFixed(1)},${(h - ((v - lo) / (hi - lo)) * h).toFixed(1)}`)
    .join(" ");
}

// ---- Robot settings: the controls that send on change ---------------------- //

const SETTING_KEYS = ["night_light_mode", "night_light_brightness", "panel_lock", "sleep_mode", "wait_time", "volume"];

// What the hub holds now, under the command names.
export function settingsFromDoc(doc) {
  if (!doc || !doc.robot) return {};
  const r = doc.robot;
  return {
    night_light_mode: r.nightMode,
    night_light_brightness: r.nightBrightness,
    panel_lock: r.panelLock,
    sleep_mode: r.sleep.on,
    wait_time: r.waitMinutes,
    volume: r.volume,
  };
}

// The commands for the keys of `next` that differ from what the hub holds, in a
// fixed order, each already valid.
export function changedCommands(written, next) {
  const out = [];
  for (const key of SETTING_KEYS) {
    if (key in next && next[key] !== written[key]) {
      const body = commandBody(key, next[key]);
      if (body) out.push(body);
    }
  }
  return out;
}

const isPercent = (v) => Number.isInteger(v) && v >= 0 && v <= 100;

// The request body for POST litter/command, or null when the value is not one the
// contract's table allows (a bool is never an integer, a value with clean or
// reset_drawer is refused). Nothing invalid is ever sent.
export function commandBody(action, value) {
  switch (action) {
    case "clean":
    case "reset_drawer":
      return value === undefined ? { action } : null;
    case "night_light_mode":
      return NIGHT_MODES.includes(value) ? { action, value } : null;
    case "night_light_brightness":
    case "volume":
      return isPercent(value) ? { action, value } : null;
    case "panel_lock":
    case "sleep_mode":
      return typeof value === "boolean" ? { action, value } : null;
    case "wait_time":
      return WAIT_CHOICES.includes(value) ? { action, value } : null;
    default:
      return null;
  }
}

const ERROR_LINES = {
  400: "That request was not valid. Try again.",
  401: "Sign in again under Settings.",
  403: "That can't be done from here right now.",
  409: "The litter box can't do that right now.",
  413: "The request is too large.",
  429: "Too many tries. Wait a moment and try again.",
  502: "The litter box could not be reached.",
};

// The sentence for a refused or failed request: the hub's own plain sentence when
// it sent one, else a default for the status.
export function errorLine(status, body) {
  const sentence = isObject(body) && typeof body.error === "string" ? body.error.trim() : "";
  if (sentence && sentence.length <= 160 && status >= 400) return sentence;
  return ERROR_LINES[status] || "Something went wrong. Try again.";
}

// What the page does with the reply to POST litter/command. 504 never claims
// success: the control stays pending until the next poll settles it. A refusal
// (`revert`) puts the control back to what the hub holds. A command is never
// retried by the page.
export function commandOutcome(status, body) {
  if (status === 200) return { kind: "applied" };
  if (status === 504) return { kind: "pending", text: PENDING_LINE };
  if (status === 401) return { kind: "signin", text: errorLine(status, body), revert: true };
  return { kind: "error", text: errorLine(status, body), revert: true };
}

// ---- Sign-in (Settings) ----------------------------------------------------- //

export function checkSignIn(email, password) {
  const e = typeof email === "string" ? email.trim() : "";
  return e && typeof password === "string" && password !== "" ? "" : "Enter the Whisker email and password.";
}

// The one place the password is put into a request body.
export function signInBody(email, password) {
  return { email: String(email).trim(), password };
}

// The outcome of POST litter/sign-in. Only the hub's `robot` flag and its own error
// sentence are read; a sentence that contains the password is dropped for the
// default, so a reply can never put it on the page.
export function signInOutcome(status, body, secret) {
  if (status === 200) {
    const found = isObject(body) && body.robot === false ? false : true;
    return { kind: "ok", text: found ? "Signed in." : "Signed in, but no litter box was found on this account." };
  }
  let line = errorLine(status, body);
  if (typeof secret === "string" && secret !== "" && line.includes(secret)) {
    line = ERROR_LINES[status] || "Something went wrong. Try again.";
  }
  if (status === 403) {
    return { kind: "error", text: isObject(body) && typeof body.error === "string" && line === body.error.trim() ? line : HOME_ONLY_LINE, homeOnly: true };
  }
  return { kind: "error", text: line };
}

export const SIGN_IN_NOTE = "Sign-in works from the house Wi-Fi only. Your password is sent once and is not kept.";

export function pollMs(screenIsLitter) {
  return screenIsLitter ? 15000 : 60000;
}

export function afterCommandPoll() {
  return { everyMs: 2000, forMs: 25000 };
}
