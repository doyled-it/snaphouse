// The Calendars section of Settings and the Claude usage line. Pure: no DOM, no clock.
//
// A calendar link works like a password. `addBody` is the only function that puts one in a
// request; nothing here returns, stores or logs it, and an error sentence that contains it
// is dropped. A row shows the provider and the date it was added, never a link or a title.

const ID_RE = /^[a-z0-9-]{1,32}$/;
const COLOR_RE = /^#[0-9a-fA-F]{6}$/;
const KINDS = { google: "Google", proton: "Proton" };
const HOSTS = { "calendar.google.com": "google", "calendar.proton.me": "proton" };
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const LINK_MAX = 2000;

export const HOME_WIFI_SENTENCE = "Calendars can only be used from the home Wi-Fi.";
export const ADD_NOTE = "Adding works on the home Wi-Fi, or anywhere once you are signed in.";
export const GENERIC_ADD_ERROR = "The calendar could not be added. Try again.";
const NOT_ALLOWED = "Only private calendar links from Google Calendar or Proton Calendar work.";

export const HOW_TO = {
  google: "In Google Calendar, open the calendar's settings and copy the Secret address in iCal format.",
  proton: "In Proton Calendar, share the calendar with a link, full view, and copy it.",
};

// ---- rows ---------------------------------------------------------------- //

export function parseCalendars(raw) {
  if (!Array.isArray(raw)) return [];
  const rows = [];
  for (const item of raw) {
    if (!item || typeof item !== "object" || Array.isArray(item)) continue;
    if (typeof item.id !== "string" || !ID_RE.test(item.id)) continue;
    if (!Object.hasOwn(KINDS, item.kind)) continue;
    rows.push({
      id: item.id,
      kind: item.kind,
      added: typeof item.added === "string" ? item.added : "",
      color: typeof item.color === "string" && COLOR_RE.test(item.color) ? item.color.toLowerCase() : null,
      colorSource: item.color_source === "owner" || item.color_source === "calendar" ? item.color_source : null,
      ok: item.ok !== false,
      lastOk: typeof item.last_ok === "string" ? item.last_ok : null,
    });
  }
  return rows;
}

// "2026-11-30" reads "30 Nov". Anything else reads as nothing.
export function formatAdded(iso) {
  const m = typeof iso === "string" ? iso.match(/^(\d{4})-(\d{2})-(\d{2})$/) : null;
  if (!m) return "";
  const month = Number(m[2]);
  if (month < 1 || month > 12) return "";
  return `${Number(m[3])} ${MONTHS[month - 1]}`;
}

export function rowLabel(row) {
  const added = formatAdded(row.added);
  return added ? `${KINDS[row.kind]}, added ${added}` : KINDS[row.kind];
}

// ---- adding -------------------------------------------------------------- //

// Which provider a link is for, by the same rule the hub applies: https, exactly one of
// the two hosts, the default port, no user info. Null for anything else.
export function hostKind(link) {
  if (typeof link !== "string") return null;
  let url;
  try {
    url = new URL(link.trim());
  } catch (_) {
    return null;
  }
  if (url.protocol !== "https:" || url.username || url.password || url.port) return null;
  return HOSTS[url.hostname] || null;
}

export function checkLink(link) {
  const text = typeof link === "string" ? link.trim() : "";
  if (!text) return { ok: false, error: "Paste the calendar link first." };
  if (text.length > LINK_MAX) return { ok: false, error: "That link is too long." };
  if (!hostKind(text)) return { ok: false, error: NOT_ALLOWED };
  return { ok: true };
}

export function checkColor(color) {
  return typeof color === "string" && COLOR_RE.test(color) ? { ok: true } : { ok: false, error: "The color must look like #rrggbb." };
}

// The request body for adding a calendar. This is the only builder.
export function addBody(link, color) {
  const text = typeof link === "string" ? link.trim() : "";
  if (!text) return null;
  const body = { link: text };
  if (color !== undefined && color !== null) {
    if (!checkColor(color).ok) return null;
    body.color = color;
  }
  return body;
}

export function removeBody(id) {
  return typeof id === "string" && ID_RE.test(id) ? { id } : null;
}

export function colorBody(id, color) {
  if (typeof id !== "string" || !ID_RE.test(id)) return null;
  if (color === null) return { id, color: null };
  return checkColor(color).ok ? { id, color } : null;
}

// A refused request's sentence is the hub's own. One that contains the link is dropped, and
// a 403 with no sentence reads as the home Wi-Fi sentence.
function refusal(result, link, fallback) {
  const raw = typeof result.error === "string" ? result.error.trim() : "";
  const text = typeof link === "string" ? link.trim() : "";
  if (raw && !(text && raw.includes(text))) return raw;
  if (result.status === 403) return HOME_WIFI_SENTENCE;
  return fallback;
}

// The outcome of an add. `before` is the rows shown before it, so the message can name the
// row that is new.
export function addOutcome(result, before, link) {
  if (!result.ok) return { ok: false, message: refusal(result, link, GENERIC_ADD_ERROR) };
  const rows = parseCalendars(result.data);
  if (!Array.isArray(result.data)) return { ok: false, message: GENERIC_ADD_ERROR };
  const known = new Set((before || []).map((r) => r.id));
  const added = rows.find((r) => !known.has(r.id));
  return { ok: true, message: added ? `Added. ${rowLabel(added)}` : "Added.", rows };
}

export function removeOutcome(result) {
  if (!result.ok) return { ok: false, message: refusal(result, "", "The calendar could not be removed. Try again.") };
  if (!Array.isArray(result.data)) return { ok: false, message: "The calendar could not be removed. Try again." };
  return { ok: true, rows: parseCalendars(result.data) };
}

// ---- the Claude usage feed ------------------------------------------------- //

// The page reads /api/boards/feed/status once a minute while Settings shows. A post
// older than the block's own staleness limit (10 minutes) reads as out of date.
export const FEED_POLL_MS = 60_000;
export const FRESH_S = 600;

export function parseFeedStatus(text) {
  let doc;
  try {
    doc = JSON.parse(text);
  } catch (_) {
    return null;
  }
  if (!doc || typeof doc !== "object" || Array.isArray(doc) || typeof doc.configured !== "boolean") return null;
  const age = doc.last_post_age_s;
  if (age === null || age === undefined) return { configured: doc.configured, ageS: null };
  if (!Number.isInteger(age) || age < 0) return null;
  return { configured: doc.configured, ageS: age };
}

function agoText(ageS) {
  if (ageS < 60) return "less than a minute ago";
  const minutes = Math.floor(ageS / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return m === 0 ? `${h} h ago` : `${h} h ${m} min ago`;
}

const OFF = {
  tone: "off",
  line: "Claude usage: not set up.",
  note: "The Claude block on a board stays empty until it is.",
};

// The status route refused the request (a 403 from the tunnel): the line is there, but it
// cannot be read from here. Not the same as "not set up".
export function feedBlockedView() {
  return { tone: "off", line: "Claude usage can only be checked from the home Wi-Fi.", note: "" };
}

// A missing or malformed status (a 404 from a hub without the route) is "not set up".
export function feedView(status) {
  if (!status || !status.configured) return OFF;
  if (status.ageS === null) {
    return { tone: "warn", line: "Claude usage: no update yet.", note: "The Mac that sends this may be asleep. The rest of each board is unaffected." };
  }
  if (status.ageS < FRESH_S) {
    return { tone: "ok", line: `Claude usage: last update ${agoText(status.ageS)}.`, note: "A small job on the Mac sends this about every 2 minutes." };
  }
  return {
    tone: "warn",
    line: `Claude usage: last update ${agoText(status.ageS)}. The boards show this block as out of date.`,
    note: "The Mac that sends this may be asleep. The rest of each board is unaffected.",
  };
}
