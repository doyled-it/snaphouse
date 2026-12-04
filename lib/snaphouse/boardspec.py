"""The pure spec for frame boards: layouts, blocks, and board validation.

A board fills a frame and is made of blocks placed in a fixed layout. This module
holds the tables (which layouts exist, what size each slot is, which blocks fit
which slot sizes) and the strict validators for a board and a block's options.
It has no state and no HTTP. ``snaphouse.framecontrol`` stores boards and
schedules; the nightstand repo copies the tables from
``tests/python/fixtures/boardspec-table.json`` (see ``canonical_table_json``).

Slot order is the order the owner sees in the editor, top to bottom, left to
right, and the order of ``board["slots"]``.
"""

from __future__ import annotations

import json
import re

#: Slot sizes. ``large`` is the big tile, ``wide`` a full-width row, ``small`` a tile.
SIZES = ("large", "wide", "small")

#: The five layouts, each an ordered list of slot sizes.
LAYOUTS = {
    "focus": ("large", "small", "small", "small", "small"),
    "one-big-four": ("large", "small", "small", "small", "small"),
    "six": ("small",) * 6,
    "two-wide-four": ("wide", "wide", "small", "small", "small", "small"),
    "dense": ("large",) + ("small",) * 6,
}

#: The blocks a slot can hold.
BLOCKS = ("time", "weather", "temp", "calendar", "garage", "litter", "printer", "claude")

#: The slot sizes each block fits. A calendar needs room for a list of events.
BLOCK_FITS = {
    block: (("large", "wide") if block == "calendar" else ("large", "wide", "small"))
    for block in BLOCKS
}

#: Limits shared by the editor, the hub and the frames.
BOARDS_MAX = 12
BOARD_NAME_MAX = 40
CALENDARS_MAX = 6
SCHEDULE_MAX = 14
GAP_MIN, GAP_MAX, GAP_STEP, GAP_DEFAULT = 5, 60, 5, 5
ALTERNATE_MIN, ALTERNATE_MAX, ALTERNATE_STEP = 5, 240, 5
#: How long Show now holds a board before the schedule resumes.
SHOW_NOW_HOLD_MINUTES = 10

#: A board id (and a schedule entry id): a lowercase letter then up to 31 more.
BOARD_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
#: A calendar or printer id the hub assigns later.
SOURCE_ID_RE = re.compile(r"^[a-z0-9-]{1,32}$")

_BOARD_KEYS = {"id", "name", "layout", "slots"}
_SLOT_KEYS = {"block", "options"}


class BoardSpecError(ValueError):
    """A board or option failed validation. ``str(error)`` is a sentence safe to show."""


def default_options(block: str) -> dict:
    """The options a block starts with."""
    if block == "calendar":
        return {"calendars": None}
    if block == "printer":
        return {"printer": None}
    return {}


def _source_id(value) -> bool:
    return isinstance(value, str) and bool(SOURCE_ID_RE.match(value))


def validate_options(block: str, options) -> dict:
    """Return the cleaned options for ``block``; raise ``BoardSpecError`` if bad."""
    if options is None:
        return default_options(block)
    if not isinstance(options, dict):
        raise BoardSpecError("That block has options that are not valid.")
    if block == "calendar":
        if set(options) - {"calendars"}:
            raise BoardSpecError("The calendar block has options that are not valid.")
        calendars = options.get("calendars")
        if calendars is None:
            return {"calendars": None}
        if not isinstance(calendars, list) or not calendars:
            raise BoardSpecError("Pick at least one calendar, or show them all.")
        if len(calendars) > CALENDARS_MAX:
            raise BoardSpecError(f"A calendar block can show at most {CALENDARS_MAX} calendars.")
        if not all(_source_id(c) for c in calendars) or len(set(calendars)) != len(calendars):
            raise BoardSpecError("That is not a valid list of calendars.")
        return {"calendars": list(calendars)}
    if block == "printer":
        if set(options) - {"printer"}:
            raise BoardSpecError("The printer block has options that are not valid.")
        printer = options.get("printer")
        if printer is None:
            return {"printer": None}
        if not _source_id(printer):
            raise BoardSpecError("That is not a valid printer.")
        return {"printer": printer}
    if options:
        raise BoardSpecError("That block takes no options.")
    return {}


def _validate_slot(slot, size: str):
    if slot is None:
        return None
    if not isinstance(slot, dict):
        raise BoardSpecError("A slot is empty or holds one block.")
    if set(slot) - _SLOT_KEYS:
        raise BoardSpecError("A slot can only name a block and its options.")
    block = slot.get("block")
    if not isinstance(block, str) or block not in BLOCKS:
        raise BoardSpecError("That is not a block a board can show.")
    if size not in BLOCK_FITS[block]:
        raise BoardSpecError(f"The {block} block does not fit a {size} slot.")
    options = slot["options"] if "options" in slot else default_options(block)
    return {"block": block, "options": validate_options(block, options)}


def validate_name(name) -> str:
    if not isinstance(name, str):
        raise BoardSpecError("A board needs a name.")
    trimmed = name.strip()
    if not trimmed or len(trimmed) > BOARD_NAME_MAX:
        raise BoardSpecError(f"A board name is 1 to {BOARD_NAME_MAX} characters.")
    if not trimmed.isprintable():
        raise BoardSpecError("A board name can only use printable characters.")
    return trimmed


def validate_board(board) -> dict:
    """Return the cleaned board; raise ``BoardSpecError`` with a short sentence."""
    if not isinstance(board, dict):
        raise BoardSpecError("That is not a valid board.")
    if set(board) - _BOARD_KEYS:
        raise BoardSpecError("That board has fields that are not allowed.")
    board_id = board.get("id")
    if not isinstance(board_id, str) or not BOARD_ID_RE.match(board_id):
        raise BoardSpecError("That is not a valid board id.")
    name = validate_name(board.get("name"))
    layout = board.get("layout")
    if not isinstance(layout, str) or layout not in LAYOUTS:
        raise BoardSpecError("That is not one of the board layouts.")
    sizes = LAYOUTS[layout]
    slots = board.get("slots")
    if not isinstance(slots, list) or len(slots) != len(sizes):
        raise BoardSpecError(f"That layout has {len(sizes)} slots.")
    return {
        "id": board_id,
        "name": name,
        "layout": layout,
        "slots": [_validate_slot(slot, size) for slot, size in zip(slots, sizes)],
    }


_DRAFT_KEYS = {"layout", "slots"}


def validate_draft(draft) -> dict:
    """Return the cleaned ``{"layout", "slots"}`` of an unsaved board.

    The same layout, fit and option rules as ``validate_board``, with no id and no name.
    Raises ``BoardSpecError`` with a short sentence.
    """
    if not isinstance(draft, dict):
        raise BoardSpecError("That is not a valid board.")
    if set(draft) - _DRAFT_KEYS:
        raise BoardSpecError("That board has fields that are not allowed.")
    layout = draft.get("layout")
    if not isinstance(layout, str) or layout not in LAYOUTS:
        raise BoardSpecError("That is not one of the board layouts.")
    sizes = LAYOUTS[layout]
    slots = draft.get("slots")
    if not isinstance(slots, list) or len(slots) != len(sizes):
        raise BoardSpecError(f"That layout has {len(sizes)} slots.")
    return {
        "layout": layout,
        "slots": [_validate_slot(slot, size) for slot, size in zip(slots, sizes)],
    }


def canonical_table() -> dict:
    """The layout and fit tables other repos copy."""
    return {
        "layouts": {name: list(sizes) for name, sizes in LAYOUTS.items()},
        "blocks": {block: list(BLOCK_FITS[block]) for block in BLOCKS},
        "limits": {
            "boards_max": BOARDS_MAX,
            "board_name_max": BOARD_NAME_MAX,
            "calendars_max": CALENDARS_MAX,
            "schedule_max": SCHEDULE_MAX,
            "gap_default": GAP_DEFAULT,
            "gap_min": GAP_MIN,
            "gap_max": GAP_MAX,
            "gap_step": GAP_STEP,
            "alternate_min": ALTERNATE_MIN,
            "alternate_max": ALTERNATE_MAX,
            "alternate_step": ALTERNATE_STEP,
            "show_now_hold_minutes": SHOW_NOW_HOLD_MINUTES,
        },
    }


def canonical_table_json() -> str:
    """The table as JSON text, byte-stable (insertion order, 2 space indent, newline)."""
    return json.dumps(canonical_table(), indent=2) + "\n"
