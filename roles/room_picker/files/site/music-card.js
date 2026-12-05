// The Music section on Listen: search, Recent and favorites, Playlists, and the album,
// playlist and artist pages. The rules are in music-model.js; this module draws them into
// the static markup of index.html and runs the browse and play flows. Transport is injected
// (get and post return { status, text }), and host supplies play(body) and playNext(body),
// which return { status, text } too. A body is parsed only on a 200.
import { patchKeyed } from "./keyed-list.js";
import { icon } from "./boards-card.js";
import { musicHash } from "./nav-model.js";
import {
  errorLine,
  musicVisible,
  parseAlbum,
  parseArtist,
  parseHome,
  parsePlaylists,
  parseSearch,
  playBody,
  queueBody,
  searchDebounceMs,
  unreachableLine,
} from "./music-model.js";

const COVER_RE = /^\/music-covers\/[0-9a-f]{40}\.jpg$/;
const CHEVRON = "M9 5l7 7-7 7";
const MISSING = "That is no longer in the library.";
const NOT_LOADED = "This did not load. Try again later.";
const EMPTY = "Nothing here yet.";
const NO_MATCH = "No matches.";

function make(doc, tag, className, text) {
  const node = doc.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function songs(n) {
  return n === 1 ? "1 song" : `${n} songs`;
}

export function clock(seconds) {
  const whole = Math.max(0, Math.round(seconds));
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

function coverNode(doc, url, className) {
  if (typeof url === "string" && COVER_RE.test(url)) {
    const img = make(doc, "img", `m-cv ${className}`);
    img.setAttribute("src", url);
    img.setAttribute("alt", "");
    img.setAttribute("loading", "lazy");
    return img;
  }
  const ph = make(doc, "div", `m-cv m-cv-ph ${className}`);
  ph.setAttribute("aria-hidden", "true");
  return ph;
}

// One tile or row of an album, playlist or artist. `item` is { kind, id, title, sub, cover }.
function itemOf(kind, raw) {
  if (kind === "album") return { kind, id: raw.id, title: raw.title, sub: raw.artist, cover: raw.cover };
  if (kind === "playlist") return { kind, id: raw.id, title: raw.name, sub: `Playlist, ${songs(raw.trackCount)}`, cover: raw.cover };
  return { kind, id: raw.id, title: raw.name, sub: raw.albumCount === 1 ? "1 album" : `${raw.albumCount} albums`, cover: null };
}

const itemKey = (item) => `${item.kind}:${item.id}`;
const itemSig = (item) => JSON.stringify([item.title, item.sub, item.cover]);

// deps: doc, get(path), post(path, body), host { play, playNext, navigate, scrollY, scrollTo,
// visibilityChanged? }, timers { setTimeout, clearTimeout }, now
export function createMusicCard(deps) {
  const doc = deps.doc;
  const { get, host, timers } = deps;
  const $ = (id) => doc.getElementById(id);
  const q = {
    section: $("music-section"),
    note: $("music-note"),
    search: $("music-search"),
    browse: $("music-browse"),
    recentBlock: $("music-recent-block"),
    recent: $("music-recent"),
    playlistsBlock: $("music-playlists-block"),
    playlists: $("music-playlists"),
    empty: $("music-empty"),
    results: $("music-results"),
    albumsH: $("music-albums-h"),
    albums: $("music-albums"),
    artistsH: $("music-artists-h"),
    artists: $("music-artists"),
    plResultsH: $("music-pl-results-h"),
    plResults: $("music-pl-results"),
    noMatch: $("music-nomatch"),
    detail: $("music-detail"),
    back: $("md-back"),
    head: $("md-head"),
    cover: $("md-cover"),
    coverPh: $("md-cover-ph"),
    title: $("md-title"),
    sub: $("md-sub"),
    actions: $("md-actions"),
    play: $("md-play"),
    shuffle: $("md-shuffle"),
    next: $("md-next"),
    hint: $("md-hint"),
    error: $("md-error"),
    missing: $("md-missing"),
    tracks: $("md-tracks"),
    artistAlbums: $("md-albums"),
  };

  let visible = false;
  let probed = false;
  let rev = null;
  let homeDoc = null;
  let playlistList = null;
  let browseFailed = false;
  let view = { kind: "home", id: null };
  let detailOpen = false;
  let drawnKey = null;
  let detailToken = 0;
  let searchToken = 0;
  let searchTimer = null;
  let savedScroll = null;
  let busy = false;
  let restoreScroll = true;

  // --- Building rows ---------------------------------------------------------

  function open(item) {
    savedScroll = host.scrollY();
    host.navigate(musicHash(item.kind, item.id));
  }

  function makeCard(item) {
    const node = make(doc, "button", "m-card");
    node.type = "button";
    node.dataset.kind = item.kind;
    node.dataset.id = item.id;
    node.append(coverNode(doc, item.cover, "m-card-cv"));
    node.append(make(doc, "span", "m-t", item.title));
    node.append(make(doc, "span", "m-s", item.sub));
    node.addEventListener("click", () => open(item));
    return node;
  }

  function makeRow(item) {
    const node = make(doc, "button", "m-row");
    node.type = "button";
    node.dataset.kind = item.kind;
    node.dataset.id = item.id;
    node.append(coverNode(doc, item.cover, "m-row-cv"));
    const text = make(doc, "span", "m-row-text");
    text.append(make(doc, "span", "m-t", item.title));
    text.append(make(doc, "span", "m-s", item.sub));
    node.append(text);
    node.append(icon(doc, CHEVRON));
    node.addEventListener("click", () => open(item));
    return node;
  }

  function patchItems(parent, items, create) {
    patchKeyed(parent, items, { key: itemKey, sig: itemSig, create });
  }

  // --- Home ------------------------------------------------------------------

  function recentItems() {
    if (!homeDoc) return [];
    const seen = new Set();
    const out = [];
    const add = (item) => {
      if (!seen.has(itemKey(item))) {
        seen.add(itemKey(item));
        out.push(item);
      }
    };
    homeDoc.pinned.forEach((p) => add(itemOf("playlist", p)));
    homeDoc.recentPlayed.forEach((a) => add(itemOf("album", a)));
    homeDoc.recentAdded.forEach((a) => add(itemOf("album", a)));
    return out;
  }

  function renderBrowse() {
    const recent = recentItems();
    const lists = (playlistList || []).map((p) => itemOf("playlist", p));
    patchItems(q.recent, recent, makeCard);
    patchItems(q.playlists, lists, makeRow);
    q.recentBlock.hidden = recent.length === 0;
    q.playlistsBlock.hidden = lists.length === 0;
    const empty = recent.length === 0 && lists.length === 0;
    q.empty.textContent = browseFailed ? NOT_LOADED : EMPTY;
    q.empty.hidden = !empty;
    q.browse.hidden = empty || searching();
  }

  function searching() {
    return q.search.value.trim() !== "";
  }

  async function loadBrowse() {
    let home = null;
    let lists = null;
    try {
      const [h, p] = await Promise.all([get("/api/music/home"), get("/api/music/playlists")]);
      if (h.status === 200) home = parseHome(h.text);
      if (p.status === 200) lists = parsePlaylists(p.text);
    } catch (_) {
      // a failed read leaves what is already drawn
    }
    if (home) homeDoc = home;
    if (lists) playlistList = lists;
    browseFailed = !homeDoc && !playlistList;
    if (homeDoc && !playlistList) playlistList = [];
    if (!homeDoc && playlistList) homeDoc = { recentPlayed: [], recentAdded: [], pinned: [] };
    renderBrowse();
  }

  // --- Search ----------------------------------------------------------------

  function showBrowse() {
    q.results.hidden = true;
    renderBrowse();
  }

  function renderResults(result) {
    const albums = result.albums.map((a) => itemOf("album", a));
    const artists = result.artists.map((a) => itemOf("artist", a));
    const lists = result.playlists.map((p) => itemOf("playlist", p));
    patchItems(q.albums, albums, makeRow);
    patchItems(q.artists, artists, makeRow);
    patchItems(q.plResults, lists, makeRow);
    q.albumsH.hidden = albums.length === 0;
    q.artistsH.hidden = artists.length === 0;
    q.plResultsH.hidden = lists.length === 0;
    const none = albums.length + artists.length + lists.length === 0;
    q.noMatch.textContent = NO_MATCH;
    q.noMatch.hidden = !none;
    q.results.hidden = false;
    q.browse.hidden = true;
    q.empty.hidden = true;
  }

  function searchFailed() {
    patchItems(q.albums, [], makeRow);
    patchItems(q.artists, [], makeRow);
    patchItems(q.plResults, [], makeRow);
    q.albumsH.hidden = true;
    q.artistsH.hidden = true;
    q.plResultsH.hidden = true;
    q.noMatch.textContent = "Search did not work. Try again.";
    q.noMatch.hidden = false;
    q.results.hidden = false;
    q.browse.hidden = true;
    q.empty.hidden = true;
  }

  async function runSearch() {
    searchTimer = null;
    const text = q.search.value.trim().slice(0, 80);
    const mine = ++searchToken;
    if (text === "") {
      showBrowse();
      return;
    }
    let result = null;
    try {
      const r = await get(`/api/music/search?q=${encodeURIComponent(text)}`);
      if (r.status === 200) result = parseSearch(r.text);
    } catch (_) {
      result = null;
    }
    if (mine !== searchToken) return; // a newer search owns the list
    if (result) renderResults(result);
    else searchFailed();
  }

  function onSearchInput() {
    if (searchTimer !== null) {
      timers.clearTimeout(searchTimer);
      searchTimer = null;
    }
    if (q.search.value.trim() === "") {
      searchToken += 1;
      showBrowse();
      return;
    }
    searchTimer = timers.setTimeout(() => {
      runSearch();
    }, searchDebounceMs);
  }

  // --- Album, playlist and artist pages ---------------------------------------

  function showError(text) {
    q.error.textContent = text || "";
    q.error.hidden = !text;
  }

  function isSuperseded(text) {
    try {
      return JSON.parse(text).code === "superseded";
    } catch (_) {
      return false;
    }
  }

  async function send(hook, body) {
    if (busy) return;
    busy = true;
    for (const b of [q.play, q.shuffle, q.next]) b.disabled = true;
    try {
      const reply = await hook(body);
      if (!reply) return;
      if (reply.status === 200) showError("");
      else if (!isSuperseded(reply.text)) showError(errorLine(reply.status, reply.text));
    } catch (_) {
      showError(errorLine(0, null));
    } finally {
      busy = false;
      for (const b of [q.play, q.shuffle, q.next]) b.disabled = false;
    }
  }

  function setMissing(text) {
    q.missing.textContent = text;
    q.missing.hidden = false;
    q.head.hidden = true;
    q.actions.hidden = true;
    q.hint.hidden = true;
    q.tracks.hidden = true;
    q.artistAlbums.hidden = true;
  }

  function setCover(url) {
    const real = typeof url === "string" && COVER_RE.test(url);
    if (real) q.cover.setAttribute("src", url);
    else q.cover.removeAttribute("src");
    q.cover.hidden = !real;
    q.coverPh.hidden = real;
  }

  function trackNode(kind, id, track) {
    const node = make(doc, "button", "m-track");
    node.type = "button";
    node.dataset.id = track.id;
    node.append(make(doc, "span", "m-n", String(track.n)));
    const text = make(doc, "span", "m-track-text");
    text.append(make(doc, "span", "m-t", track.title));
    if (track.artist) text.append(make(doc, "span", "m-s", track.artist));
    node.append(text);
    node.append(make(doc, "span", "m-d", clock(track.seconds)));
    node.addEventListener("click", () => send(host.play, playBody(kind, id, { track: track.id })));
    return node;
  }

  function drawDetail(kind, data) {
    q.missing.hidden = true;
    q.head.hidden = false;
    q.title.textContent = data.title ?? data.name;
    if (kind === "artist") {
      q.sub.textContent = "";
      setCover(null);
      q.actions.hidden = true;
      q.hint.hidden = true;
      q.tracks.hidden = true;
      q.artistAlbums.hidden = false;
      patchItems(q.artistAlbums, data.albums.map((a) => itemOf("album", a)), makeRow);
      return;
    }
    q.sub.textContent = data.subtitle;
    setCover(data.cover);
    q.actions.hidden = false;
    q.hint.hidden = false;
    q.artistAlbums.hidden = true;
    q.tracks.hidden = false;
    // A row belongs to one container and one position: a node can never be reused for
    // another page, and a song twice in one playlist keeps both rows.
    const rows = data.tracks.map((t, index) => ({ t, index }));
    patchKeyed(q.tracks, rows, {
      key: (r) => `${kind}:${data.id}:${r.index}:${r.t.id}`,
      sig: (r) => JSON.stringify([r.t.n, r.t.title, r.t.artist, r.t.seconds]),
      create: (r) => trackNode(kind, data.id, r.t),
    });
  }

  async function loadDetail() {
    const { kind, id } = view;
    const mine = ++detailToken;
    const path = kind === "artist" ? `/api/music/artists/${id}` : `/api/music/${kind}s/${id}`;
    let reply = null;
    try {
      reply = await get(path);
    } catch (_) {
      reply = null;
    }
    if (mine !== detailToken) return;
    if (!reply) {
      setMissing(NOT_LOADED);
      return;
    }
    if (reply.status === 404) {
      setMissing(MISSING);
      return;
    }
    const data = reply.status === 200 ? (kind === "artist" ? parseArtist(reply.text) : parseAlbum(reply.text)) : null;
    if (!data) {
      setMissing(NOT_LOADED);
      return;
    }
    drawDetail(kind, data);
  }

  // Nothing of the previous page stays on screen while a new one loads.
  function clearDetail() {
    q.title.textContent = "";
    q.sub.textContent = "";
    setCover(null);
    q.missing.hidden = true;
    q.head.hidden = false;
    patchKeyed(q.tracks, [], { key: () => "", sig: () => "", create: () => null });
    patchItems(q.artistAlbums, [], makeRow);
  }

  function applyView() {
    const wantDetail = visible && view.kind !== "home";
    if (!wantDetail) {
      q.detail.hidden = true;
      if (detailOpen) {
        detailOpen = false;
        drawnKey = null;
        detailToken += 1;
        if (savedScroll !== null && restoreScroll) host.scrollTo(savedScroll);
        savedScroll = null;
      }
      return Promise.resolve();
    }
    if (!detailOpen) {
      detailOpen = true;
      host.scrollTo(0);
    }
    q.detail.hidden = false;
    q.back.hidden = false;
    const key = `${view.kind}:${view.id}`;
    if (drawnKey !== key) {
      clearDetail();
      drawnKey = key;
    }
    showError("");
    return loadDetail();
  }

  // The hash says which page is open (rooms.js passes musicView(hash)).
  // restoreScroll false (leaving Listen for another tab) keeps the page where it is.
  function show(next, { restoreScroll: restore = true } = {}) {
    restoreScroll = restore;
    view = next && next.kind ? next : { kind: "home", id: null };
    return applyView();
  }

  // --- Status and visibility ---------------------------------------------------

  function setVisible(next) {
    const report = next !== visible || !probed;
    probed = true;
    visible = next;
    q.section.hidden = !next;
    if (!next) q.detail.hidden = true;
    if (report && host.visibilityChanged) host.visibilityChanged(next);
  }

  function parseStatus(text) {
    try {
      const value = JSON.parse(text);
      return value !== null && typeof value === "object" && !Array.isArray(value) ? value : null;
    } catch (_) {
      return null;
    }
  }

  async function refreshStatus() {
    let status = null;
    try {
      const reply = await get("/api/music/status");
      // A failed read (no answer, a server error) says nothing about the library: keep
      // what is showing. Only a refusal, a missing route or an unusable body hides it.
      if (reply.status !== 200 && reply.status !== 403 && reply.status !== 404) return;
      if (reply.status === 200) status = parseStatus(reply.text);
    } catch (_) {
      return;
    }
    if (!musicVisible(status)) {
      setVisible(false);
      return;
    }
    const first = !visible;
    const changed = status.rev !== rev;
    rev = status.rev;
    const helper = status.helper && typeof status.helper === "object" ? status.helper.online : undefined;
    const line = unreachableLine(helper === undefined ? null : helper, null);
    q.note.textContent = line || "";
    q.note.hidden = !line;
    setVisible(true);
    if (first || changed) await loadBrowse();
    if (first || changed || (view.kind !== "home" && !detailOpen)) await applyView();
  }

  function wire() {
    q.search.addEventListener("input", onSearchInput);
    q.play.addEventListener("click", () => send(host.play, playBody(view.kind, view.id)));
    q.shuffle.addEventListener("click", () => send(host.play, playBody(view.kind, view.id, { shuffle: true })));
    q.next.addEventListener("click", () => send(host.playNext, queueBody(view.kind, view.id)));
  }

  return {
    wire,
    refreshStatus,
    // Read the favorites and recent rows again (after the favorites change in Settings).
    reloadBrowse: () => (visible ? loadBrowse() : Promise.resolve()),
    show,
    visible: () => visible,
  };
}
