"""Tests for the hub's art admin service (lib/snaphouse/artadmin.py).

The service wraps Task 1's ``Library`` in a stdlib ``ThreadingHTTPServer`` bound
to loopback. nginx proxies ``/api/art/`` to it and sets the upload limit; the
service enforces the header guard, the per-file size cap, JSON errors, and the
two public documents it rewrites after every change. Every test spins up a real
server on an ephemeral port in ``tmp_path`` (a throwaway library, thumbs dir,
state file, and public dir), so no test touches the real share or a fixed port.
Images are generated with Pillow (a dev and hub dependency).
"""

from __future__ import annotations

import io
import json
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image

from snaphouse import artadmin
from snaphouse.artlib import Library
from snaphouse.framecontrol import FrameControl
from snaphouse.panelsettings import PanelSettings

PANEL_DEFAULTS = {
    "brightness_pct": 100,
    "night_dim_pct": 15,
    "night_start": "22:00",
    "night_end": "06:00",
    "screensaver_on": True,
    "screensaver_wait_s": 60,
    "screensaver_styles": ["aurora"],
    "screensaver_change_min": 15,
    "screensaver_pct": 40,
}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _image_bytes(size=(400, 200), color=(120, 160, 200), fmt="JPEG") -> bytes:
    image = Image.new("RGB", size, color)
    buffer = io.BytesIO()
    image.save(buffer, format=fmt)
    return buffer.getvalue()


def _write_image(path: Path, size=(400, 200), color=(120, 160, 200), fmt="JPEG") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_image_bytes(size=size, color=color, fmt=fmt))


# The frames most tests exercise: the original single frame plus a second frame,
# so a scoped command or pin can be checked against another frame.
FRAME = "nightstand"
OTHER = "office"


def _make_app(
    tmp_path: Path,
    *,
    art_history: Path = None,
    geocode=None,
    frames=(FRAME, OTHER),
    ente: bool = False,
    panels=("panel",),
) -> artadmin.ArtAdmin:
    root = tmp_path / "art"
    thumbs = tmp_path / "public" / "art-thumbs"
    state = tmp_path / "state" / "art-control.json"
    index_path = tmp_path / "public" / "art" / "art-index.json"
    control_path = tmp_path / "public" / "art" / "art-control.json"
    frame_state = tmp_path / "state" / "frame-control.json"
    frame_control_path = tmp_path / "public" / "art" / "frame-control.json"
    root.mkdir(parents=True, exist_ok=True)
    if ente:
        library = Library(
            root, thumbs, state,
            ente_root=tmp_path / "mirror",
            ente_cache=tmp_path / "public" / "art-ente",
        )
    else:
        library = Library(root, thumbs, state)
    # art_history is accepted as a single path (the nightstand's, the common case
    # in these tests) or a per-frame mapping.
    if art_history is not None and not isinstance(art_history, dict):
        art_history = {FRAME: art_history}
    frame = FrameControl(
        frame_state,
        frames=list(frames),
        legacy_frame=FRAME,
        art_history=art_history,
        geocode=geocode,
    )
    return artadmin.ArtAdmin(
        library,
        index_path=index_path,
        control_path=control_path,
        frame=frame,
        frame_control_path=frame_control_path,
        panels=PanelSettings(tmp_path / "state" / "panel-settings.json", list(panels), PANEL_DEFAULTS)
        if panels
        else None,
        panel_settings_path=tmp_path / "public" / "art" / "panel-settings.json",
    )


class Client:
    """A started server on an ephemeral port, with helpers to call it."""

    def __init__(self, app: artadmin.ArtAdmin) -> None:
        self.app = app
        self.server = artadmin.make_server(app, "127.0.0.1", 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def _url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def request(self, method, path, *, body=None, content_type=None, header=True, headers=None):
        headers = dict(headers or {})
        if header:
            headers["X-Snaphouse"] = "1"
        if content_type is not None:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(
            self._url(path), data=body, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req) as response:
                return response.status, _read_json(response)
        except urllib.error.HTTPError as error:
            return error.code, _read_json(error)

    def post_json(self, path, obj, *, header=True, headers=None):
        body = json.dumps(obj).encode("utf-8")
        return self.request(
            "POST", path, body=body, content_type="application/json", header=header,
            headers=headers,
        )

    def get(self, path, *, header=True):
        return self.request("GET", path, header=header)

    def upload(self, files, fields, *, header=True):
        body, content_type = _multipart(files, fields)
        return self.request(
            "POST", "/api/art/upload", body=body, content_type=content_type, header=header
        )


def _read_json(response):
    raw = response.read()
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError:
        return raw


def _multipart(files, fields):
    """Build a multipart/form-data body. ``files`` is a list of (name, filename,
    bytes); ``fields`` is a dict of plain string fields."""
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8")
            + value.encode("utf-8")
            + b"\r\n"
        )
    for name, filename, data in files:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; '
            f'filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode("utf-8")
            + data
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


@pytest.fixture
def client(tmp_path):
    app = _make_app(tmp_path)
    started = Client(app)
    yield started
    started.close()


def _index(app: artadmin.ArtAdmin) -> dict:
    return json.loads(app.index_path.read_text(encoding="utf-8"))


def _control(app: artadmin.ArtAdmin) -> dict:
    return json.loads(app.control_path.read_text(encoding="utf-8"))


def _frame_doc(app: artadmin.ArtAdmin) -> dict:
    return json.loads(app.frame_control_path.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- #
# Publishing the two public documents
# --------------------------------------------------------------------------- #


def test_publish_writes_both_documents(tmp_path):
    app = _make_app(tmp_path)
    _write_image(app.library.root / "met-1.jpg")

    app.publish()

    index = _index(app)
    assert index["pieces"][0]["id"] == "met-1.jpg"
    control = _control(app)
    assert control["settings"]["rotate_minutes"] == 60
    assert control["command"] is None


def test_startup_publishes_before_any_request(client):
    # Constructing the server publishes once, so the documents exist before a
    # single request arrives (a frame polling at boot gets a real index).
    assert client.app.index_path.is_file()
    assert client.app.control_path.is_file()


# --------------------------------------------------------------------------- #
# Header guard and method guard
# --------------------------------------------------------------------------- #


def test_post_without_header_is_403(client):
    status, body = client.post_json(
        "/api/art/folder/create", {"name": "Photos"}, header=False
    )
    assert status == 403
    assert "error" in body
    # Nothing was created: the index still has no Photos folder.
    names = [f["name"] for f in _index(client.app)["folders"]]
    assert "Photos" not in names


def test_every_post_route_requires_the_header(client):
    routes = [
        "/api/art/upload",
        "/api/art/delete",
        "/api/art/restore",
        "/api/art/move",
        "/api/art/folder/create",
        "/api/art/folder/rename",
        "/api/art/folder/delete",
        "/api/art/folder/enable",
        "/api/art/settings",
        "/api/art/command",
        "/api/art/crop",
    ]
    for path in routes:
        status, _ = client.post_json(path, {}, header=False)
        assert status == 403, f"{path} did not require the header"


def test_get_on_a_post_route_is_405(client):
    status, body = client.get("/api/art/settings")
    assert status == 405
    assert "error" in body


def test_unknown_endpoint_is_404(client):
    status, _ = client.post_json("/api/art/nope", {})
    assert status == 404


# --------------------------------------------------------------------------- #
# Folder endpoints
# --------------------------------------------------------------------------- #


def test_create_folder_happy_path(client):
    status, body = client.post_json("/api/art/folder/create", {"name": "Photos"})
    assert status == 200
    assert body["folder"] == "Photos"
    assert (client.app.library.root / "Photos").is_dir()
    names = [f["name"] for f in _index(client.app)["folders"]]
    assert "Photos" in names


def test_create_folder_rejects_collection_case_insensitively(client):
    for name in ("Collection", "collection", "COLLECTION", "CoLLeCtiON"):
        status, body = client.post_json("/api/art/folder/create", {"name": name})
        assert status == 409, f"{name} was not rejected as reserved"
        assert "error" in body


def test_create_duplicate_folder_is_409(client):
    client.post_json("/api/art/folder/create", {"name": "Photos"})
    status, _ = client.post_json("/api/art/folder/create", {"name": "Photos"})
    assert status == 409


def test_rename_folder_carries_enabled_state(client):
    client.post_json("/api/art/folder/create", {"name": "Photos"})
    client.post_json("/api/art/folder/enable", {"name": "Photos", "enabled": True})

    status, body = client.post_json(
        "/api/art/folder/rename", {"from": "Photos", "to": "Travel"}
    )
    assert status == 200
    assert body["folder"] == "Travel"
    folders = {f["name"]: f for f in _index(client.app)["folders"]}
    assert "Travel" in folders
    assert folders["Travel"]["enabled"] is True


def test_rename_onto_collection_is_409(client):
    client.post_json("/api/art/folder/create", {"name": "Photos"})
    status, _ = client.post_json(
        "/api/art/folder/rename", {"from": "Photos", "to": "collection"}
    )
    assert status == 409


def test_delete_empty_folder(client):
    client.post_json("/api/art/folder/create", {"name": "Photos"})
    status, body = client.post_json("/api/art/folder/delete", {"name": "Photos"})
    assert status == 200
    assert not (client.app.library.root / "Photos").exists()


def test_delete_nonempty_folder_is_409(client):
    client.post_json("/api/art/folder/create", {"name": "Photos"})
    _write_image(client.app.library.root / "Photos" / "beach.jpg")
    status, _ = client.post_json("/api/art/folder/delete", {"name": "Photos"})
    assert status == 409


def test_enable_toggles_rotation_in_control_file(client):
    client.post_json("/api/art/folder/create", {"name": "Photos"})
    status, _ = client.post_json(
        "/api/art/folder/enable", {"name": "Photos", "enabled": True}
    )
    assert status == 200
    assert "Photos" in _control(client.app)["settings"]["folders_enabled"]


# --------------------------------------------------------------------------- #
# Upload
# --------------------------------------------------------------------------- #


def test_upload_stores_an_image(client):
    client.post_json("/api/art/folder/create", {"name": "Photos"})
    status, body = client.upload(
        [("file", "Beach Day.JPG", _image_bytes())],
        {"folder": "Photos", "title": "Beach"},
    )
    assert status == 200
    assert body["ids"] == ["Photos/beach-day.jpg"]
    assert (client.app.library.root / "Photos" / "beach-day.jpg").is_file()
    pieces = {p["id"]: p for p in _index(client.app)["pieces"]}
    assert pieces["Photos/beach-day.jpg"]["title"] == "Beach"


def test_upload_several_files(client):
    client.post_json("/api/art/folder/create", {"name": "Photos"})
    status, body = client.upload(
        [
            ("file", "one.jpg", _image_bytes(color=(10, 20, 30))),
            ("file", "two.jpg", _image_bytes(color=(40, 50, 60))),
        ],
        {"folder": "Photos"},
    )
    assert status == 200
    assert set(body["ids"]) == {"Photos/one.jpg", "Photos/two.jpg"}


def test_upload_of_a_non_image_is_400(client):
    client.post_json("/api/art/folder/create", {"name": "Photos"})
    status, body = client.upload(
        [("file", "note.txt", b"this is not an image")],
        {"folder": "Photos"},
    )
    assert status == 400
    assert "error" in body


def test_upload_over_the_limit_is_413(client):
    client.post_json("/api/art/folder/create", {"name": "Photos"})
    # A 26 MB payload: over the 25 MB per-file limit and over the request cap.
    oversized = b"\xff" * (26 * 1024 * 1024)
    status, _ = client.upload(
        [("file", "huge.jpg", oversized)],
        {"folder": "Photos"},
    )
    assert status == 413


# --------------------------------------------------------------------------- #
# Delete, restore, move
# --------------------------------------------------------------------------- #


def test_delete_then_restore_round_trips(client):
    _write_image(client.app.library.root / "met-1.jpg")
    client.app.publish()

    status, body = client.post_json("/api/art/delete", {"id": "met-1.jpg"})
    assert status == 200
    trash_id = body["id"]
    assert not (client.app.library.root / "met-1.jpg").exists()
    assert _index(client.app)["pieces"] == []

    status, body = client.post_json("/api/art/restore", {"id": trash_id})
    assert status == 200
    assert body["id"] == "met-1.jpg"
    assert (client.app.library.root / "met-1.jpg").is_file()


def test_move_between_folders(client):
    _write_image(client.app.library.root / "met-1.jpg")
    client.post_json("/api/art/folder/create", {"name": "Photos"})
    status, body = client.post_json(
        "/api/art/move", {"id": "met-1.jpg", "folder": "Photos"}
    )
    assert status == 200
    assert body["id"] == "Photos/met-1.jpg"


# --------------------------------------------------------------------------- #
# Traversal (Review Focus 1)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "bad_id",
    [
        "../etc/passwd",
        "Photos/../../x.jpg",
        "/etc/passwd",
        ".trash/2026-01-01T00-00-00/x.jpg",
        "a/b/c.jpg",
        "Photos/sub/x.jpg",
    ],
)
def test_delete_rejects_traversal_ids(client, bad_id):
    status, body = client.post_json("/api/art/delete", {"id": bad_id})
    assert status in (400, 404)
    # A traversal id is a 400 (never a 404), so nothing outside the root is read.
    if ".." in bad_id or bad_id.startswith("/") or bad_id.count("/") >= 2:
        assert status == 400
    assert "error" in body


@pytest.mark.parametrize(
    "bad_id",
    ["../../etc", "Photos/../../x.jpg", "/abs/path", "a/b/c.jpg"],
)
def test_move_rejects_traversal_ids(client, bad_id):
    status, _ = client.post_json("/api/art/move", {"id": bad_id, "folder": "Collection"})
    assert status == 400


def test_show_rejects_traversal_piece(client):
    status, _ = client.post_json(
        "/api/art/command", {"action": "show", "piece": "../../etc/passwd"}
    )
    assert status == 400


# --------------------------------------------------------------------------- #
# Settings and commands
# --------------------------------------------------------------------------- #


def test_settings_sets_the_interval(client):
    status, body = client.post_json("/api/art/settings", {"rotate_minutes": 120})
    assert status == 200
    assert body["rotate_minutes"] == 120
    assert _control(client.app)["settings"]["rotate_minutes"] == 120


def test_settings_rejects_a_bad_interval(client):
    status, _ = client.post_json("/api/art/settings", {"rotate_minutes": 7})
    assert status == 400


def test_command_next_increments_seq(client):
    status, body = client.post_json("/api/art/command", {"action": "next"})
    assert status == 200
    assert body["command"]["action"] == "next"
    assert body["command"]["seq"] == 1
    assert _control(client.app)["command"]["seq"] == 1


def test_command_show_requires_landscape(client):
    # A portrait piece cannot be shown on the frame.
    _write_image(client.app.library.root / "tall.jpg", size=(200, 400))
    client.app.publish()
    status, _ = client.post_json(
        "/api/art/command", {"action": "show", "piece": "tall.jpg"}
    )
    assert status == 409


def test_command_show_landscape_ok(client):
    _write_image(client.app.library.root / "wide.jpg", size=(400, 200))
    client.app.publish()
    status, body = client.post_json(
        "/api/art/command", {"action": "show", "piece": "wide.jpg"}
    )
    assert status == 200
    assert body["command"]["action"] == "show"
    assert body["command"]["piece"] == "wide.jpg"


def test_command_rejects_unknown_action(client):
    status, _ = client.post_json("/api/art/command", {"action": "spin"})
    assert status == 400


# --------------------------------------------------------------------------- #
# Both public documents are rewritten after a change
# --------------------------------------------------------------------------- #


def test_a_change_rewrites_both_documents(client):
    before_index = client.app.index_path.read_text(encoding="utf-8")
    before_control = client.app.control_path.read_text(encoding="utf-8")

    client.post_json("/api/art/folder/create", {"name": "Photos"})
    client.post_json("/api/art/settings", {"rotate_minutes": 180})

    assert client.app.index_path.read_text(encoding="utf-8") != before_index
    assert client.app.control_path.read_text(encoding="utf-8") != before_control
    assert "Photos" in [f["name"] for f in _index(client.app)["folders"]]
    assert _control(client.app)["settings"]["rotate_minutes"] == 180


def test_bad_json_body_is_400(client):
    status, _ = client.request(
        "POST",
        "/api/art/settings",
        body=b"{not json",
        content_type="application/json",
    )
    assert status == 400


def test_bad_content_length_header_is_400(client):
    # A malformed Content-Length must be a clean 400, not a leaked 500. urllib
    # always sends a valid one, so send the request over a raw socket.
    request = (
        "POST /api/art/settings HTTP/1.1\r\n"
        "Host: 127.0.0.1\r\n"
        "X-Snaphouse: 1\r\n"
        "Content-Type: application/json\r\n"
        "Content-Length: not-a-number\r\n"
        "Connection: close\r\n"
        "\r\n"
    )
    with socket.create_connection(("127.0.0.1", client.port), timeout=5) as sock:
        sock.sendall(request.encode("ascii"))
        status_line = sock.recv(256).decode("latin-1").splitlines()[0]
    assert "400" in status_line


# --------------------------------------------------------------------------- #
# Hotfix: publish the index before thumbnails (metadata-only startup pass)
# --------------------------------------------------------------------------- #


def test_first_publish_lists_everything_before_thumbnails(tmp_path, monkeypatch):
    # The live hub regressed because the first publish generated a thumbnail for
    # every one of 172 pieces (about two minutes) before writing the index, so
    # verify got a 404 and self-update rolled back. The startup publish must list
    # the whole library at once with null thumbs and do no thumbnail work.
    app = _make_app(tmp_path)
    for i in range(200):
        _write_image(app.library.root / f"met-{i:03d}.jpg", size=(40, 30))

    # Inject a slow thumbnailer: if the startup publish touched it at all the
    # test would see a call. It must not be called.
    calls = []

    def slow_thumbnail(*args, **kwargs):
        calls.append(args)
        raise AssertionError("the startup publish must not generate thumbnails")

    monkeypatch.setattr(app.library, "_ensure_thumbnail", slow_thumbnail)

    app.publish()

    index = json.loads(app.index_path.read_text(encoding="utf-8"))
    assert len(index["pieces"]) == 200
    assert all(piece["thumb"] is None for piece in index["pieces"])
    assert calls == []


def test_background_pass_fills_thumbnails_and_republishes(tmp_path):
    app = _make_app(tmp_path)
    for i in range(12):
        _write_image(app.library.root / f"met-{i:02d}.jpg", size=(40, 30))
    app.publish()  # metadata-only: all thumbs null

    # One background maintenance pass generates the thumbnails and republishes.
    app.run_thumbnail_pass()

    index = json.loads(app.index_path.read_text(encoding="utf-8"))
    assert len(index["pieces"]) == 12
    assert all(piece["thumb"] is not None for piece in index["pieces"])


def test_make_server_publishes_without_thumbnail_work(tmp_path, monkeypatch):
    # The publish inside make_server (before the server serves) must be the fast
    # metadata-only pass too, so a frame polling at boot gets a real index.
    app = _make_app(tmp_path)
    for i in range(50):
        _write_image(app.library.root / f"met-{i:02d}.jpg", size=(40, 30))

    monkeypatch.setattr(
        app.library,
        "_ensure_thumbnail",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no thumbnails at startup")),
    )
    server = artadmin.make_server(app, "127.0.0.1", 0)
    try:
        index = json.loads(app.index_path.read_text(encoding="utf-8"))
        assert len(index["pieces"]) == 50
    finally:
        server.server_close()


# --------------------------------------------------------------------------- #
# Frame control: settings, pin, unpin
# --------------------------------------------------------------------------- #


def test_frame_control_is_published_at_startup(tmp_path):
    # make_server publishes every document before serving, so frame-control.json
    # exists (with defaults) even before the first change.
    app = _make_app(tmp_path)
    server = artadmin.make_server(app, "127.0.0.1", 0)
    try:
        doc = _frame_doc(app)
        assert doc["frames"][FRAME]["pin"] is None
        assert doc["settings"]["now_playing_kinds"] == ["music"]
    finally:
        server.server_close()


def test_frame_settings_update_is_stored_and_published(client):
    status, body = client.post_json(
        "/api/frame/settings", {"now_playing_kinds": ["music", "podcast"]}
    )
    assert status == 200
    assert body["settings"]["now_playing_kinds"] == ["music", "podcast"]
    # The published document reflects the change after the request.
    assert _frame_doc(client.app)["settings"]["now_playing_kinds"] == ["music", "podcast"]


def test_frame_settings_validation_error_is_a_json_400(client):
    status, body = client.post_json(
        "/api/frame/settings", {"now_playing_kinds": ["radio"]}
    )
    assert status == 400
    assert "error" in body


def test_frame_settings_bad_time_is_a_json_400(client):
    status, body = client.post_json(
        "/api/frame/settings", {"quiet_hours": {"start": "24:00"}}
    )
    assert status == 400
    assert "error" in body


def _geocoder(body):
    """A geocoder fetch that serves one recorded body for any city (or None)."""
    def fetch(url):
        if body is None:
            return None
        return json.dumps(body).encode("utf-8")
    return fetch


_SAN_DIEGO_BODY = {
    "results": [
        {
            "name": "San Diego", "latitude": 32.71533, "longitude": -117.15726,
            "timezone": "America/Los_Angeles", "population": 1394928,
            "admin1": "California", "country": "United States", "country_code": "US",
        }
    ]
}


def test_frame_weather_location_geocodes_and_publishes(tmp_path):
    app = _make_app(tmp_path, geocode=_geocoder(_SAN_DIEGO_BODY))
    started = Client(app)
    try:
        status, body = started.post_json(
            "/api/frame/settings", {"weather_location": {"query": "San Diego, CA"}}
        )
        assert status == 200
        assert body["settings"]["weather_location"] == {
            "name": "San Diego, California, United States",
            "latitude": 32.72,
            "longitude": -117.16,
            "timezone": "America/Los_Angeles",
        }
        published = _frame_doc(app)["settings"]["weather_location"]
        assert published["name"] == "San Diego, California, United States"
    finally:
        started.close()


def test_frame_weather_location_no_match_is_a_json_400(tmp_path):
    app = _make_app(tmp_path, geocode=_geocoder({"generationtime_ms": 0.1}))
    started = Client(app)
    try:
        status, body = started.post_json(
            "/api/frame/settings", {"weather_location": {"query": "Nowhereville, ZZ"}}
        )
        assert status == 400
        assert "Nowhereville, ZZ" in body["error"]
    finally:
        started.close()


def test_slow_geocoder_does_not_block_other_writes(tmp_path):
    # The geocode runs before the library write lock is taken, so a slow geocoder
    # (here blocked until released) must not stall a concurrent art-admin write.
    # Under the old shape (geocode under the lock) the pin below would wait out
    # the whole geocode; here it returns promptly.
    started = threading.Event()
    release = threading.Event()

    def slow_fetch(url):
        started.set()
        release.wait(10)
        return json.dumps(_SAN_DIEGO_BODY).encode("utf-8")

    app = _make_app(tmp_path, geocode=slow_fetch)
    client = Client(app)
    try:
        result = {}

        def do_geocode():
            result["status"], result["body"] = client.post_json(
                "/api/frame/settings", {"weather_location": {"query": "San Diego, CA"}}
            )

        geocode_thread = threading.Thread(target=do_geocode)
        geocode_thread.start()
        # The geocode is in flight (and would be holding the lock in the old code).
        assert started.wait(5), "the geocode never started"

        # A concurrent write completes without waiting out the blocked geocode.
        begin = time.monotonic()
        status, body = client.post_json(
            "/api/frame/pin", {"frame": FRAME, "what": "weather", "duration": "forever"}
        )
        elapsed = time.monotonic() - begin
        assert status == 200
        assert elapsed < 3.0, f"a concurrent write stalled {elapsed:.1f}s on the geocode"

        # Let the geocode finish and confirm it still stores its result.
        release.set()
        geocode_thread.join(10)
        assert result["status"] == 200
        assert result["body"]["settings"]["weather_location"]["name"] == (
            "San Diego, California, United States"
        )
    finally:
        release.set()
        client.close()


def test_frame_weather_location_overlong_query_is_a_json_400(tmp_path):
    app = _make_app(tmp_path, geocode=_geocoder(_SAN_DIEGO_BODY))
    started = Client(app)
    try:
        status, body = started.post_json(
            "/api/frame/settings", {"weather_location": {"query": "x" * 200}}
        )
        assert status == 400
        assert "error" in body
    finally:
        started.close()


def test_frame_weather_location_unreachable_is_a_json_502(tmp_path):
    app = _make_app(tmp_path, geocode=_geocoder(None))
    started = Client(app)
    try:
        status, body = started.post_json(
            "/api/frame/settings", {"weather_location": {"query": "San Diego, CA"}}
        )
        assert status == 502
        assert "error" in body
    finally:
        started.close()


def test_frame_pin_sets_and_publishes_the_pin(client):
    status, body = client.post_json(
        "/api/frame/pin", {"frame": FRAME, "what": "weather", "duration": "forever"}
    )
    assert status == 200
    assert body["pin"]["what"] == "weather"
    assert body["pin"]["until"] is None
    assert _frame_doc(client.app)["frames"][FRAME]["pin"]["what"] == "weather"


def test_frame_pin_art_captures_the_current_piece(tmp_path):
    history = tmp_path / "public" / "art-history.json"
    history.parent.mkdir(parents=True, exist_ok=True)
    history.write_text(
        json.dumps({"current": {"file": "a.jpg", "id": "Photos/a.jpg", "title": "X"}, "history": []}),
        encoding="utf-8",
    )
    app = _make_app(tmp_path, art_history=history)
    started = Client(app)
    try:
        status, body = started.post_json(
            "/api/frame/pin", {"frame": FRAME, "what": "art", "duration": "forever"}
        )
        assert status == 200
        assert body["pin"]["piece"] == "Photos/a.jpg"
    finally:
        started.close()


def test_frame_pin_missing_field_is_a_json_400(client):
    status, body = client.post_json("/api/frame/pin", {"frame": FRAME, "what": "weather"})
    assert status == 400
    assert "error" in body


def test_frame_pin_bad_duration_is_a_json_400(client):
    status, body = client.post_json(
        "/api/frame/pin", {"frame": FRAME, "what": "weather", "duration": "2h"}
    )
    assert status == 400
    assert "error" in body


def test_frame_unpin_clears_the_pin(client):
    client.post_json("/api/frame/pin", {"frame": FRAME, "what": "weather", "duration": "forever"})
    status, body = client.post_json("/api/frame/unpin", {"frame": FRAME})
    assert status == 200
    assert body["pin"] is None
    assert _frame_doc(client.app)["frames"][FRAME]["pin"] is None


def test_frame_pin_seq_increases(client):
    _, first = client.post_json(
        "/api/frame/pin", {"frame": FRAME, "what": "weather", "duration": "forever"}
    )
    _, second = client.post_json(
        "/api/frame/pin", {"frame": FRAME, "what": "art", "duration": "forever"}
    )
    assert second["pin"]["seq"] > first["pin"]["seq"]


def test_frame_routes_require_the_header_guard(client):
    for path, payload in (
        ("/api/frame/settings", {"now_playing_kinds": ["music"]}),
        ("/api/frame/pin", {"frame": FRAME, "what": "weather", "duration": "forever"}),
        ("/api/frame/unpin", {"frame": FRAME}),
    ):
        status, body = client.post_json(path, payload, header=False)
        assert status == 403, path
        assert "error" in body
    # Nothing was written: the pin is still unset.
    assert _frame_doc(client.app)["frames"][FRAME]["pin"] is None


# --------------------------------------------------------------------------- #
# Frame-scoped art commands and per-frame isolation over HTTP
# --------------------------------------------------------------------------- #


def test_art_command_without_frame_reaches_every_frame(client):
    # A command with no frame is null-scoped: compatible with today, every frame
    # acts on it.
    status, body = client.post_json("/api/art/command", {"action": "next"})
    assert status == 200
    assert body["command"]["frame"] is None
    assert _control(client.app)["command"]["frame"] is None


def test_art_command_with_frame_is_scoped(client):
    status, body = client.post_json(
        "/api/art/command", {"action": "next", "frame": OTHER}
    )
    assert status == 200
    assert body["command"]["frame"] == OTHER
    assert _control(client.app)["command"]["frame"] == OTHER


def test_art_command_unknown_frame_is_a_404(client):
    status, body = client.post_json(
        "/api/art/command", {"action": "next", "frame": "living-room"}
    )
    assert status == 404
    assert "error" in body
    # Nothing was recorded: the control document still carries no command.
    assert _control(client.app)["command"] is None


def test_art_command_malformed_frame_is_a_400(client):
    status, body = client.post_json(
        "/api/art/command", {"action": "next", "frame": "Office/.."}
    )
    assert status == 400
    assert "error" in body


def test_frame_pin_unknown_frame_is_a_404(client):
    status, body = client.post_json(
        "/api/frame/pin", {"frame": "living-room", "what": "weather", "duration": "forever"}
    )
    assert status == 404
    assert "error" in body


def test_frame_pin_malformed_frame_is_a_400(client):
    status, body = client.post_json(
        "/api/frame/pin", {"frame": "Office", "what": "weather", "duration": "forever"}
    )
    assert status == 400
    assert "error" in body


def test_frame_pin_touches_only_the_named_frame(client):
    client.post_json(
        "/api/frame/pin", {"frame": FRAME, "what": "weather", "duration": "forever"}
    )
    frames = _frame_doc(client.app)["frames"]
    assert frames[FRAME]["pin"]["what"] == "weather"
    assert frames[OTHER]["pin"] is None


def test_frame_settings_per_frame_quiet_hours(client):
    status, body = client.post_json(
        "/api/frame/settings", {"frame": OTHER, "quiet_hours": {"enabled": False}}
    )
    assert status == 200
    assert body["frame"] == OTHER
    assert body["quiet_hours"] == {"enabled": False}
    frames = _frame_doc(client.app)["frames"]
    assert frames[OTHER]["quiet_hours"] == {"enabled": False}
    # The nightstand still inherits the shared quiet hours.
    assert frames[FRAME]["quiet_hours"] is None


def test_frame_settings_unknown_frame_is_a_404(client):
    status, body = client.post_json(
        "/api/frame/settings", {"frame": "living-room", "quiet_hours": None}
    )
    assert status == 404
    assert "error" in body


def test_frame_doc_lists_every_frame(client):
    assert set(_frame_doc(client.app)["frames"]) == {FRAME, OTHER}


# --------------------------------------------------------------------------- #
# Ente albums are read-only over HTTP
# --------------------------------------------------------------------------- #


@pytest.fixture
def ente_client(tmp_path):
    album = tmp_path / "mirror" / "alb1"
    album.mkdir(parents=True)
    _write_image(album / "f1.jpg")
    (album / "album.json").write_text(
        json.dumps(
            {"title": "Album One", "updated_at": 1,
             "files": {"f1": {"updated_at": 1, "hash": "h", "ext": "jpg"}}}
        ),
        encoding="utf-8",
    )
    app = _make_app(tmp_path, ente=True)
    app.publish()
    started = Client(app)
    yield started
    started.close()


def test_http_delete_ente_piece_returns_409_json_error(ente_client):
    status, body = ente_client.post_json("/api/art/delete", {"id": "ente-alb1/f1.jpg"})
    assert status == 409
    assert body == {"error": "This picture comes from Ente; change it in Ente."}


def test_http_create_ente_prefix_folder_returns_reserved_409(ente_client):
    status, body = ente_client.post_json("/api/art/folder/create", {"name": "ENTE-x"})
    assert status == 409
    assert body["error"] == "That folder name is reserved."
    status, body = ente_client.post_json(
        "/api/art/folder/rename", {"from": "ente-alb1", "to": "ente-other"}
    )
    assert status == 409
    assert body["error"] == "That folder name is reserved."


def test_http_enable_disable_ente_folder(ente_client):
    status, _ = ente_client.post_json(
        "/api/art/folder/enable", {"name": "ente-alb1", "enabled": False}
    )
    assert status == 200
    assert "ente-alb1" not in _control(ente_client.app)["settings"]["folders_enabled"]
    status, _ = ente_client.post_json(
        "/api/art/folder/enable", {"name": "ente-alb1", "enabled": True}
    )
    assert status == 200
    assert "ente-alb1" in _control(ente_client.app)["settings"]["folders_enabled"]


def test_main_accepts_ente_arguments(tmp_path, monkeypatch):
    captured = {}

    class Stop(Exception):
        pass

    def fake_library(*args, **kwargs):
        captured.update(kwargs)
        raise Stop

    monkeypatch.setattr(artadmin, "Library", fake_library)
    with pytest.raises(Stop):
        artadmin.main([
            "--root", str(tmp_path / "art"),
            "--public-root", str(tmp_path / "public"),
            "--state", str(tmp_path / "state.json"),
            "--ente-root", str(tmp_path / "mirror"),
            "--ente-cache", str(tmp_path / "cache"),
            "--ente-status", str(tmp_path / "status.json"),
        ])
    assert captured["ente_root"] == tmp_path / "mirror"
    assert captured["ente_cache"] == tmp_path / "cache"
    assert captured["ente_status"] == tmp_path / "status.json"


def test_main_ente_arguments_default_to_none(tmp_path, monkeypatch):
    captured = {}

    class Stop(Exception):
        pass

    def fake_library(*args, **kwargs):
        captured.update(kwargs)
        raise Stop

    monkeypatch.setattr(artadmin, "Library", fake_library)
    with pytest.raises(Stop):
        artadmin.main(["--root", str(tmp_path / "art"), "--public-root", str(tmp_path / "p"),
                       "--state", str(tmp_path / "s.json")])
    assert captured["ente_root"] is None
    assert captured["ente_cache"] is None
    assert captured["ente_status"] is None


# --------------------------------------------------------------------------- #
# Panel settings: the guarded write, the origin rule and the published document
# --------------------------------------------------------------------------- #

HOME = {"X-Snaphouse-Origin": "home"}


def _panel_doc(app: artadmin.ArtAdmin) -> dict:
    return json.loads(app.panel_settings_path.read_text(encoding="utf-8"))


def test_panel_document_is_published_at_startup_with_defaults(tmp_path):
    app = _make_app(tmp_path)
    server = artadmin.make_server(app, "127.0.0.1", 0)
    try:
        assert _panel_doc(app) == {"version": 1, "panels": {"panel": PANEL_DEFAULTS}}
    finally:
        server.server_close()


def test_panel_settings_write_saves_and_republishes(client):
    status, _ = client.post_json(
        "/api/panel/settings", {"panel": "panel", "brightness_pct": 70}, headers=HOME
    )
    assert status == 200
    assert _panel_doc(client.app)["panels"]["panel"]["brightness_pct"] == 70


def test_panel_settings_reply_is_that_panels_full_settings(client):
    status, body = client.post_json(
        "/api/panel/settings", {"panel": "panel", "night_dim_pct": 0}, headers=HOME
    )
    assert status == 200
    assert body == {"panel": "panel", "settings": {**PANEL_DEFAULTS, "night_dim_pct": 0}}


def test_panel_settings_unknown_panel_404(client):
    status, _ = client.post_json(
        "/api/panel/settings", {"panel": "nope", "brightness_pct": 70}, headers=HOME
    )
    assert status == 404


def test_panel_settings_missing_panel_id_is_404(client):
    status, _ = client.post_json("/api/panel/settings", {"brightness_pct": 70}, headers=HOME)
    assert status == 404


def test_panel_settings_invalid_value_400_and_document_unchanged(client):
    status, body = client.post_json(
        "/api/panel/settings", {"panel": "panel", "brightness_pct": 15}, headers=HOME
    )
    assert status == 400 and body["error"]
    assert _panel_doc(client.app)["panels"]["panel"] == PANEL_DEFAULTS


def test_panel_settings_requires_the_guard_header(client):
    status, _ = client.post_json(
        "/api/panel/settings", {"panel": "panel", "brightness_pct": 70}, header=False, headers=HOME
    )
    assert status == 403


@pytest.mark.parametrize("headers", [{"X-Snaphouse-Origin": "tunnel"}, {}, {"X-Snaphouse-Origin": "HOME"}])
def test_panel_settings_refused_from_tunnel_and_missing_origin(client, headers):
    status, _ = client.post_json(
        "/api/panel/settings", {"panel": "panel", "brightness_pct": 70}, headers=headers
    )
    assert status == 403
    assert _panel_doc(client.app)["panels"]["panel"] == PANEL_DEFAULTS


def test_other_routes_ignore_the_origin_header(client):
    status, _ = client.post_json("/api/art/settings", {"rotation_minutes": 30})
    assert status != 403


def test_without_panels_the_route_is_unknown(tmp_path):
    started = Client(_make_app(tmp_path, panels=()))
    try:
        status, _ = started.post_json(
            "/api/panel/settings", {"panel": "panel", "brightness_pct": 70}, headers=HOME
        )
        assert status == 404
    finally:
        started.close()


def test_main_builds_panels_from_flags(tmp_path, monkeypatch):
    captured = {}

    class Stop(Exception):
        pass

    def fake_make_server(app, host, port):
        captured["app"] = app
        raise Stop

    monkeypatch.setattr(artadmin, "make_server", fake_make_server)
    with pytest.raises(Stop):
        artadmin.main([
            "--root", str(tmp_path / "art"), "--public-root", str(tmp_path / "p"),
            "--state", str(tmp_path / "s.json"),
            "--panel-state", str(tmp_path / "panel.json"),
            "--panel", "panel", "--panel", "hall",
            "--panel-brightness", "90", "--panel-night-dim", "10",
            "--panel-night-start", "21:30", "--panel-night-end", "07:00",
            "--panel-screensaver", "off", "--panel-wait", "120",
            "--panel-screensaver-brightness", "25",
        ])
    doc = captured["app"].panels.document()["panels"]
    assert set(doc) == {"panel", "hall"}
    assert doc["hall"] == {
        "brightness_pct": 90, "night_dim_pct": 10, "night_start": "21:30",
        "night_end": "07:00", "screensaver_on": False, "screensaver_wait_s": 120,
        "screensaver_styles": ["aurora"], "screensaver_change_min": 15,
        "screensaver_pct": 25,
    }
    assert captured["app"].panel_settings_path == tmp_path / "p" / "art" / "panel-settings.json"


# --------------------------------------------------------------------------- #
# Frame crop: POST /api/art/crop
# --------------------------------------------------------------------------- #

CROP = {"x": 0.0, "y": 0.0, "w": 0.5, "h": 0.5}  # exact 5:3 on a 2000x1200 picture


def test_crop_save_publishes_it_in_the_index_and_wakes_the_thumbnail_pass(client):
    _write_image(client.app.library.root / "a.jpg", size=(2000, 1200))
    client.app.publish()
    client.app._wake.clear()

    status, body = client.post_json("/api/art/crop", {"id": "a.jpg", "crop": CROP})
    assert status == 200
    assert body == {"id": "a.jpg", "crop": CROP}
    piece = next(p for p in _index(client.app)["pieces"] if p["id"] == "a.jpg")
    assert piece["crop"] == CROP
    assert "auto_crop" in piece
    assert client.app._wake.is_set()


def test_crop_null_removes_it(client):
    _write_image(client.app.library.root / "a.jpg", size=(2000, 1200))
    client.post_json("/api/art/crop", {"id": "a.jpg", "crop": CROP})
    status, body = client.post_json("/api/art/crop", {"id": "a.jpg", "crop": None})
    assert status == 200
    assert body == {"id": "a.jpg", "crop": None}
    piece = next(p for p in _index(client.app)["pieces"] if p["id"] == "a.jpg")
    assert piece["crop"] is None


def test_crop_requires_the_header(client):
    _write_image(client.app.library.root / "a.jpg", size=(2000, 1200))
    status, _ = client.post_json("/api/art/crop", {"id": "a.jpg", "crop": CROP}, header=False)
    assert status == 403
    assert not (client.app.library.state.parent / "crops.json").exists()


def test_crop_unknown_piece_is_404(client):
    status, body = client.post_json("/api/art/crop", {"id": "nope.jpg", "crop": CROP})
    assert status == 404
    assert body["error"]


@pytest.mark.parametrize(
    "bad",
    [
        {"x": 0, "y": 0, "w": 0.5, "h": 0.1},
        {"x": "0", "y": 0, "w": 0.5, "h": 0.5},
        {"x": 0.8, "y": 0, "w": 0.5, "h": 0.5},
        {"x": 0, "y": 0, "w": 0.01, "h": 0.01},
        [],
        "crop",
        5,
    ],
)
def test_crop_bad_value_is_400_with_a_short_message(client, bad):
    _write_image(client.app.library.root / "a.jpg", size=(2000, 1200))
    status, body = client.post_json("/api/art/crop", {"id": "a.jpg", "crop": bad})
    assert status == 400
    assert body["error"]
    assert not (client.app.library.state.parent / "crops.json").exists()


def test_crop_missing_or_non_string_id_is_400(client):
    assert client.post_json("/api/art/crop", {"crop": CROP})[0] == 400
    assert client.post_json("/api/art/crop", {"id": 5, "crop": CROP})[0] == 400


def test_crop_without_a_crop_key_is_400(client):
    _write_image(client.app.library.root / "a.jpg", size=(2000, 1200))
    assert client.post_json("/api/art/crop", {"id": "a.jpg"})[0] == 400


def test_crop_nan_is_rejected(client):
    _write_image(client.app.library.root / "a.jpg", size=(2000, 1200))
    raw = b'{"id": "a.jpg", "crop": {"x": NaN, "y": 0, "w": 0.5, "h": 0.5}}'
    status, _ = client.request("POST", "/api/art/crop", body=raw, content_type="application/json")
    assert status == 400


def test_crop_an_ente_piece_is_allowed_though_ente_writes_are_not(ente_client):
    ente_client.app.library.scan()
    ente_client.app.publish()
    status, body = ente_client.post_json("/api/art/delete", {"id": "ente-alb1/f1.jpg"})
    assert status == 409
    size = next(
        (p["width"], p["height"])
        for p in _index(ente_client.app)["pieces"]
        if p["id"] == "ente-alb1/f1.jpg"
    )
    w = round(size[1] * 5 / 3 / size[0], 6)  # the largest box that fits
    crop = {"x": 0.0, "y": 0.0, "w": w, "h": w * size[0] / size[1] * 0.6}
    status, body = ente_client.post_json(
        "/api/art/crop", {"id": "ente-alb1/f1.jpg", "crop": crop}
    )
    assert status == 200, body
    piece = next(p for p in _index(ente_client.app)["pieces"] if p["id"] == "ente-alb1/f1.jpg")
    assert piece["crop"]["w"] == w


# --------------------------------------------------------------------------- #
# Per-frame art settings
# --------------------------------------------------------------------------- #


def test_settings_with_frame_seeds_and_publishes_that_frames_entry(client):
    client.post_json("/api/art/settings", {"rotate_minutes": 120})
    status, body = client.post_json(
        "/api/art/settings", {"frame": OTHER, "rotate_minutes": 30}
    )
    assert status == 200
    assert body == {
        "frame": OTHER,
        "rotate_minutes": 30,
        "folders_enabled": ["Collection"],
    }
    doc = _control(client.app)
    assert doc["settings"]["rotate_minutes"] == 120
    assert doc["frames"] == {
        OTHER: {"rotate_minutes": 30, "folders_enabled": ["Collection"]}
    }
    assert FRAME not in doc["frames"]


def test_settings_without_frame_is_unchanged_and_publishes_empty_frames(client):
    status, body = client.post_json("/api/art/settings", {"rotate_minutes": 60})
    assert status == 200
    assert body == {"rotate_minutes": 60}
    assert _control(client.app)["frames"] == {}


def test_settings_with_frame_writes_folders_enabled(client):
    client.post_json("/api/art/folder/create", {"name": "Photos"})
    status, body = client.post_json(
        "/api/art/settings", {"frame": FRAME, "folders_enabled": ["Photos"]}
    )
    assert status == 200
    assert body["folders_enabled"] == ["Photos"]
    assert _control(client.app)["frames"][FRAME]["folders_enabled"] == ["Photos"]


def test_settings_frame_unknown_is_404_malformed_is_400(client):
    status, _ = client.post_json("/api/art/settings", {"frame": "ghost", "rotate_minutes": 30})
    assert status == 404
    for bad in ("../x", "A B", 5, ""):
        status, _ = client.post_json("/api/art/settings", {"frame": bad, "rotate_minutes": 30})
        assert status == 400
    assert _control(client.app)["frames"] == {}


def test_settings_frame_validation_reuses_interval_and_folder_rules(client):
    status, _ = client.post_json("/api/art/settings", {"frame": FRAME, "rotate_minutes": 7})
    assert status == 400
    status, _ = client.post_json("/api/art/settings", {"frame": FRAME, "folders_enabled": ["Nope"]})
    assert status == 404
    status, _ = client.post_json("/api/art/settings", {"frame": FRAME, "folders_enabled": "x"})
    assert status == 400
    status, _ = client.post_json("/api/art/settings", {"frame": FRAME})
    assert status == 400
    assert _control(client.app)["frames"] == {}


def test_settings_frame_refuses_min_aspect(client):
    status, _ = client.post_json(
        "/api/art/settings", {"frame": FRAME, "rotate_minutes": 30, "min_aspect": 1.5}
    )
    assert status == 400
    assert _control(client.app)["frames"] == {}


def test_folder_enable_with_frame_is_per_frame(client):
    client.post_json("/api/art/folder/create", {"name": "Photos"})
    client.post_json("/api/art/folder/enable", {"name": "Photos", "enabled": True})
    status, body = client.post_json(
        "/api/art/folder/enable", {"name": "Photos", "enabled": False, "frame": OTHER}
    )
    assert status == 200 and body["enabled"] is False
    doc = _control(client.app)
    assert "Photos" in doc["settings"]["folders_enabled"]
    assert doc["frames"][OTHER]["folders_enabled"] == ["Collection"]
    photos = [f for f in _index(client.app)["folders"] if f["name"] == "Photos"][0]
    assert photos["enabled"] is True and photos["frames"] == {OTHER: False}
    status, _ = client.post_json(
        "/api/art/folder/enable", {"name": "Photos", "enabled": True, "frame": "ghost"}
    )
    assert status == 404


def test_publish_leaves_out_frames_not_in_the_inventory(tmp_path):
    app = _make_app(tmp_path, frames=(FRAME, OTHER))
    app.library.set_frame_settings(OTHER, rotate_minutes=30)
    app.library.set_frame_settings("gone", rotate_minutes=30)
    app.publish()
    assert set(_control(app)["frames"]) == {OTHER}
    assert set(_index(app)["folders"][0]["frames"]) == {OTHER}
    # Stored, not deleted.
    assert "gone" in app.library.control()["frames"]


def test_settings_frame_malformed_id_on_folder_enable_is_400(client):
    for bad in ("A B", 5):
        status, _ = client.post_json(
            "/api/art/folder/enable", {"name": "Collection", "enabled": True, "frame": bad}
        )
        assert status == 400


def test_settings_frame_bool_interval_is_400(client):
    status, _ = client.post_json("/api/art/settings", {"frame": FRAME, "rotate_minutes": True})
    assert status == 400
    assert _control(client.app)["frames"] == {}


def test_settings_frame_duplicate_folders_collapsed(client):
    status, body = client.post_json(
        "/api/art/settings", {"frame": FRAME, "folders_enabled": ["Collection", "Collection"]}
    )
    assert status == 200
    assert body["folders_enabled"] == ["Collection"]


def test_settings_frame_non_string_folder_is_400(client):
    status, _ = client.post_json("/api/art/settings", {"frame": FRAME, "folders_enabled": [5]})
    assert status == 400
    assert _control(client.app)["frames"] == {}


# --------------------------------------------------------------------------- #
# Boards, schedule, board pin and Show now over HTTP (frame boards, hub config)
# --------------------------------------------------------------------------- #

_BOARD = {
    "name": "Desk day",
    "layout": "focus",
    "slots": [{"block": "time", "options": {}}, None, None, None, None],
}


def _save_board(client, **changes):
    board = json.loads(json.dumps(_BOARD))
    board.update(changes)
    return client.post_json("/api/frame/boards/save", {"board": board})


def _entry(board="desk-day", **changes):
    entry = {
        "board": board,
        "days": ["mon", "tue"],
        "start": "09:00",
        "end": "17:00",
        "alternate_art_minutes": None,
    }
    entry.update(changes)
    return entry


@pytest.mark.parametrize(
    "path,payload",
    [
        ("/api/frame/boards/save", {"board": _BOARD}),
        ("/api/frame/boards/delete", {"id": "x"}),
        ("/api/frame/schedule", {"frame": FRAME, "schedule": []}),
        ("/api/art/command", {"action": "show_board", "board": "x", "frame": FRAME}),
    ],
)
def test_board_writes_need_the_guard_header(client, path, payload):
    status, _ = client.post_json(path, payload, header=False)
    assert status == 403


def test_save_board_creates_and_publishes(client):
    status, body = _save_board(client)
    assert status == 200
    assert body["board"]["id"] == "desk-day"
    assert _frame_doc(client.app)["boards"] == [body["board"]]


def test_save_board_replaces_by_id(client):
    _save_board(client)
    status, body = _save_board(client, id="desk-day", name="Renamed")
    assert status == 200
    assert [b["name"] for b in _frame_doc(client.app)["boards"]] == ["Renamed"]


def test_save_board_refusals_are_json_400(client):
    for payload in ({"board": {**_BOARD, "layout": "nope"}}, {"board": "x"}, {}, {"board": None}):
        status, body = client.post_json("/api/frame/boards/save", payload)
        assert status == 400
        assert isinstance(body["error"], str) and body["error"]
    assert _frame_doc(client.app)["boards"] == []


def test_delete_board_ok_unknown_and_in_use(client):
    _save_board(client)
    _save_board(client, name="Evening")
    client.post_json("/api/frame/schedule", {"frame": FRAME, "schedule": [_entry("evening")]})
    status, body = client.post_json("/api/frame/boards/delete", {"id": "evening"})
    assert status == 409
    assert "used" in body["error"]
    status, body = client.post_json("/api/frame/boards/delete", {"id": "ghost"})
    assert status == 404
    status, body = client.post_json("/api/frame/boards/delete", {"id": "desk-day"})
    assert (status, body) == (200, {"id": "desk-day"})
    assert [b["id"] for b in _frame_doc(client.app)["boards"]] == ["evening"]
    status, _ = client.post_json("/api/frame/boards/delete", {})
    assert status == 400


def test_delete_pinned_board_is_409_then_ok_after_unpin(client):
    _save_board(client)
    status, body = client.post_json(
        "/api/frame/pin",
        {"frame": OTHER, "what": "board", "board": "desk-day", "duration": "forever"},
    )
    assert status == 200 and body["pin"]["board"] == "desk-day"
    assert client.post_json("/api/frame/boards/delete", {"id": "desk-day"})[0] == 409
    client.post_json("/api/frame/unpin", {"frame": OTHER})
    assert client.post_json("/api/frame/boards/delete", {"id": "desk-day"})[0] == 200


def test_pin_board_validation(client):
    _save_board(client)
    pin = {"frame": FRAME, "duration": "forever"}
    assert client.post_json("/api/frame/pin", {**pin, "what": "board"})[0] == 400
    assert client.post_json("/api/frame/pin", {**pin, "what": "board", "board": "ghost"})[0] == 404
    assert client.post_json("/api/frame/pin", {**pin, "what": "board", "board": 3})[0] == 400
    assert client.post_json("/api/frame/pin", {**pin, "what": "weather", "board": "desk-day"})[0] == 400
    status, body = client.post_json("/api/frame/pin", {**pin, "what": "weather"})
    assert status == 200 and body["pin"]["board"] is None
    assert _frame_doc(client.app)["frames"][FRAME]["pin"]["board"] is None


def test_schedule_write_replies_and_publishes(client):
    _save_board(client)
    status, body = client.post_json(
        "/api/frame/schedule",
        {"frame": OTHER, "schedule": [_entry()], "gap_minutes": 15},
    )
    assert status == 200
    assert body["gap_minutes"] == 15
    assert body["schedule"][0]["board"] == "desk-day"
    doc = _frame_doc(client.app)["frames"]
    assert doc[OTHER]["schedule"] == body["schedule"]
    assert doc[OTHER]["gap_minutes"] == 15
    assert doc[FRAME]["schedule"] == [] and doc[FRAME]["gap_minutes"] == 5


def test_schedule_refusals_are_plain_sentences(client):
    _save_board(client)
    _save_board(client, name="Evening")
    status, body = client.post_json(
        "/api/frame/schedule",
        {"frame": FRAME, "schedule": [_entry(), _entry("evening", start="16:00", end="18:00")]},
    )
    assert status == 400
    assert "Desk day" in body["error"] and "Evening" in body["error"]
    status, body = client.post_json(
        "/api/frame/schedule",
        {"frame": FRAME, "schedule": [_entry(alternate_art_minutes=5)], "gap_minutes": 10},
    )
    assert status == 400 and "gap" in body["error"]
    assert client.post_json("/api/frame/schedule", {"frame": FRAME, "schedule": "x"})[0] == 400
    assert client.post_json("/api/frame/schedule", {"frame": FRAME})[0] == 400
    assert _frame_doc(client.app)["frames"][FRAME]["schedule"] == []


def test_schedule_unknown_and_malformed_frame(client):
    assert client.post_json("/api/frame/schedule", {"frame": "ghost", "schedule": []})[0] == 404
    assert client.post_json("/api/frame/schedule", {"frame": "Bad Frame", "schedule": []})[0] == 400
    assert client.post_json("/api/frame/schedule", {"schedule": []})[0] == 400


def test_show_board_command(client):
    _save_board(client)
    status, body = client.post_json(
        "/api/art/command", {"action": "show_board", "board": "desk-day", "frame": OTHER}
    )
    assert status == 200
    command = body["command"]
    assert command["action"] == "show_board"
    assert command["board"] == "desk-day"
    assert command["frame"] == OTHER
    assert command["piece"] is None
    issued = datetime.fromisoformat(command["issued_at"])
    hold = datetime.fromisoformat(command["hold_until"])
    assert hold.utcoffset() is not None
    assert hold - issued == timedelta(minutes=10)
    assert hold.isoformat() == (issued + timedelta(minutes=10)).isoformat()
    assert _control(client.app)["command"] == command


def test_show_board_refusals(client):
    _save_board(client)
    ok = {"action": "show_board", "board": "desk-day", "frame": FRAME}
    assert client.post_json("/api/art/command", {**ok, "board": None})[0] == 400
    assert client.post_json("/api/art/command", {k: v for k, v in ok.items() if k != "board"})[0] == 400
    assert client.post_json("/api/art/command", {**ok, "board": 4})[0] == 400
    assert client.post_json("/api/art/command", {**ok, "board": "ghost"})[0] == 404
    assert client.post_json("/api/art/command", {**ok, "frame": None})[0] == 400
    assert client.post_json("/api/art/command", {k: v for k, v in ok.items() if k != "frame"})[0] == 400
    assert client.post_json("/api/art/command", {**ok, "frame": "ghost"})[0] == 404
    assert client.post_json("/api/art/command", {**ok, "piece": "x.jpg"})[0] == 400
    assert _control(client.app)["command"] is None


def test_other_commands_refuse_a_board_and_carry_nulls(client):
    status, body = client.post_json("/api/art/command", {"action": "next", "board": "desk-day"})
    assert status == 400
    status, body = client.post_json("/api/art/command", {"action": "next"})
    assert status == 200
    assert body["command"]["board"] is None
    assert body["command"]["hold_until"] is None


def test_old_stored_command_publishes_null_board_fields(tmp_path):
    app = _make_app(tmp_path)
    app.library.state.parent.mkdir(parents=True, exist_ok=True)
    app.library.state.write_text(json.dumps({
        "settings": {}, "command": {"seq": 3, "action": "next", "piece": None,
                                    "issued_at": "2026-11-09T06:59:10-08:00"}}))
    app.publish()
    command = _control(app)["command"]
    assert command["board"] is None and command["hold_until"] is None


def test_schedule_null_gap_is_a_400_and_absent_keeps_it(client):
    _save_board(client)
    client.post_json("/api/frame/schedule", {"frame": FRAME, "schedule": [], "gap_minutes": 20})
    status, body = client.post_json(
        "/api/frame/schedule", {"frame": FRAME, "schedule": [], "gap_minutes": None}
    )
    assert status == 400 and body["error"]
    assert _frame_doc(client.app)["frames"][FRAME]["gap_minutes"] == 20
    status, body = client.post_json("/api/frame/schedule", {"frame": FRAME, "schedule": []})
    assert status == 200 and body["gap_minutes"] == 20


def test_hold_until_is_exactly_ten_minutes_after_issue_under_a_fixed_clock(tmp_path):
    app = _make_app(tmp_path)
    app.library._clock = lambda: 1_700_000_000.0
    app.frame.save_board(_board_for_clock())
    command = app.library.command("show_board", None, FRAME, "desk-day")
    issued = datetime.fromisoformat(command["issued_at"])
    assert issued.timestamp() == 1_700_000_000.0
    assert datetime.fromisoformat(command["hold_until"]).timestamp() == 1_700_000_600.0
    assert datetime.fromisoformat(command["hold_until"]).utcoffset() is not None


def _board_for_clock():
    return json.loads(json.dumps(_BOARD))


def test_panel_settings_accepts_a_signed_in_member(client):
    status, _ = client.post_json(
        "/api/panel/settings", {"panel": "panel", "brightness_pct": 75},
        headers={"X-Snaphouse-Origin": "member"},
    )
    assert status == 200
    assert _panel_doc(client.app)["panels"]["panel"]["brightness_pct"] == 75
