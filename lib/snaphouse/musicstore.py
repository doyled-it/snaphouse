"""In-memory music index with search and home sections (stdlib only).

The Mac helper uploads the index (albums and playlists with their tracks);
this store keeps it as dicts keyed by id, each with a precomputed normalized
string for search, and persists it to ``index.json`` beside ``pinned.json``.
Both files are written atomically with mode 0600. The index is personal data:
nothing here logs a title, an artist or a playlist name.
"""

import hashlib
import json
import logging
import math
import os
import re
import threading
import unicodedata
from pathlib import Path

log = logging.getLogger("snaphouse.musicstore")

ID_RE = re.compile(r"^[0-9A-F]{16}$")
HASH_RE = re.compile(r"^[0-9a-f]{40}$")
HOME_LIMIT = 20
SEARCH_LIMIT = 24
PINNED_MAX = 12


class Resync(Exception):
    """A delta's base_rev does not match the store's rev."""


def normalize(text):
    """Casefold, strip accents, collapse non-alphanumerics to single spaces."""
    folded = unicodedata.normalize("NFKD", str(text or "").casefold())
    stripped = "".join(c for c in folded if not unicodedata.combining(c))
    return " ".join("".join(c if c.isalnum() else " " for c in stripped).split())


def _artist_id(norm_name):
    return hashlib.sha256(norm_name.encode("utf-8")).hexdigest()[:16].upper()


def _text(value):
    return value if isinstance(value, str) else ""


def _int_or_none(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _hash_or_none(value):
    return value if isinstance(value, str) and HASH_RE.match(value) else None


def _clean_tracks(raw):
    tracks = []
    if not isinstance(raw, list):
        return tracks
    for t in raw:
        if not isinstance(t, dict):
            continue
        tid = t.get("id")
        n = _int_or_none(t.get("n"))
        seconds = t.get("seconds")
        if not (isinstance(tid, str) and ID_RE.match(tid)) or n is None:
            continue
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) \
                or not math.isfinite(seconds):
            seconds = 0
        tracks.append({"id": tid, "n": n, "title": _text(t.get("title")),
                       "artist": _text(t.get("artist")), "seconds": int(seconds)})
    return tracks


def _clean_album(raw):
    if not isinstance(raw, dict):
        return None
    aid = raw.get("id")
    if not (isinstance(aid, str) and ID_RE.match(aid)):
        return None
    album = {
        "id": aid, "title": _text(raw.get("title")), "artist": _text(raw.get("artist")),
        "year": _int_or_none(raw.get("year")), "cover_hash": _hash_or_none(raw.get("cover_hash")),
        "added": raw.get("added") if isinstance(raw.get("added"), str) else None,
        "played": raw.get("played") if isinstance(raw.get("played"), str) else None,
        "tracks": _clean_tracks(raw.get("tracks")),
    }
    return album


def _clean_playlist(raw):
    if not isinstance(raw, dict):
        return None
    pid = raw.get("id")
    if not (isinstance(pid, str) and ID_RE.match(pid)):
        return None
    tracks = _clean_tracks(raw.get("tracks"))
    count = _int_or_none(raw.get("track_count"))
    return {"id": pid, "name": _text(raw.get("name")),
            "track_count": count if count is not None and count >= 0 else len(tracks),
            "cover_hash": _hash_or_none(raw.get("cover_hash")), "tracks": tracks}


def _items(value):
    return value if isinstance(value, list) else []


def _ids(value):
    """Removed ids: a list of strings, else ValueError (checked before any change)."""
    items = _items(value)
    if not all(isinstance(i, str) for i in items):
        raise ValueError("removed ids must be strings")
    return set(items)


def _cover_url(h):
    return f"/music-covers/{h}.jpg" if h else None


def _write_private(path, data):
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _sort_newest(items, key):
    return sorted(items, key=lambda a: a[key], reverse=True)


class MusicStore:
    def __init__(self, state_dir):
        self.dir = Path(state_dir)
        self._lock = threading.RLock()
        self._rev = 0
        self._albums = {}
        self._playlists = {}
        self._norm = {}
        self._pinned = []
        self._artists = {}

    @property
    def rev(self):
        return self._rev

    # persistence

    def load(self):
        with self._lock:
            self._rev = 0
            self._albums, self._playlists, self._pinned = {}, {}, []
            doc = _read_json(self.dir / "index.json")
            if isinstance(doc, dict) and isinstance(doc.get("rev"), int) \
                    and not isinstance(doc.get("rev"), bool):
                albums = {}
                for a in doc.get("albums") or []:
                    c = _clean_album(a)
                    if c:
                        albums[c["id"]] = c
                playlists = {}
                for p in doc.get("playlists") or []:
                    c = _clean_playlist(p)
                    if c:
                        playlists[c["id"]] = c
                self._rev, self._albums, self._playlists = doc["rev"], albums, playlists
            elif (self.dir / "index.json").exists():
                log.warning("music index file unreadable, starting empty")
            pinned = _read_json(self.dir / "pinned.json")
            if isinstance(pinned, list):
                self._pinned = [i for i in pinned if isinstance(i, str)]
            self._rebuild()

    def _save_index(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        _write_private(self.dir / "index.json", {
            "rev": self._rev, "albums": list(self._albums.values()),
            "playlists": list(self._playlists.values())})

    def _save_pinned(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        _write_private(self.dir / "pinned.json", self._pinned)

    def _rebuild(self):
        self._norm = {}
        artists = {}
        for a in self._albums.values():
            self._norm[a["id"]] = normalize(a["title"] + " " + a["artist"])
            name = normalize(a["artist"])
            if name:
                entry = artists.setdefault(name, {"id": _artist_id(name), "name": a["artist"],
                                                  "norm": name, "albums": []})
                entry["albums"].append(a["id"])
        for p in self._playlists.values():
            self._norm[p["id"]] = normalize(p["name"])
        self._artists = {e["id"]: e for e in artists.values()}
        self._pinned = [i for i in self._pinned if i in self._playlists]

    # writes

    def apply_full(self, doc):
        with self._lock:
            albums = {c["id"]: c for c in map(_clean_album, _items(doc.get("albums"))) if c}
            playlists = {c["id"]: c for c in map(_clean_playlist, _items(doc.get("playlists"))) if c}
            return self._commit(albums, playlists)

    def apply_delta(self, doc):
        with self._lock:
            if doc.get("base_rev") != self._rev:
                raise Resync("base_rev does not match")
            gone_albums = _ids(doc.get("removed_albums"))
            gone_playlists = _ids(doc.get("removed_playlists"))
            albums = {k: v for k, v in self._albums.items() if k not in gone_albums}
            playlists = {k: v for k, v in self._playlists.items() if k not in gone_playlists}
            for c in map(_clean_album, _items(doc.get("albums"))):
                if c:
                    albums[c["id"]] = c
            for c in map(_clean_playlist, _items(doc.get("playlists"))):
                if c:
                    playlists[c["id"]] = c
            return self._commit(albums, playlists)

    def _commit(self, albums, playlists):
        """Install new state and save it; on any failure put the old state back."""
        old = (self._albums, self._playlists, self._pinned, self._rev, self._norm, self._artists)
        try:
            self._albums, self._playlists = albums, playlists
            self._rebuild()
            self._rev = old[3] + 1
            if self._pinned != old[2]:
                self._save_pinned()
            self._save_index()
        except BaseException:
            (self._albums, self._playlists, self._pinned, self._rev,
             self._norm, self._artists) = old
            raise
        log.info("music index applied rev=%d albums=%d playlists=%d",
                 self._rev, len(self._albums), len(self._playlists))
        return self._rev

    def set_pinned(self, ids):
        with self._lock:
            if not isinstance(ids, list) or len(ids) > PINNED_MAX:
                raise ValueError("at most 12 playlists can be pinned")
            clean = []
            for i in ids:
                if not isinstance(i, str) or i not in self._playlists:
                    raise ValueError("unknown playlist")
                if i not in clean:
                    clean.append(i)
            self._pinned = clean
            self._save_pinned()
            return [self._playlist_view(self._playlists[i]) for i in clean]

    # views

    def _album_view(self, a):
        return {"id": a["id"], "title": a["title"], "artist": a["artist"], "year": a["year"],
                "cover": _cover_url(a["cover_hash"]), "added": a["added"], "played": a["played"]}

    def _playlist_view(self, p):
        return {"id": p["id"], "name": p["name"], "track_count": p["track_count"],
                "cover": _cover_url(p["cover_hash"]), "pinned": p["id"] in self._pinned}

    def home(self):
        with self._lock:
            played = _sort_newest([a for a in self._albums.values() if a["played"]], "played")
            added = _sort_newest([a for a in self._albums.values() if a["added"]], "added")
            return {
                "recent_played": [self._album_view(a) for a in played[:HOME_LIMIT]],
                "recent_added": [self._album_view(a) for a in added[:HOME_LIMIT]],
                "pinned": [self._playlist_view(self._playlists[i]) for i in self._pinned],
            }

    def search(self, q):
        tokens = normalize(q[:80] if isinstance(q, str) else "").split()
        if not tokens:
            return {"albums": [], "artists": [], "playlists": []}

        def hit(norm):
            words = norm.split()
            return all(any(w.startswith(t) for w in words) for t in tokens)

        with self._lock:
            albums = sorted((a for a in self._albums.values() if hit(self._norm[a["id"]])),
                            key=lambda a: (normalize(a["title"]), a["id"]))
            artists = sorted((e for e in self._artists.values() if hit(e["norm"])),
                             key=lambda e: (e["norm"], e["id"]))
            playlists = sorted((p for p in self._playlists.values() if hit(self._norm[p["id"]])),
                               key=lambda p: (self._norm[p["id"]], p["id"]))
            return {
                "albums": [self._album_view(a) for a in albums[:SEARCH_LIMIT]],
                "artists": [{"id": e["id"], "name": e["name"], "album_count": len(e["albums"])}
                            for e in artists[:SEARCH_LIMIT]],
                "playlists": [self._playlist_view(p) for p in playlists[:SEARCH_LIMIT]],
            }

    def playlists(self):
        with self._lock:
            items = sorted(self._playlists.values(), key=lambda p: (self._norm[p["id"]], p["id"]))
            return {"playlists": [self._playlist_view(p) for p in items]}

    def album(self, album_id):
        with self._lock:
            a = self._albums.get(album_id)
            if not a:
                return None
            return {"id": a["id"], "title": a["title"], "subtitle": a["artist"],
                    "cover": _cover_url(a["cover_hash"]), "tracks": list(a["tracks"])}

    def playlist(self, playlist_id):
        with self._lock:
            p = self._playlists.get(playlist_id)
            if not p:
                return None
            n = len(p["tracks"])
            return {"id": p["id"], "title": p["name"], "subtitle": f"{n} song" + ("" if n == 1 else "s"),
                    "cover": _cover_url(p["cover_hash"]), "tracks": list(p["tracks"])}

    def artist(self, artist_id):
        with self._lock:
            e = self._artists.get(artist_id)
            if not e:
                return None
            albums = sorted((self._albums[i] for i in e["albums"]),
                            key=lambda a: (a["year"] is None, a["year"] or 0, normalize(a["title"])))
            return {"name": e["name"], "albums": [self._album_view(a) for a in albums]}

    def cover_hashes(self):
        with self._lock:
            hashes = {a["cover_hash"] for a in self._albums.values()}
            hashes |= {p["cover_hash"] for p in self._playlists.values()}
            return {h for h in hashes if h}
