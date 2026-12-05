"""The hub's render path against the byte copy of nightstand's contract fixture.

The fixture is copied from nightstand ``tests/fixtures/preview-contract/`` and refreshed
whenever the pin is bumped (see AGENTS.md, "Board preview"). The comparison is the same
area test nightstand uses: at most 3 percent of pixels may differ.
"""

from __future__ import annotations

import io
import json
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from PIL import Image, ImageChops

from snaphouse import boardpreview
from snaphouse.boardpreview import PreviewApp, PreviewService

FIXTURE = Path(__file__).parent / "fixtures" / "board-preview"
TOLERANCE = 0.03
HOME = {"X-Snaphouse-Origin": "home", "X-Snaphouse": "1"}


def _service(tmp_path):
    meta = json.loads((FIXTURE / "meta.json").read_text())
    tz = ZoneInfo(meta["tz"])
    now = datetime.fromisoformat(meta["now"]).astimezone(tz)
    (tmp_path / "board-data.json").write_bytes((FIXTURE / "board-data.json").read_bytes())
    (tmp_path / "frame-control.json").write_text(json.dumps({
        "settings": {"weather_location": {"name": "Testville", "latitude": 1.0, "longitude": 2.0,
                                          "timezone": meta["tz"]}},
        "frames": {},
    }))
    forecast = (FIXTURE / "forecast.json").read_bytes()
    return PreviewService(
        board_data_path=tmp_path / "board-data.json",
        frame_control_path=tmp_path / "frame-control.json",
        clock=lambda: now,
        zone=tz,
        fetch_forecast=lambda lat, lon, zone: forecast,
    )


def test_hub_matches_contract_fixture(tmp_path):
    pytest.importorskip("nightstand.preview", reason="nightstand is only installed with the hub extra")
    draft = json.loads((FIXTURE / "draft.json").read_text())
    app = PreviewApp(_service(tmp_path))
    status, headers, payload = app.handle("POST", "/api/board-preview", HOME, json.dumps(draft).encode())
    assert status == 200
    actual = Image.open(io.BytesIO(payload)).convert("RGB")
    expected = Image.open(FIXTURE / "expected.png").convert("RGB")
    assert actual.size == expected.size
    diff = ImageChops.difference(actual, expected)
    total = actual.width * actual.height
    differing = sum(c for c, color in diff.getcolors(total) if color != (0, 0, 0))
    assert differing / total <= TOLERANCE, f"{differing / total:.2%} of pixels differ"
    info = json.loads(headers["X-Board-Preview"])
    # The fixture's litter envelope is three hours old on purpose, so that tile reads stale.
    assert info["slots"] == ["live", "live", "live", "live", "stale", "live", "live"]
    assert len(payload) < 60_000


def test_contract_fixture_render_time(tmp_path):
    pytest.importorskip("nightstand.preview", reason="nightstand is only installed with the hub extra")
    draft = json.loads((FIXTURE / "draft.json").read_text())
    service = _service(tmp_path)
    start = time.perf_counter()
    service.render(draft)
    assert time.perf_counter() - start < 2.0


def test_fixture_copy_is_invented_and_dash_free():
    text = "".join(p.read_text() for p in FIXTURE.glob("*.json"))
    assert chr(0x2014) not in text and chr(0x2013) not in text
