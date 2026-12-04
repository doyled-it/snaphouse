"""Tests for the pure board spec (lib/snaphouse/boardspec.py).

The layout and block-fit tables here are the contract the nightstand repo copies.
``tests/python/fixtures/boardspec-table.json`` is the byte-copyable form; set
``SNAPHOUSE_REGEN_BOARDSPEC=1`` and run this file to rewrite it after a deliberate change.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from snaphouse import boardspec
from snaphouse.boardspec import BoardSpecError, validate_board

FIXTURE = Path(__file__).parent / "fixtures" / "boardspec-table.json"


def _board(layout="focus", slots=None, **extra):
    count = len(boardspec.LAYOUTS[layout])
    board = {
        "id": "desk",
        "name": "Desk",
        "layout": layout,
        "slots": slots if slots is not None else [None] * count,
    }
    board.update(extra)
    return board


# -- tables ---------------------------------------------------------------- #


def test_layout_table():
    assert {k: list(v) for k, v in boardspec.LAYOUTS.items()} == {
        "focus": ["large", "small", "small", "small", "small"],
        "one-big-four": ["large", "small", "small", "small", "small"],
        "six": ["small"] * 6,
        "two-wide-four": ["wide", "wide", "small", "small", "small", "small"],
        "dense": ["large"] + ["small"] * 6,
    }
    assert list(boardspec.LAYOUTS) == [
        "focus", "one-big-four", "six", "two-wide-four", "dense",
    ]


def test_block_fit_table():
    assert boardspec.BLOCKS == (
        "time", "weather", "temp", "calendar", "garage", "litter", "printer", "claude",
    )
    for block in boardspec.BLOCKS:
        expected = ("large", "wide") if block == "calendar" else ("large", "wide", "small")
        assert tuple(boardspec.BLOCK_FITS[block]) == expected


def test_golden_table_fixture_matches():
    text = boardspec.canonical_table_json()
    if os.environ.get("SNAPHOUSE_REGEN_BOARDSPEC") == "1":
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(text, encoding="utf-8")
    assert FIXTURE.read_text(encoding="utf-8") == text
    data = json.loads(text)
    assert set(data) == {"layouts", "blocks", "limits"}
    assert data["limits"]["boards_max"] == 12


# -- validate_board -------------------------------------------------------- #


def test_valid_empty_board_round_trips():
    assert validate_board(_board()) == _board()


def test_name_is_trimmed_and_bounded():
    assert validate_board(_board(name="  Desk  "))["name"] == "Desk"
    for bad in ("", "   ", "x" * 41, 5, None):
        with pytest.raises(BoardSpecError):
            validate_board(_board(name=bad))
    assert validate_board(_board(name="x" * 40))["name"] == "x" * 40


@pytest.mark.parametrize("bad", ["", "Desk", "1desk", "a" * 33, "a_b", "a b", 4, None])
def test_bad_ids_refused(bad):
    with pytest.raises(BoardSpecError):
        validate_board(_board(id=bad))


def test_unknown_layout_refused():
    with pytest.raises(BoardSpecError):
        validate_board(_board(layout="focus", ) | {"layout": "grid"})


def test_slot_count_must_match_layout():
    with pytest.raises(BoardSpecError):
        validate_board(_board("six", slots=[None] * 5))
    with pytest.raises(BoardSpecError):
        validate_board(_board("six", slots=[None] * 7))
    with pytest.raises(BoardSpecError):
        validate_board(_board("six", slots="nope"))


def test_unknown_keys_refused_on_board_slot():
    with pytest.raises(BoardSpecError):
        validate_board(_board(extra=1))
    slots = [{"block": "time", "options": {}, "x": 1}] + [None] * 4
    with pytest.raises(BoardSpecError):
        validate_board(_board(slots=slots))


def test_block_must_exist_and_fit_the_slot():
    with pytest.raises(BoardSpecError):
        validate_board(_board(slots=[{"block": "clock", "options": {}}] + [None] * 4))
    # calendar in a small slot is refused, in a large slot accepted
    small = [None, {"block": "calendar", "options": {}}] + [None] * 3
    with pytest.raises(BoardSpecError):
        validate_board(_board(slots=small))
    large = [{"block": "calendar", "options": {}}] + [None] * 4
    out = validate_board(_board(slots=large))
    assert out["slots"][0] == {"block": "calendar", "options": {"calendars": None}}
    wide = [{"block": "calendar", "options": {}}] + [None] * 5
    validate_board(_board("two-wide-four", slots=wide))


def test_every_non_calendar_block_fits_every_size():
    for block in boardspec.BLOCKS:
        if block == "calendar":
            continue
        slots = [{"block": block, "options": {}}] * 5
        out = validate_board(_board(slots=slots))
        assert all(s["block"] == block for s in out["slots"])


def test_default_options_are_filled():
    slots = [
        {"block": "printer"},
        {"block": "time", "options": {}},
        None, None, None,
    ]
    out = validate_board(_board(slots=slots))
    assert out["slots"][0] == {"block": "printer", "options": {"printer": None}}
    assert out["slots"][1] == {"block": "time", "options": {}}


def test_slot_must_be_null_or_object():
    for bad in ("time", 3, [], True):
        with pytest.raises(BoardSpecError):
            validate_board(_board(slots=[bad] + [None] * 4))


def test_blocks_without_options_refuse_any():
    slots = [{"block": "garage", "options": {"x": 1}}] + [None] * 4
    with pytest.raises(BoardSpecError):
        validate_board(_board(slots=slots))


def test_calendar_options():
    def cal(options):
        return validate_board(
            _board(slots=[{"block": "calendar", "options": options}] + [None] * 4)
        )["slots"][0]["options"]

    assert cal({"calendars": None}) == {"calendars": None}
    assert cal({"calendars": ["work", "home-2"]}) == {"calendars": ["work", "home-2"]}
    assert cal({"calendars": [f"c{i}" for i in range(6)]})["calendars"]
    for bad in (
        {"calendars": []},
        {"calendars": [f"c{i}" for i in range(7)]},
        {"calendars": [f"c{i}" for i in range(9)]},
        {"calendars": ["Work"]},
        {"calendars": ["a" * 33]},
        {"calendars": ["a", "a"]},
        {"calendars": [3]},
        {"calendars": "work"},
        {"calendars": None, "extra": 1},
    ):
        with pytest.raises(BoardSpecError):
            cal(bad)


def test_printer_options():
    def printer(options):
        return validate_board(
            _board(slots=[{"block": "printer", "options": options}] + [None] * 4)
        )["slots"][0]["options"]

    assert printer({"printer": None}) == {"printer": None}
    assert printer({"printer": "bench-1"}) == {"printer": "bench-1"}
    for bad in ({"printer": "Bench"}, {"printer": 3}, {"printer": ""}, {"calendars": None}):
        with pytest.raises(BoardSpecError):
            printer(bad)


def test_bool_is_not_a_string_or_list_anywhere():
    with pytest.raises(BoardSpecError):
        validate_board(_board(slots=[True] + [None] * 4))
    with pytest.raises(BoardSpecError):
        validate_board(_board(name=True))
    with pytest.raises(BoardSpecError):
        validate_board("not a dict")


def test_null_options_mean_the_default_for_every_block():
    for block in boardspec.BLOCKS:
        slots = [{"block": block, "options": None}] + [None] * 4
        out = validate_board(_board(slots=slots))["slots"][0]
        assert out == {"block": block, "options": boardspec.default_options(block)}


def test_names_with_control_characters_are_refused():
    for bad in ("Desk\nTwo", "Desk\x00", "A\tB", "Desk\x7f", "Desk Two"):
        with pytest.raises(BoardSpecError):
            validate_board(_board(name=bad))
    assert validate_board(_board(name="Desk é 2"))["name"] == "Desk é 2"


def test_calendar_cap_matches_the_service():
    # A board option that lists more calendars than can exist could never be satisfied.
    from snaphouse import boards, boardspec

    assert boardspec.CALENDARS_MAX == boards.MAX_CALENDARS == 6


# ---- validate_draft: the editor's unsaved board (layout and slots only) ----


def test_validate_draft_accepts_layout_and_slots():
    slots = [{"block": "time", "options": {}}, None, None, None, None]
    assert boardspec.validate_draft({"layout": "focus", "slots": slots}) == {
        "layout": "focus",
        "slots": slots,
    }


def test_validate_draft_fills_default_options():
    out = boardspec.validate_draft({"layout": "two-wide-four", "slots": [{"block": "calendar"}] + [None] * 5})
    assert out["slots"][0] == {"block": "calendar", "options": {"calendars": None}}


@pytest.mark.parametrize(
    "draft",
    [
        "x",
        {"layout": "focus"},
        {"layout": "nope", "slots": [None] * 5},
        {"layout": "focus", "slots": [None] * 4},
        {"layout": "focus", "slots": [None] * 9},
        {"layout": "focus", "slots": [None] * 5, "name": "Desk"},
        {"layout": "focus", "slots": [None] * 5, "id": "desk"},
        {"layout": "six", "slots": [{"block": "calendar", "options": {}}] + [None] * 5},
        {"layout": "six", "slots": [{"block": "time", "options": {"x": 1}}] + [None] * 5},
    ],
)
def test_validate_draft_refuses_bad_drafts(draft):
    with pytest.raises(BoardSpecError):
        boardspec.validate_draft(draft)
