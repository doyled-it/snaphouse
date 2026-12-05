import json
import logging
import os
import stat

import pytest

from snaphouse.musicstore import MusicStore, Resync, normalize

A1 = "0000000000000001"
A2 = "0000000000000002"
A3 = "0000000000000003"
P1 = "00000000000000A1"
P2 = "00000000000000A2"


def album(aid, title="Zed Album", artist="Quill Band", year=2001, cover_hash=None,
          added=None, played=None, tracks=None):
    return {
        "id": aid, "title": title, "artist": artist, "year": year,
        "cover_hash": cover_hash, "added": added, "played": played,
        "tracks": tracks if tracks is not None else [
            {"id": "00000000000000F1", "n": 1, "title": "Song One", "artist": artist, "seconds": 60}
        ],
    }


def playlist(pid, name="Mix Alpha", tracks=None, cover_hash=None):
    return {"id": pid, "name": name, "track_count": 1, "cover_hash": cover_hash,
            "tracks": tracks if tracks is not None else [
                {"id": "00000000000000F2", "n": 1, "title": "Song Two", "artist": "Quill Band", "seconds": 30}]}


def full(albums=(), playlists=()):
    return {"mode": "full", "base_rev": None, "albums": list(albums), "removed_albums": [],
            "playlists": list(playlists), "removed_playlists": []}


def delta(base, albums=(), removed_albums=(), playlists=(), removed_playlists=()):
    return {"mode": "delta", "base_rev": base, "albums": list(albums),
            "removed_albums": list(removed_albums), "playlists": list(playlists),
            "removed_playlists": list(removed_playlists)}


@pytest.fixture
def store(tmp_path):
    s = MusicStore(tmp_path)
    s.load()
    return s


def test_normalize():
    assert normalize("  Café  -- Déjà Vu!! ") == "cafe deja vu"


def test_full_then_delta_merges_and_bumps_rev(store, tmp_path):
    assert store.rev == 0
    assert store.apply_full(full([album(A1, "Alpha One"), album(A2, "Beta Two")], [playlist(P1)])) == 1
    assert store.apply_delta(delta(1, [album(A3, "Gamma Three"), album(A1, "Alpha Renamed")],
                                   removed_albums=[A2])) == 2
    assert store.rev == 2
    assert store.album(A1)["title"] == "Alpha Renamed"
    assert store.album(A2) is None
    assert store.album(A3) is not None
    assert store.playlist(P1) is not None
    again = MusicStore(tmp_path)
    again.load()
    assert again.rev == 2
    assert again.album(A3)["title"] == "Gamma Three"


def test_delta_with_wrong_base_rev_raises_resync(store):
    store.apply_full(full([album(A1)]))
    with pytest.raises(Resync):
        store.apply_delta(delta(7, [album(A2)]))
    assert store.rev == 1
    assert store.album(A2) is None


def test_search_is_literal_for_regex_characters(store):
    store.apply_full(full([album(A1, "Plain Title")]))
    assert store.search(".*(") == {"albums": [], "artists": [], "playlists": []}


def test_search_matches_token_prefix_across_accents(store):
    store.apply_full(full([album(A1, "Crème Brûlée Suite", "Zoë Quill"), album(A2, "Other Thing", "Nobody")],
                          [playlist(P1, "Late Night Mix")]))
    res = store.search("creme BRU")
    assert [a["id"] for a in res["albums"]] == [A1]
    assert [a["name"] for a in store.search("zoe qu")["artists"]] == ["Zoë Quill"]
    assert store.search("zoe qu")["artists"][0]["album_count"] == 1
    assert [p["id"] for p in store.search("night mi")["playlists"]] == [P1]
    assert store.search("rem")["albums"] == []


def test_search_empty_or_whitespace_returns_empty_lists(store):
    store.apply_full(full([album(A1)]))
    empty = {"albums": [], "artists": [], "playlists": []}
    assert store.search("") == empty
    assert store.search("   ") == empty
    assert store.search("!!!") == empty


def test_search_caps_each_list_at_24(store):
    albums = [album(f"{i:016X}", f"Shared Word {i}", f"Artist {i}") for i in range(40)]
    pls = [playlist(f"{0xA000 + i:016X}", f"Shared List {i}") for i in range(40)]
    store.apply_full(full(albums, pls))
    res = store.search("shared")
    assert len(res["albums"]) == 24
    assert len(res["playlists"]) == 24
    assert len(store.search("artist")["artists"]) == 24


def test_home_orders_recent_played_and_added_newest_first_capped_at_20(store):
    albums = []
    for i in range(25):
        albums.append(album(f"{i:016X}", f"T{i}", added=f"2026-01-{i + 1:02d}T00:00:00Z",
                            played=f"2026-02-{i + 1:02d}T00:00:00Z" if i % 2 == 0 else None))
    albums.append(album("00000000000000EE", "NoDates"))
    store.apply_full(full(albums, [playlist(P1)]))
    home = store.home()
    assert len(home["recent_added"]) == 20
    assert home["recent_added"][0]["id"] == f"{24:016X}"
    assert home["recent_added"][1]["id"] == f"{23:016X}"
    assert len(home["recent_played"]) == 13
    assert home["recent_played"][0]["id"] == f"{24:016X}"
    assert home["recent_played"][1]["id"] == f"{22:016X}"
    assert home["pinned"] == []
    store.set_pinned([P1])
    assert [p["id"] for p in store.home()["pinned"]] == [P1]


def test_album_with_missing_artist_year_cover_serializes(store):
    store.apply_full(full([{"id": A1, "title": "Bare", "tracks": []}]))
    got = store.album(A1)
    json.dumps(got)
    assert got["title"] == "Bare"
    assert got["cover"] is None
    assert got["tracks"] == []
    res = store.search("bare")
    assert res["albums"][0]["year"] is None
    assert res["albums"][0]["cover"] is None
    assert res["artists"] == []


def test_cover_urls_and_hashes(store):
    h = "a" * 40
    store.apply_full(full([album(A1, cover_hash=h)], [playlist(P1, cover_hash="b" * 40)]))
    assert store.album(A1)["cover"] == f"/music-covers/{h}.jpg"
    assert store.cover_hashes() == {h, "b" * 40}


def test_artist_detail_and_playlist_detail(store):
    store.apply_full(full([album(A1, "One", "Quill Band"), album(A2, "Two", "quill  band!")], [playlist(P1)]))
    aid = store.search("quill")["artists"][0]["id"]
    assert len(aid) == 16 and aid == aid.upper()
    art = store.artist(aid)
    assert art["name"] == "Quill Band"
    assert {a["id"] for a in art["albums"]} == {A1, A2}
    assert store.artist("0123456789ABCDEF") is None
    pl = store.playlist(P1)
    assert pl["id"] == P1 and pl["tracks"][0]["title"] == "Song Two"
    assert store.playlist(A1) is None
    assert store.album(P1) is None


def test_set_pinned_rejects_unknown_and_more_than_12(store, tmp_path):
    pls = [playlist(f"{0xA000 + i:016X}", f"List {i}") for i in range(14)]
    store.apply_full(full([album(A1)], pls))
    ids = [p["id"] for p in pls]
    with pytest.raises(ValueError):
        store.set_pinned(["0000000000009999"])
    with pytest.raises(ValueError):
        store.set_pinned([A1])
    with pytest.raises(ValueError):
        store.set_pinned(ids[:13])
    out = store.set_pinned(ids[:12])
    assert len(out) == 12 and all(p["pinned"] for p in out)
    assert {p["id"] for p in store.playlists()["playlists"] if p["pinned"]} == set(ids[:12])
    again = MusicStore(tmp_path)
    again.load()
    assert [p["id"] for p in again.home()["pinned"]] == ids[:12]


def test_pinned_dropped_when_playlist_removed(store):
    store.apply_full(full([], [playlist(P1), playlist(P2, "Other")]))
    store.set_pinned([P1, P2])
    store.apply_delta(delta(1, removed_playlists=[P1]))
    assert [p["id"] for p in store.home()["pinned"]] == [P2]


def test_files_are_private_and_atomic(store, tmp_path):
    store.apply_full(full([album(A1)], [playlist(P1)]))
    store.set_pinned([P1])
    for name in ("index.json", "pinned.json"):
        assert stat.S_IMODE(os.stat(tmp_path / name).st_mode) == 0o600
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("junk", ["{not json", "[]", '{"rev": "x"}', ""])
def test_corrupt_index_file_starts_empty(tmp_path, junk):
    (tmp_path / "index.json").write_text(junk)
    (tmp_path / "pinned.json").write_text("garbage")
    s = MusicStore(tmp_path)
    s.load()
    assert s.rev == 0
    assert s.home() == {"recent_played": [], "recent_added": [], "pinned": []}
    assert s.playlists() == {"playlists": []}


def test_titles_never_logged(tmp_path, caplog):
    (tmp_path / "index.json").write_text("{corrupt Canary Title")
    with caplog.at_level(logging.DEBUG):
        s = MusicStore(tmp_path)
        s.load()
        s.apply_full(full([album(A1, "Canary Title", "Canary Artist")], [playlist(P1, "Canary List")]))
        s.search("canary")
        s.set_pinned([P1])
    text = caplog.text.lower()
    assert "canary" not in text


def test_non_latin_and_unfoldable_letters_are_searchable(store):
    jp = "日本語のアルバム"
    cy = "Тестовая группа"
    store.apply_full(full([
        album(A1, jp, jp),
        album(A2, "Album", cy),
        album(A3, "Fjørd Song", "Bjørn Łódź Đana"),
    ]))
    assert [a["id"] for a in store.search(jp[:3])["albums"]] == [A1]
    art = store.search(jp[:3])["artists"]
    assert [a["name"] for a in art] == [jp]
    assert store.artist(art[0]["id"])["name"] == jp
    assert store.artist(store.search("груп")["artists"][0]["id"])["name"] == cy
    assert normalize(jp) != ""
    # letters NFKD cannot decompose stay letters, so exact spelling matches
    assert [a["id"] for a in store.search("Fjørd")["albums"]] == [A3]
    assert [a["id"] for a in store.search("Łódź")["albums"]] == [A3]
    assert [a["id"] for a in store.search("Đana")["albums"]] == [A3]


def _snapshot(s):
    return (s.rev, json.dumps(s.home(), sort_keys=True), json.dumps(s.playlists(), sort_keys=True),
            json.dumps(s.search("a"), sort_keys=True), sorted(s.cover_hashes()))


def test_failing_delta_leaves_rev_and_content_unchanged(store, tmp_path):
    store.apply_full(full([album(A1, "Alpha"), album(A2, "Beta")], [playlist(P1)]))
    before = _snapshot(store)
    on_disk = (tmp_path / "index.json").read_text()
    with pytest.raises(ValueError):
        store.apply_delta(delta(1, [album(A3, "Gamma")], removed_albums=[A1, []]))
    assert _snapshot(store) == before
    assert store.album(A1) is not None and store.album(A3) is None
    assert (tmp_path / "index.json").read_text() == on_disk
    # a following good delta still applies from the same rev
    assert store.apply_delta(delta(1, removed_albums=[A1])) == 2


def test_non_finite_seconds_are_zero(store):
    tr = [{"id": "00000000000000F1", "n": 1, "title": "T", "artist": "X", "seconds": float("inf")},
          {"id": "00000000000000F3", "n": 2, "title": "U", "artist": "X", "seconds": float("nan")}]
    store.apply_full(full([album(A1, tracks=tr)]))
    assert [t["seconds"] for t in store.album(A1)["tracks"]] == [0, 0]


def test_failing_save_leaves_rev_and_content_unchanged(store, tmp_path, monkeypatch):
    store.apply_full(full([album(A1, "Alpha")], [playlist(P1)]))
    store.set_pinned([P1])
    before = _snapshot(store)

    def boom(self):
        raise OSError("disk full")

    monkeypatch.setattr(MusicStore, "_save_index", boom)
    with pytest.raises(OSError):
        store.apply_delta(delta(1, [album(A2, "Beta")], removed_playlists=[P1]))
    with pytest.raises(OSError):
        store.apply_full(full([album(A3, "Gamma")]))
    assert _snapshot(store) == before
    assert store.album(A2) is None and store.playlist(P1) is not None
    assert [p["id"] for p in store.home()["pinned"]] == [P1]
