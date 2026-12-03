"""board-data.json: one builder per block, the writer, and what each source can lack."""

from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from snaphouse import boarddata, icscal

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 3, 8, 10, 0, tzinfo=TZ)
FIXTURES = Path(__file__).resolve().parents[1] / "js" / "fixtures"


def homebody_doc() -> dict:
    garage = json.loads((FIXTURES / "homebody-garage.json").read_text())["garage"]
    litter = json.loads((FIXTURES / "homebody-litter.json").read_text())
    return {
        "version": 1,
        "updated": "2026-03-08T14:59:30Z",
        "thermostat": {"reachable": True, "mode": "cool", "setpoint_f": 72.0, "temperature_f": 74.3},
        "garage": garage,
        "litter": litter,
    }


def ev(title, hour, day=8, all_day=False):
    start = datetime(2026, 3, day, hour, 0, tzinfo=TZ)
    end = datetime(2026, 3, day, hour + 1, 0, tzinfo=TZ) if not all_day else datetime(2026, 3, day + 1, 0, 0, tzinfo=TZ)
    if all_day:
        start = datetime(2026, 3, day, 0, 0, tzinfo=TZ)
    return icscal.Event(start, end, title, all_day)


def view(cid="cal-1", kind="google", color="#336699", stale=False, events=(), last_ok=NOW):
    return boarddata.CalendarView(id=cid, kind=kind, color=color, stale=stale, events=list(events), last_ok=last_ok)


def ctx(**kw):
    base = dict(now=NOW, homebody=homebody_doc(), calendars=[], previous=None, tz=TZ)
    base.update(kw)
    return boarddata.Context(**base)


# --------------------------------------------------------------------------- #
# document shape
# --------------------------------------------------------------------------- #


def test_document_has_every_block_with_the_envelope():
    doc = boarddata.build_document(ctx())
    assert doc["version"] == 1
    assert doc["generated_at"] == "2026-03-08T14:00:00Z"
    assert list(doc["blocks"]) == ["calendar", "indoor", "garage", "litter", "printer", "claude"]
    for block in doc["blocks"].values():
        assert set(block) == {"as_of", "stale_after_s", "data"}
        assert isinstance(block["stale_after_s"], int) and block["stale_after_s"] > 0


def test_placeholders_for_printer_and_claude():
    doc = boarddata.build_document(ctx())
    assert doc["blocks"]["printer"] == {"as_of": None, "stale_after_s": 300, "data": None}
    assert doc["blocks"]["claude"] == {"as_of": None, "stale_after_s": 600, "data": None}


def test_a_previous_document_never_fills_the_printer_or_claude_blocks():
    previous = {"blocks": {"claude": {"as_of": "2026-03-08T13:59:00Z", "stale_after_s": 600, "data": {"used": 1}},
                           "printer": {"as_of": "2026-03-08T13:59:00Z", "stale_after_s": 300, "data": {"x": 1}}}}
    doc = boarddata.build_document(ctx(previous=previous))
    assert doc["blocks"]["claude"]["data"] is None and doc["blocks"]["printer"]["data"] is None


def test_claude_block_comes_from_the_feed():
    data = {"limits": [{"id": "weekly", "label": "Week", "percent": 7, "resets_at": "2026-03-12T14:00:00Z"}]}
    doc = boarddata.build_document(ctx(claude=(NOW, data)))
    assert doc["blocks"]["claude"] == {"as_of": "2026-03-08T14:00:00Z", "stale_after_s": 600, "data": data}
    cleared = boarddata.build_document(ctx(claude=(NOW, None)))
    assert cleared["blocks"]["claude"] == {"as_of": "2026-03-08T14:00:00Z", "stale_after_s": 600, "data": None}
    bad = boarddata.build_document(ctx(claude=("x", [1])))
    assert bad["blocks"]["claude"] == {"as_of": None, "stale_after_s": 600, "data": None}


PRINTER_DATA = {"state": "printing", "percent": 42, "minutes_left": 75, "name": "Example part",
                "finished_at": None, "failed_at": None, "online": True, "urgent": None}


def test_printer_block_copies_only_the_known_tile_fields():
    as_of = NOW - timedelta(seconds=20)
    data = dict(PRINTER_DATA, serial="0AAAAAAAAAAAAAA", extra=1)
    block = boarddata.build_document(ctx(printer=(as_of, data)))["blocks"]["printer"]
    assert block == {"as_of": "2026-03-08T13:59:40Z", "stale_after_s": 300, "data": PRINTER_DATA}


def test_printer_block_nulls_values_of_the_wrong_shape():
    bad = {"state": "exploding", "percent": 400, "minutes_left": "x", "name": 5,
           "finished_at": "yesterday", "failed_at": 3, "online": "yes", "urgent": "other"}
    block = boarddata.build_document(ctx(printer=(NOW, bad)))["blocks"]["printer"]
    assert block["data"] is None  # an unknown state means no usable data
    ok_state = dict(bad, state="finished")
    data = boarddata.build_document(ctx(printer=(NOW, ok_state)))["blocks"]["printer"]["data"]
    assert data == {"state": "finished", "percent": None, "minutes_left": None, "name": None,
                    "finished_at": None, "failed_at": None, "online": False, "urgent": None}


def test_printer_block_with_no_data_keeps_as_of():
    block = boarddata.build_document(ctx(printer=(NOW, None)))["blocks"]["printer"]
    assert block == {"as_of": "2026-03-08T14:00:00Z", "stale_after_s": 300, "data": None}
    block = boarddata.build_document(ctx(printer=(None, None)))["blocks"]["printer"]
    assert block == {"as_of": None, "stale_after_s": 300, "data": None}


def test_builders_are_one_function_per_block():
    assert list(boarddata.BUILDERS) == list(boarddata.BLOCKS)
    assert all(callable(f) for f in boarddata.BUILDERS.values())


def test_one_failing_builder_blanks_only_its_block():
    def boom(c):
        raise RuntimeError("source exploded")

    original = boarddata.BUILDERS["garage"]
    boarddata.BUILDERS["garage"] = boom
    try:
        doc = boarddata.build_document(ctx())
    finally:
        boarddata.BUILDERS["garage"] = original
    assert doc["blocks"]["garage"]["data"] is None
    assert doc["blocks"]["indoor"]["data"] is not None


# --------------------------------------------------------------------------- #
# calendar
# --------------------------------------------------------------------------- #


def test_calendar_block_merges_sorts_and_drops_finished_events():
    a = view("cal-1", events=[ev("Later", 15), ev("Done", 8), ev("Tomorrow", 9, day=9)])
    b = view("cal-2", kind="proton", color=None, events=[ev("Soon", 11), ev("Holiday", 0, all_day=True)])
    block = boarddata.build_document(ctx(calendars=[a, b]))["blocks"]["calendar"]
    titles = [e["title"] for e in block["data"]["events"]]
    assert titles == ["Holiday", "Soon", "Later", "Tomorrow"]
    first = block["data"]["events"][1]
    assert first == {"calendar": "cal-2", "start": "2026-03-08T11:00:00-04:00",
                     "end": "2026-03-08T12:00:00-04:00", "title": "Soon", "all_day": False}
    assert block["data"]["calendars"] == [
        {"id": "cal-1", "kind": "google", "color": "#336699", "stale": False},
        {"id": "cal-2", "kind": "proton", "color": None, "stale": False},
    ]
    assert block["as_of"] == "2026-03-08T14:00:00Z"
    assert block["stale_after_s"] == 1800


def test_calendar_events_are_capped_at_twelve():
    many = view(events=[ev(f"E{i}", 11 if i < 12 else 12) for i in range(30)])
    events = boarddata.build_document(ctx(calendars=[many]))["blocks"]["calendar"]["data"]["events"]
    assert len(events) == 12


def test_stale_calendar_keeps_its_events_and_is_flagged():
    a = view("cal-1", stale=True, events=[ev("Kept", 12)], last_ok=None)
    block = boarddata.build_document(ctx(calendars=[a]))["blocks"]["calendar"]
    assert block["data"]["calendars"][0]["stale"] is True
    assert [e["title"] for e in block["data"]["events"]] == ["Kept"]
    assert block["as_of"] is None


def test_no_calendars_gives_empty_lists():
    block = boarddata.build_document(ctx())["blocks"]["calendar"]
    assert block["data"] == {"calendars": [], "events": []} and block["as_of"] is None


# --------------------------------------------------------------------------- #
# homebody blocks
# --------------------------------------------------------------------------- #


def test_indoor_garage_and_litter_from_homebody():
    blocks = boarddata.build_document(ctx())["blocks"]
    assert blocks["indoor"]["data"] == {"temp_f": 74.3, "target_f": 72.0, "mode": "cool"}
    assert blocks["indoor"]["as_of"] == "2026-03-08T14:59:30Z"
    assert blocks["garage"]["data"] == {
        "state": "closed", "since": "2026-11-14T17:40:03Z", "since_approximate": False,
        "last_known_state": "closed", "position": 0, "link_up": True,
        "last_seen": "2026-11-14T18:02:11Z", "obstruction": False, "lockout": False,
    }
    assert blocks["litter"]["data"] == {
        "signed_in": True, "online": True, "state": "ready", "state_text": "Ready",
        "drawer_percent": 72, "drawer_full": False, "litter_percent": 91,
        "last_visit": "2026-11-25T20:22:20Z",
    }


def test_litter_block_never_carries_names_or_weights():
    text = json.dumps(boarddata.build_document(ctx())["blocks"]["litter"])
    for word in ("Tabby", "Smokey", "weight", "pet-1", "11.4"):
        assert word not in text


def test_garage_block_copies_only_tile_fields():
    text = json.dumps(boarddata.build_document(ctx())["blocks"]["garage"])
    assert "recent" not in text and "settings" not in text and "origin" not in text


def test_missing_homebody_file_blanks_those_three_blocks_only():
    doc = boarddata.build_document(ctx(homebody=None, calendars=[view(events=[ev("Kept", 12)])]))
    for name in ("indoor", "garage", "litter"):
        assert doc["blocks"][name] == {"as_of": None, "stale_after_s": doc["blocks"][name]["stale_after_s"], "data": None}
    assert doc["blocks"]["calendar"]["data"]["events"]


@pytest.mark.parametrize("key", ["thermostat", "garage", "litter"])
def test_a_missing_or_null_key_blanks_that_block_alone(key):
    for value in (None, "x", 5, []):
        source = homebody_doc()
        source[key] = value
        blocks = boarddata.build_document(ctx(homebody=source))["blocks"]
        mine = {"thermostat": "indoor"}.get(key, key)
        assert blocks[mine]["data"] is None
        others = {"indoor", "garage", "litter"} - {mine}
        assert all(blocks[o]["data"] is not None for o in others)
    del_source = homebody_doc()
    del del_source[key]
    assert boarddata.build_document(ctx(homebody=del_source))["blocks"][{"thermostat": "indoor"}.get(key, key)]["data"] is None


def test_hostile_homebody_values_are_not_copied_through():
    source = homebody_doc()
    source["thermostat"] = {"temperature_f": "hot", "setpoint_f": True, "mode": "x" * 500}
    source["garage"]["door"]["state"] = {"a": 1}
    source["litter"]["robot"]["drawer_percent"] = 900
    blocks = boarddata.build_document(ctx(homebody=source))["blocks"]
    assert blocks["indoor"]["data"] == {"temp_f": None, "target_f": None, "mode": None}
    assert blocks["garage"]["data"] is None
    assert blocks["litter"]["data"]["drawer_percent"] is None


def test_load_homebody_reads_a_file_and_survives_bad_ones(tmp_path):
    path = tmp_path / "homebody.json"
    assert boarddata.load_homebody(path) is None
    path.write_text("{not json")
    assert boarddata.load_homebody(path) is None
    path.write_text("[1]")
    assert boarddata.load_homebody(path) is None
    path.write_text(json.dumps(homebody_doc()))
    assert boarddata.load_homebody(path)["version"] == 1
    path.write_text(" " * (boarddata.MAX_SOURCE_BYTES + 1))
    assert boarddata.load_homebody(path) is None


# --------------------------------------------------------------------------- #
# the writer
# --------------------------------------------------------------------------- #


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_writer_is_atomic_0644_and_skips_unchanged_documents(tmp_path):
    out = tmp_path / "public" / "boards"
    out.mkdir(parents=True)
    path = out / "board-data.json"
    clock = Clock()
    writer = boarddata.Writer(path, clock=clock)
    doc = boarddata.build_document(ctx())
    assert writer.publish(doc) is True
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o644
    assert json.loads(path.read_text())["version"] == 1
    assert [p.name for p in out.iterdir()] == ["board-data.json"]  # no temp file left
    mtime = os.stat(path).st_mtime_ns
    later = boarddata.build_document(ctx(now=NOW.replace(minute=1)))  # only generated_at differs
    clock.t += 30
    assert writer.publish(later) is False
    assert os.stat(path).st_mtime_ns == mtime
    clock.t += 31
    assert writer.publish(later) is True  # generated_at refreshed after a minute
    assert json.loads(path.read_text())["generated_at"] == later["generated_at"]


def test_writer_writes_at_once_when_a_block_changes(tmp_path):
    path = tmp_path / "board-data.json"
    clock = Clock()
    writer = boarddata.Writer(path, clock=clock)
    assert writer.publish(boarddata.build_document(ctx()))
    changed = homebody_doc()
    changed["garage"]["door"]["state"] = "open"
    clock.t += 1
    assert writer.publish(boarddata.build_document(ctx(homebody=changed))) is True
    assert json.loads(path.read_text())["blocks"]["garage"]["data"]["state"] == "open"


def test_writer_failure_does_not_raise(tmp_path):
    writer = boarddata.Writer(tmp_path / "missing-dir" / "board-data.json", clock=Clock())
    assert writer.publish(boarddata.build_document(ctx())) is False


def test_load_previous_reads_the_published_file(tmp_path):
    path = tmp_path / "board-data.json"
    assert boarddata.load_previous(path) is None
    path.write_text(json.dumps(boarddata.build_document(ctx())))
    assert boarddata.load_previous(path)["version"] == 1
    path.write_text("nope")
    assert boarddata.load_previous(path) is None
