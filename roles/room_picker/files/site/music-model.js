// The Music screen's rules. Pure: no DOM, no fetch, no clock. The inputs are the
// documents in the "Music" section of docs/cross-repo-features.md; text that is
// not usable parses to null and never throws. The page draws what these return.

export const searchDebounceMs = 250;
export const confirmText = "A phone is playing. Play from the Mac instead?";

const ID = /^[0-9A-F]{16}$/;
const UNREACHABLE = "The Mac is not responding.";
const FALLBACK_ERROR = "The Mac did not answer. Try again.";
const OFF_LINE = "Everything was off, so the living room is on.";
const REPEAT_HINT = "Turn off repeat and this will play next.";
const REPEAT_MODES = ["off", "all", "one"];
const PLAIN_ACTIONS = ["pause", "resume", "next", "previous", "clear_queue"];

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function parseText(text) {
  if (typeof text !== "string") return null;
  try {
    const doc = JSON.parse(text);
    return isObject(doc) ? doc : null;
  } catch {
    return null;
  }
}

function str(value) {
  return typeof value === "string" ? value : "";
}

function strOrNull(value) {
  return typeof value === "string" ? value : null;
}

function intOrNull(value) {
  return Number.isInteger(value) ? value : null;
}

function validId(value) {
  return typeof value === "string" && ID.test(value);
}

function list(raw, one) {
  return Array.isArray(raw) ? raw.map(one).filter((item) => item !== null) : [];
}

function album(raw) {
  if (!isObject(raw) || !validId(raw.id)) return null;
  return {
    id: raw.id,
    title: str(raw.title),
    artist: str(raw.artist),
    year: intOrNull(raw.year),
    cover: strOrNull(raw.cover),
    added: strOrNull(raw.added),
    played: strOrNull(raw.played),
  };
}

function playlist(raw) {
  if (!isObject(raw) || !validId(raw.id)) return null;
  return {
    id: raw.id,
    name: str(raw.name),
    trackCount: Number.isInteger(raw.track_count) ? raw.track_count : 0,
    cover: strOrNull(raw.cover),
    pinned: raw.pinned === true,
  };
}

function artist(raw) {
  if (!isObject(raw) || !validId(raw.id)) return null;
  return { id: raw.id, name: str(raw.name), albumCount: Number.isInteger(raw.album_count) ? raw.album_count : 0 };
}

function track(raw) {
  if (!isObject(raw) || !validId(raw.id) || !Number.isInteger(raw.n)) return null;
  return {
    id: raw.id,
    n: raw.n,
    title: str(raw.title),
    artist: str(raw.artist),
    seconds: Number.isFinite(raw.seconds) ? raw.seconds : 0,
  };
}

export function parseHome(text) {
  const doc = parseText(text);
  if (!doc) return null;
  return {
    recentPlayed: list(doc.recent_played, album),
    recentAdded: list(doc.recent_added, album),
    pinned: list(doc.pinned, playlist),
  };
}

export function parseSearch(text) {
  const doc = parseText(text);
  if (!doc) return null;
  return {
    albums: list(doc.albums, album),
    artists: list(doc.artists, artist),
    playlists: list(doc.playlists, playlist),
  };
}

export function parseAlbum(text) {
  const doc = parseText(text);
  if (!doc || !validId(doc.id)) return null;
  return {
    id: doc.id,
    title: str(doc.title),
    subtitle: str(doc.subtitle),
    cover: strOrNull(doc.cover),
    tracks: list(doc.tracks, track),
  };
}

export function parseArtist(text) {
  const doc = parseText(text);
  if (!doc || !Array.isArray(doc.albums)) return null;
  return { name: str(doc.name), albums: list(doc.albums, album) };
}

export function parsePlaylists(text) {
  const doc = parseText(text);
  if (!doc || !Array.isArray(doc.playlists)) return null;
  return list(doc.playlists, playlist);
}

function stateTrack(raw) {
  if (!isObject(raw)) return null;
  return {
    id: validId(raw.id) ? raw.id : null,
    positionS: Number.isFinite(raw.position_s) ? raw.position_s : 0,
    durationS: Number.isFinite(raw.duration_s) ? raw.duration_s : 0,
  };
}

function stateContext(raw) {
  if (!isObject(raw) || (raw.kind !== "album" && raw.kind !== "playlist") || !validId(raw.id)) return null;
  return { kind: raw.kind, id: raw.id };
}

function upNext(raw) {
  if (!isObject(raw) || (raw.kind !== "album" && raw.kind !== "playlist") || !validId(raw.id)) return null;
  return { kind: raw.kind, id: raw.id, label: str(raw.label) };
}

export function parseMusicState(text) {
  const doc = parseText(text);
  if (!doc || doc.version !== 1) return null;
  return {
    online: doc.online === true,
    updatedAt: strOrNull(doc.updated_at),
    playing: doc.playing === true,
    paused: doc.paused === true,
    shuffle: doc.shuffle === true,
    repeat: REPEAT_MODES.includes(doc.repeat) ? doc.repeat : "off",
    track: stateTrack(doc.track),
    context: stateContext(doc.context),
    upNext: list(doc.up_next, upNext),
  };
}

export const STATE_STALE_MS = 90000;

// A document the Mac has not refreshed for over 90 s by the page's clock is not trusted
// (a second guard beside the service flipping online off). No clock or no updated_at is
// never stale.
function stale(state, nowMs) {
  if (!Number.isFinite(nowMs) || typeof state.updatedAt !== "string") return false;
  const at = Date.parse(state.updatedAt);
  return Number.isFinite(at) && nowMs - at > STATE_STALE_MS;
}

// The Mac is the source when it is online and playing and the house stream shows AirPlay.
export function macSource(nowTrack, state, nowMs) {
  return Boolean(
    nowTrack &&
      state &&
      nowTrack.source === "airplay" &&
      state.online === true &&
      state.playing === true &&
      !stale(state, nowMs),
  );
}

// A phone is playing (Bluetooth, or AirPlay that is not the Mac): ask before taking over.
export function needsConfirm(nowTrack, state, nowMs) {
  if (!nowTrack || nowTrack.status !== "playing") return false;
  if (nowTrack.source !== "bluetooth" && nowTrack.source !== "airplay") return false;
  return !macSource(nowTrack, state, nowMs);
}

export function playBody(kind, id, { track: trackId, shuffle } = {}) {
  const body = { action: "play", kind, id };
  if (typeof trackId === "string" && trackId !== "") body.track = trackId;
  if (typeof shuffle === "boolean") body.shuffle = shuffle;
  return body;
}

export function queueBody(kind, id) {
  return { action: "play_next", kind, id };
}

export function controlBody(action, arg) {
  if (PLAIN_ACTIONS.includes(action)) return { action };
  if (action === "shuffle" && typeof arg === "boolean") return { action, on: arg };
  if (action === "repeat" && REPEAT_MODES.includes(arg)) return { action, mode: arg };
  return null;
}

// The hub's own sentence, else a plain fallback. The code is never shown.
export function errorLine(status, body) {
  const doc = typeof body === "string" ? parseText(body) : body;
  if (isObject(doc) && typeof doc.error === "string" && doc.error.trim() !== "") return doc.error;
  return FALLBACK_ERROR;
}

export function unreachableLine(helperOnline, state) {
  if (helperOnline === false) return UNREACHABLE;
  if (state && state.online === false) return UNREACHABLE;
  return null;
}

// Nothing is on: say so, and name the room to turn on. The caller supplies the room id.
export function roomsOffNotice(rooms, livingRoomId) {
  if (!Array.isArray(rooms) || rooms.length === 0) return null;
  const reachable = rooms.filter((room) => room && room.reachable);
  if (reachable.some((room) => room.on)) return null;
  if (!reachable.some((room) => room.id === livingRoomId)) return null;
  return { turnOn: livingRoomId, line: OFF_LINE };
}

export function playNextHint(repeat) {
  return repeat === "off" ? null : REPEAT_HINT;
}

export function musicVisible(status) {
  return Boolean(status) && status.indexed === true;
}
