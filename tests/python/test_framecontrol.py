"""Tests for the hub's frame control core (lib/snaphouse/framecontrol.py).

Frame control is the settings and pin the art admin service owns alongside the
art library and publishes as /frame-control.json: which kinds of audio take the
now-playing screen, the quiet hours and morning-weather windows, and a pin that
holds the frame on the current art piece, the weather, or now playing for a
while. This module is HTTP-free (like artlib): every method takes plain values,
raises ArtError(status, message) on bad input, and persists its state to a JSON
file so a service restart reloads it. The clock is injected so the "until"
computations (and the morning-window resolution) are deterministic under test.
"""

from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, time, timedelta
from pathlib import Path

import pytest

from snaphouse.artlib import ArtError
from snaphouse.framecontrol import FrameControl


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _clock_at(year, month, day, hour, minute):
    """A clock callable fixed at a local-tz wall-clock time.

    The datetime is built in the system's local zone (the same zone the module
    uses), so the expected "until" values the tests compute with the same helper
    match the module's output whatever time zone CI runs in.
    """
    moment = datetime(year, month, day, hour, minute).astimezone()
    return lambda: moment.timestamp(), moment


# The frame most single-frame tests act on: the original frame, the default when
# no frame list is given. Multi-frame tests name both.
FRAME = "nightstand"
OTHER = "office"


def _make(
    tmp_path: Path,
    *,
    clock=None,
    frames=None,
    legacy_frame=None,
    art_history=None,
    geocode=None,
) -> FrameControl:
    state = tmp_path / "state" / "frame-control.json"
    kwargs = {
        "frames": frames,
        "legacy_frame": legacy_frame,
        "art_history": art_history,
        "geocode": geocode,
    }
    if clock is not None:
        kwargs["clock"] = clock
    return FrameControl(state, **kwargs)


# A sentinel a fake geocoder returns to stand for a fetch that failed outright
# (timeout, transport error): the real fetch returns None in that case.
_UNREACHABLE = object()


class FakeGeocoder:
    """A stand-in for the injected geocoder fetch (url -> body bytes or None).

    Built with a map from the searched city name (case-folded) to the body to
    serve: a dict is encoded as JSON, raw ``bytes`` are served verbatim (a
    malformed body), and ``_UNREACHABLE`` serves ``None`` (a failed fetch). A
    city not in the map serves an empty-results document (a clean no-match). Every
    URL it is called with is recorded, so a test can assert only the typed city
    name left the LAN.
    """

    def __init__(self, bodies: dict) -> None:
        self._bodies = bodies
        self.calls: list[str] = []

    def __call__(self, url: str):
        self.calls.append(url)
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        name = (params.get("name", [""])[0]).casefold()
        body = self._bodies.get(name, {"generationtime_ms": 0.1})
        if body is _UNREACHABLE:
            return None
        if isinstance(body, bytes):
            return body
        return json.dumps(body).encode("utf-8")


def _place(name, lat, lon, tz, population, admin1, country, country_code):
    return {
        "name": name,
        "latitude": lat,
        "longitude": lon,
        "timezone": tz,
        "population": population,
        "admin1": admin1,
        "country": country,
        "country_code": country_code,
    }


_SAN_DIEGO = {
    "san diego": {
        "results": [
            _place("San Diego", 32.71533, -117.15726, "America/Los_Angeles",
                   1394928, "California", "United States", "US"),
        ]
    }
}

_PORTLAND = {
    "portland": {
        "results": [
            _place("Portland", 45.52345, -122.67621, "America/Los_Angeles",
                   652503, "Oregon", "United States", "US"),
            _place("Portland", 43.65737, -70.25893, "America/New_York",
                   66215, "Maine", "United States", "US"),
        ]
    }
}

_PARIS = {
    "paris": {
        "results": [
            _place("Paris", 48.85341, 2.3488, "Europe/Paris",
                   2138551, "Île-de-France", "France", "FR"),
            _place("Paris", 33.66094, -95.55551, "America/Chicago",
                   25171, "Texas", "United States", "US"),
        ]
    }
}


def _local_iso(moment: datetime) -> str:
    return moment.astimezone().isoformat()


# --------------------------------------------------------------------------- #
# Defaults
# --------------------------------------------------------------------------- #


def test_defaults_when_no_state_exists(tmp_path):
    frame = _make(tmp_path)
    doc = frame.document()
    assert doc["frames"][FRAME]["pin"] is None
    settings = doc["settings"]
    assert settings["now_playing_kinds"] == ["music"]
    assert settings["quiet_hours"] == {"start": "22:00", "end": "06:00"}
    assert settings["morning_weather"] == {
        "enabled": True,
        "weekday": ["06:00", "08:30"],
        "weekend": ["07:00", "09:00"],
    }


def test_document_is_only_settings_and_pin(tmp_path):
    # The published shape is exactly {settings, pin}; the private seq counter must
    # not leak into the document a frame reads.
    frame = _make(tmp_path)
    assert set(frame.document().keys()) == {"settings", "boards", "frames"}


# --------------------------------------------------------------------------- #
# Settings: subset updates
# --------------------------------------------------------------------------- #


def test_update_kinds_only_leaves_the_rest_at_default(tmp_path):
    frame = _make(tmp_path)
    settings = frame.update_settings({"now_playing_kinds": ["music", "podcast"]})
    assert settings["now_playing_kinds"] == ["music", "podcast"]
    # Untouched keys keep their defaults.
    assert settings["quiet_hours"] == {"start": "22:00", "end": "06:00"}


def test_update_quiet_hours_subset_merges_one_side(tmp_path):
    frame = _make(tmp_path)
    settings = frame.update_settings({"quiet_hours": {"start": "23:00"}})
    assert settings["quiet_hours"] == {"start": "23:00", "end": "06:00"}


def test_update_morning_weather_enabled_only(tmp_path):
    frame = _make(tmp_path)
    settings = frame.update_settings({"morning_weather": {"enabled": False}})
    assert settings["morning_weather"]["enabled"] is False
    # The windows are untouched.
    assert settings["morning_weather"]["weekday"] == ["06:00", "08:30"]


def test_update_morning_weather_window(tmp_path):
    frame = _make(tmp_path)
    settings = frame.update_settings(
        {"morning_weather": {"weekday": ["05:30", "07:30"]}}
    )
    assert settings["morning_weather"]["weekday"] == ["05:30", "07:30"]


def test_empty_subset_is_a_no_op(tmp_path):
    frame = _make(tmp_path)
    settings = frame.update_settings({})
    assert settings["now_playing_kinds"] == ["music"]


def test_kinds_are_deduplicated_in_order(tmp_path):
    frame = _make(tmp_path)
    settings = frame.update_settings(
        {"now_playing_kinds": ["podcast", "music", "podcast"]}
    )
    assert settings["now_playing_kinds"] == ["podcast", "music"]


# --------------------------------------------------------------------------- #
# Settings: validation errors
# --------------------------------------------------------------------------- #


def test_unknown_kind_is_rejected(tmp_path):
    frame = _make(tmp_path)
    with pytest.raises(ArtError) as info:
        frame.update_settings({"now_playing_kinds": ["music", "radio"]})
    assert info.value.status == 400


def test_kinds_must_be_a_list(tmp_path):
    frame = _make(tmp_path)
    with pytest.raises(ArtError) as info:
        frame.update_settings({"now_playing_kinds": "music"})
    assert info.value.status == 400


def test_bad_time_is_rejected(tmp_path):
    frame = _make(tmp_path)
    with pytest.raises(ArtError) as info:
        frame.update_settings({"quiet_hours": {"start": "24:00"}})
    assert info.value.status == 400


def test_non_hhmm_time_is_rejected(tmp_path):
    frame = _make(tmp_path)
    with pytest.raises(ArtError):
        frame.update_settings({"quiet_hours": {"end": "6am"}})


def test_morning_start_not_before_end_is_rejected(tmp_path):
    frame = _make(tmp_path)
    with pytest.raises(ArtError) as info:
        frame.update_settings({"morning_weather": {"weekday": ["08:30", "06:00"]}})
    assert info.value.status == 400


def test_morning_window_equal_start_and_end_is_rejected(tmp_path):
    frame = _make(tmp_path)
    with pytest.raises(ArtError):
        frame.update_settings({"morning_weather": {"weekend": ["07:00", "07:00"]}})


def test_morning_window_must_have_two_times(tmp_path):
    frame = _make(tmp_path)
    with pytest.raises(ArtError):
        frame.update_settings({"morning_weather": {"weekday": ["06:00"]}})


def test_enabled_must_be_a_bool(tmp_path):
    frame = _make(tmp_path)
    with pytest.raises(ArtError):
        frame.update_settings({"morning_weather": {"enabled": "yes"}})


def test_a_bad_value_does_not_persist(tmp_path):
    # A rejected update leaves the stored settings untouched.
    frame = _make(tmp_path)
    frame.update_settings({"now_playing_kinds": ["podcast"]})
    with pytest.raises(ArtError):
        frame.update_settings({"now_playing_kinds": ["radio"]})
    assert frame.document()["settings"]["now_playing_kinds"] == ["podcast"]


# --------------------------------------------------------------------------- #
# Pin: each what and each duration
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("what", ["art", "weather", "now_playing"])
def test_pin_each_what(tmp_path, what):
    clock, _ = _clock_at(2026, 11, 9, 14, 0)
    frame = _make(tmp_path, clock=clock)
    pin = frame.pin(FRAME, what, "forever")
    assert pin["what"] == what
    assert pin["until"] is None
    assert pin["seq"] == 1
    assert isinstance(pin["set_at"], str) and pin["set_at"]


def test_pin_one_hour(tmp_path):
    clock, moment = _clock_at(2026, 11, 9, 14, 0)
    frame = _make(tmp_path, clock=clock)
    pin = frame.pin(FRAME, "weather", "1h")
    assert pin["until"] == _local_iso(moment + timedelta(hours=1))


def test_pin_four_hours(tmp_path):
    clock, moment = _clock_at(2026, 11, 9, 14, 0)
    frame = _make(tmp_path, clock=clock)
    pin = frame.pin(FRAME, "weather", "4h")
    assert pin["until"] == _local_iso(moment + timedelta(hours=4))


def test_pin_forever_has_no_expiry(tmp_path):
    clock, _ = _clock_at(2026, 11, 9, 14, 0)
    frame = _make(tmp_path, clock=clock)
    assert frame.pin(FRAME, "weather", "forever")["until"] is None


def test_unknown_what_is_rejected(tmp_path):
    frame = _make(tmp_path)
    with pytest.raises(ArtError) as info:
        frame.pin(FRAME, "clock", "1h")
    assert info.value.status == 400


def test_unknown_duration_is_rejected(tmp_path):
    frame = _make(tmp_path)
    with pytest.raises(ArtError) as info:
        frame.pin(FRAME, "weather", "2h")
    assert info.value.status == 400


# --------------------------------------------------------------------------- #
# Pin: morning resolution
# --------------------------------------------------------------------------- #


def _expected_morning(moment: datetime, hour: int, minute: int, day_offset: int) -> str:
    day = (moment + timedelta(days=day_offset)).date()
    return datetime.combine(day, time(hour, minute)).astimezone().isoformat()


def test_morning_resolves_to_next_weekday_start(tmp_path):
    # Monday 14:00: the next morning-window start is Tuesday (a weekday) 06:00.
    clock, moment = _clock_at(2026, 11, 9, 14, 0)  # 2026-11-09 is a Monday
    frame = _make(tmp_path, clock=clock)
    pin = frame.pin(FRAME, "weather", "morning")
    assert pin["until"] == _expected_morning(moment, 6, 0, 1)


def test_morning_picks_today_when_before_the_start(tmp_path):
    # Monday 05:00, before the 06:00 weekday start: the next start is today 06:00.
    clock, moment = _clock_at(2026, 11, 9, 5, 0)
    frame = _make(tmp_path, clock=clock)
    pin = frame.pin(FRAME, "weather", "morning")
    assert pin["until"] == _expected_morning(moment, 6, 0, 0)


def test_morning_uses_the_weekend_window(tmp_path):
    # Saturday 10:00, past the 07:00 weekend start: the next start is Sunday 07:00.
    clock, moment = _clock_at(2026, 11, 14, 10, 0)  # 2026-11-14 is a Saturday
    frame = _make(tmp_path, clock=clock)
    pin = frame.pin(FRAME, "weather", "morning")
    assert pin["until"] == _expected_morning(moment, 7, 0, 1)


def test_morning_follows_a_changed_window(tmp_path):
    # A changed weekday start moves the resolution with it.
    clock, moment = _clock_at(2026, 11, 9, 14, 0)
    frame = _make(tmp_path, clock=clock)
    frame.update_settings({"morning_weather": {"weekday": ["05:15", "07:00"]}})
    pin = frame.pin(FRAME, "weather", "morning")
    assert pin["until"] == _expected_morning(moment, 5, 15, 1)


# --------------------------------------------------------------------------- #
# Pin: art captures the current piece from the art history
# --------------------------------------------------------------------------- #


def _write_history(path: Path, current) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"current": current, "history": []}), encoding="utf-8")


def test_pin_art_captures_the_current_piece_id(tmp_path):
    history = tmp_path / "public" / "art-history.json"
    _write_history(history, {"file": "aic-1.jpg", "id": "Photos/aic-1.jpg", "title": "X"})
    frame = _make(tmp_path, art_history={FRAME: history})
    pin = frame.pin(FRAME, "art", "forever")
    assert pin["what"] == "art"
    assert pin["piece"] == "Photos/aic-1.jpg"


def test_pin_art_falls_back_to_file_when_no_id(tmp_path):
    history = tmp_path / "public" / "art-history.json"
    _write_history(history, {"file": "aic-2.jpg", "id": None, "title": "X"})
    frame = _make(tmp_path, art_history={FRAME: history})
    assert frame.pin(FRAME, "art", "forever")["piece"] == "aic-2.jpg"


def test_pin_art_piece_is_null_when_history_missing(tmp_path):
    history = tmp_path / "public" / "art-history.json"
    frame = _make(tmp_path, art_history={FRAME: history})
    assert frame.pin(FRAME, "art", "forever")["piece"] is None


def test_pin_art_piece_is_null_when_history_is_malformed(tmp_path):
    history = tmp_path / "public" / "art-history.json"
    history.parent.mkdir(parents=True, exist_ok=True)
    history.write_text("not json", encoding="utf-8")
    frame = _make(tmp_path, art_history={FRAME: history})
    assert frame.pin(FRAME, "art", "forever")["piece"] is None


def test_pin_art_piece_is_null_when_nothing_is_current(tmp_path):
    history = tmp_path / "public" / "art-history.json"
    _write_history(history, None)
    frame = _make(tmp_path, art_history={FRAME: history})
    assert frame.pin(FRAME, "art", "forever")["piece"] is None


def test_non_art_pin_never_captures_a_piece(tmp_path):
    history = tmp_path / "public" / "art-history.json"
    _write_history(history, {"file": "aic-1.jpg", "id": "aic-1.jpg", "title": "X"})
    frame = _make(tmp_path, art_history={FRAME: history})
    assert frame.pin(FRAME, "weather", "forever")["piece"] is None


# --------------------------------------------------------------------------- #
# Unpin and the sequence number
# --------------------------------------------------------------------------- #


def test_unpin_clears_the_pin(tmp_path):
    frame = _make(tmp_path)
    frame.pin(FRAME, "weather", "forever")
    assert frame.unpin(FRAME) is None
    assert frame.document()["frames"][FRAME]["pin"] is None


def test_unpin_with_no_pin_is_a_no_op(tmp_path):
    frame = _make(tmp_path)
    assert frame.unpin(FRAME) is None
    assert frame.document()["frames"][FRAME]["pin"] is None


def test_seq_increases_on_every_pin(tmp_path):
    frame = _make(tmp_path)
    first = frame.pin(FRAME, "weather", "forever")
    second = frame.pin(FRAME, "art", "forever")
    assert second["seq"] > first["seq"]


def test_seq_keeps_climbing_across_an_unpin(tmp_path):
    # A pin, an unpin, then another pin: the last seq is strictly greater than the
    # first, so a frame always sees a change it has not applied.
    frame = _make(tmp_path)
    first = frame.pin(FRAME, "weather", "forever")
    frame.unpin(FRAME)
    third = frame.pin(FRAME, "art", "forever")
    assert third["seq"] > first["seq"]


# --------------------------------------------------------------------------- #
# Persistence across a restart
# --------------------------------------------------------------------------- #


def test_restart_reloads_settings_and_pin(tmp_path):
    state = tmp_path / "state" / "frame-control.json"
    first = FrameControl(state)
    first.update_settings({"now_playing_kinds": ["music", "audiobook"]})
    first.pin(FRAME, "weather", "forever")

    # A fresh instance on the same file is what a service restart gives.
    second = FrameControl(state)
    doc = second.document()
    assert doc["settings"]["now_playing_kinds"] == ["music", "audiobook"]
    assert doc["frames"][FRAME]["pin"]["what"] == "weather"


def test_restart_keeps_the_seq_climbing(tmp_path):
    state = tmp_path / "state" / "frame-control.json"
    first = FrameControl(state)
    pinned = first.pin(FRAME, "weather", "forever")

    second = FrameControl(state)
    after = second.pin(FRAME, "art", "forever")
    assert after["seq"] > pinned["seq"]


# --------------------------------------------------------------------------- #
# Weather location: geocoding a typed city
# --------------------------------------------------------------------------- #


def test_weather_location_defaults_to_null(tmp_path):
    frame = _make(tmp_path)
    assert frame.document()["settings"]["weather_location"] is None


def test_weather_location_geocodes_a_city_and_stores_it(tmp_path):
    geo = FakeGeocoder(_SAN_DIEGO)
    frame = _make(tmp_path, geocode=geo)
    settings = frame.update_settings({"weather_location": {"query": "San Diego, CA"}})
    assert settings["weather_location"] == {
        "name": "San Diego, California, United States",
        "latitude": 32.72,
        "longitude": -117.16,
        "timezone": "America/Los_Angeles",
    }
    # It is published in the document a frame reads.
    assert frame.document()["settings"]["weather_location"]["name"] == (
        "San Diego, California, United States"
    )


def test_weather_location_rounds_coordinates_to_two_decimals(tmp_path):
    geo = FakeGeocoder(_SAN_DIEGO)
    frame = _make(tmp_path, geocode=geo)
    location = frame.update_settings({"weather_location": {"query": "San Diego, CA"}})[
        "weather_location"
    ]
    assert location["latitude"] == 32.72
    assert location["longitude"] == -117.16


def test_only_the_typed_city_leaves_the_lan(tmp_path):
    # The qualifier stays on the hub; only the city part is sent to the geocoder,
    # and only to the Open-Meteo geocoding host.
    geo = FakeGeocoder(_SAN_DIEGO)
    frame = _make(tmp_path, geocode=geo)
    frame.update_settings({"weather_location": {"query": "San Diego, CA"}})
    assert len(geo.calls) == 1
    url = geo.calls[0]
    assert url.startswith("https://geocoding-api.open-meteo.com/v1/search?")
    params = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert params["name"] == ["San Diego"]
    assert "CA" not in url


def test_state_code_qualifier_picks_the_right_portland(tmp_path):
    geo = FakeGeocoder(_PORTLAND)
    frame = _make(tmp_path, geocode=geo)
    oregon = frame.update_settings({"weather_location": {"query": "Portland, OR"}})[
        "weather_location"
    ]
    assert oregon["name"] == "Portland, Oregon, United States"
    assert oregon["timezone"] == "America/Los_Angeles"

    maine = frame.update_settings({"weather_location": {"query": "Portland, ME"}})[
        "weather_location"
    ]
    assert maine["name"] == "Portland, Maine, United States"
    assert maine["timezone"] == "America/New_York"


def test_country_name_qualifier_picks_the_right_paris(tmp_path):
    geo = FakeGeocoder(_PARIS)
    frame = _make(tmp_path, geocode=geo)
    location = frame.update_settings({"weather_location": {"query": "Paris, France"}})[
        "weather_location"
    ]
    assert location["name"] == "Paris, Île-de-France, France"
    assert location["timezone"] == "Europe/Paris"


def test_no_qualifier_takes_the_most_populous_result(tmp_path):
    geo = FakeGeocoder(_PORTLAND)
    frame = _make(tmp_path, geocode=geo)
    location = frame.update_settings({"weather_location": {"query": "Portland"}})[
        "weather_location"
    ]
    assert location["name"] == "Portland, Oregon, United States"


def test_no_place_found_is_a_400_naming_the_query(tmp_path):
    geo = FakeGeocoder({})  # every city serves empty results
    frame = _make(tmp_path, geocode=geo)
    with pytest.raises(ArtError) as info:
        frame.update_settings({"weather_location": {"query": "Nowhereville, ZZ"}})
    assert info.value.status == 400
    assert "Nowhereville, ZZ" in info.value.message
    assert 'City, State' in info.value.message


def test_unreachable_geocoder_is_a_502(tmp_path):
    geo = FakeGeocoder({"san diego": _UNREACHABLE})
    frame = _make(tmp_path, geocode=geo)
    with pytest.raises(ArtError) as info:
        frame.update_settings({"weather_location": {"query": "San Diego, CA"}})
    assert info.value.status == 502
    assert "Try again" in info.value.message


def test_malformed_geocoder_body_is_a_502(tmp_path):
    geo = FakeGeocoder({"san diego": b"not json at all"})
    frame = _make(tmp_path, geocode=geo)
    with pytest.raises(ArtError) as info:
        frame.update_settings({"weather_location": {"query": "San Diego, CA"}})
    assert info.value.status == 502


def test_weather_location_null_clears_it(tmp_path):
    geo = FakeGeocoder(_SAN_DIEGO)
    frame = _make(tmp_path, geocode=geo)
    frame.update_settings({"weather_location": {"query": "San Diego, CA"}})
    settings = frame.update_settings({"weather_location": None})
    assert settings["weather_location"] is None
    assert frame.document()["settings"]["weather_location"] is None


def test_blank_query_is_rejected_without_a_fetch(tmp_path):
    geo = FakeGeocoder(_SAN_DIEGO)
    frame = _make(tmp_path, geocode=geo)
    with pytest.raises(ArtError) as info:
        frame.update_settings({"weather_location": {"query": "   "}})
    assert info.value.status == 400
    assert geo.calls == []


def test_overlong_query_is_rejected_without_a_fetch(tmp_path):
    geo = FakeGeocoder(_SAN_DIEGO)
    frame = _make(tmp_path, geocode=geo)
    with pytest.raises(ArtError) as info:
        frame.update_settings({"weather_location": {"query": "x" * 101}})
    assert info.value.status == 400
    # The cap is enforced before any network call.
    assert geo.calls == []
    # A query right at the 100-char cap passes the cap and reaches the geocoder
    # (it then no-matches here, but the point is the length check let it through).
    with pytest.raises(ArtError):
        frame.update_settings({"weather_location": {"query": "x" * 100}})
    assert len(geo.calls) == 1


def test_prepare_settings_geocodes_a_query_and_update_does_not(tmp_path):
    # prepare_settings runs the network step (so the service can do it outside the
    # lock); feeding its result to update_settings stores it with no further call.
    geo = FakeGeocoder(_SAN_DIEGO)
    frame = _make(tmp_path, geocode=geo)
    prepared = frame.prepare_settings({"weather_location": {"query": "San Diego, CA"}})
    assert prepared["weather_location"]["name"] == "San Diego, California, United States"
    assert len(geo.calls) == 1
    settings = frame.update_settings(prepared)
    assert settings["weather_location"]["name"] == "San Diego, California, United States"
    # No second geocode: update_settings only validated the resolved location.
    assert len(geo.calls) == 1


def test_prepare_settings_passes_other_keys_through_untouched(tmp_path):
    frame = _make(tmp_path, geocode=FakeGeocoder(_SAN_DIEGO))
    prepared = frame.prepare_settings({"now_playing_kinds": ["music", "podcast"]})
    assert prepared == {"now_playing_kinds": ["music", "podcast"]}


def test_prepare_settings_rejects_a_pre_resolved_location(tmp_path):
    # The write API accepts only a query or null, never a pre-built location.
    frame = _make(tmp_path, geocode=FakeGeocoder(_SAN_DIEGO))
    with pytest.raises(ArtError) as info:
        frame.prepare_settings({"weather_location": {"name": "X", "latitude": 1}})
    assert info.value.status == 400


def test_prepare_settings_clears_with_null(tmp_path):
    frame = _make(tmp_path, geocode=FakeGeocoder(_SAN_DIEGO))
    prepared = frame.prepare_settings({"weather_location": None})
    assert prepared == {"weather_location": None}


def test_weather_location_bad_shape_is_rejected(tmp_path):
    frame = _make(tmp_path, geocode=FakeGeocoder(_SAN_DIEGO))
    for bad in [42, "San Diego", {"name": "San Diego"}, []]:
        with pytest.raises(ArtError) as info:
            frame.update_settings({"weather_location": bad})
        assert info.value.status == 400


def test_weather_location_leaves_other_settings_untouched(tmp_path):
    geo = FakeGeocoder(_SAN_DIEGO)
    frame = _make(tmp_path, geocode=geo)
    frame.update_settings({"now_playing_kinds": ["music", "podcast"]})
    settings = frame.update_settings({"weather_location": {"query": "San Diego, CA"}})
    assert settings["now_playing_kinds"] == ["music", "podcast"]
    # And a later unrelated update keeps the weather location.
    after = frame.update_settings({"quiet_hours": {"start": "23:00"}})
    assert after["weather_location"]["name"] == "San Diego, California, United States"


def test_a_failed_geocode_leaves_stored_settings_untouched(tmp_path):
    geo = FakeGeocoder({"san diego": _UNREACHABLE})
    frame = _make(tmp_path, geocode=geo)
    frame.update_settings({"now_playing_kinds": ["podcast"]})
    with pytest.raises(ArtError):
        frame.update_settings({"weather_location": {"query": "San Diego, CA"}})
    doc = frame.document()["settings"]
    assert doc["now_playing_kinds"] == ["podcast"]
    assert doc["weather_location"] is None


def test_stored_location_survives_a_restart(tmp_path):
    state = tmp_path / "state" / "frame-control.json"
    geo = FakeGeocoder(_SAN_DIEGO)
    first = FrameControl(state, geocode=geo)
    first.update_settings({"weather_location": {"query": "San Diego, CA"}})

    second = FrameControl(state)
    location = second.document()["settings"]["weather_location"]
    assert location == {
        "name": "San Diego, California, United States",
        "latitude": 32.72,
        "longitude": -117.16,
        "timezone": "America/Los_Angeles",
    }


def test_a_malformed_stored_location_reads_as_null(tmp_path):
    state = tmp_path / "state" / "frame-control.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(
        json.dumps(
            {
                "settings": {"weather_location": {"name": "X", "latitude": "nope"}},
                "pin": None,
                "seq": 0,
            }
        ),
        encoding="utf-8",
    )
    frame = FrameControl(state)
    assert frame.document()["settings"]["weather_location"] is None


# --------------------------------------------------------------------------- #
# Frames are named: the document lists the inventory frames
# --------------------------------------------------------------------------- #


def test_document_lists_every_inventory_frame(tmp_path):
    # The page's frame switcher reads the frame ids from the document, so every
    # known frame appears (with a null quiet-hours override and a null pin) even
    # before any per-frame write.
    frame = _make(tmp_path, frames=[FRAME, OTHER])
    frames = frame.document()["frames"]
    assert set(frames) == {FRAME, OTHER}
    for entry in frames.values():
        assert entry == {"quiet_hours": None, "pin": None, "schedule": [], "gap_minutes": 10}


def test_a_frame_entry_is_only_quiet_hours_and_pin(tmp_path):
    # The private per-frame seq counter must not leak into the document.
    frame = _make(tmp_path, frames=[FRAME, OTHER])
    frame.pin(FRAME, "weather", "forever")
    assert set(frame.document()["frames"][FRAME].keys()) == {
        "quiet_hours", "pin", "schedule", "gap_minutes",
    }


# --------------------------------------------------------------------------- #
# Unknown or malformed frame ids (Review Focus 5)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("call", ["pin", "unpin", "settings"])
def test_unknown_frame_is_a_404(tmp_path, call):
    frame = _make(tmp_path, frames=[FRAME])
    with pytest.raises(ArtError) as info:
        if call == "pin":
            frame.pin("living-room", "weather", "forever")
        elif call == "unpin":
            frame.unpin("living-room")
        else:
            frame.update_settings({"quiet_hours": None}, frame="living-room")
    assert info.value.status == 404


@pytest.mark.parametrize("bad", ["Office", "office/..", "", "a" * 33, "1frame", "no_under"])
def test_malformed_frame_id_is_a_400(tmp_path, bad):
    frame = _make(tmp_path, frames=[FRAME])
    with pytest.raises(ArtError) as info:
        frame.pin(bad, "weather", "forever")
    assert info.value.status == 400


# --------------------------------------------------------------------------- #
# Per-frame pins never move another frame (Review Focus 2)
# --------------------------------------------------------------------------- #


def test_pin_sets_only_the_named_frame(tmp_path):
    frame = _make(tmp_path, frames=[FRAME, OTHER])
    frame.pin(FRAME, "weather", "forever")
    frames = frame.document()["frames"]
    assert frames[FRAME]["pin"]["what"] == "weather"
    assert frames[OTHER]["pin"] is None


def test_unpin_clears_only_the_named_frame(tmp_path):
    frame = _make(tmp_path, frames=[FRAME, OTHER])
    frame.pin(FRAME, "weather", "forever")
    frame.pin(OTHER, "art", "forever")
    frame.unpin(FRAME)
    frames = frame.document()["frames"]
    assert frames[FRAME]["pin"] is None
    assert frames[OTHER]["pin"]["what"] == "art"


def test_each_frame_has_its_own_seq(tmp_path):
    # One frame's pins advancing its counter does not move another frame's, so a
    # frame only redraws on a change to its own pin.
    frame = _make(tmp_path, frames=[FRAME, OTHER])
    frame.pin(FRAME, "weather", "forever")
    frame.pin(FRAME, "art", "forever")
    other = frame.pin(OTHER, "weather", "forever")
    assert other["seq"] == 1


def test_art_pin_reads_that_frames_own_history(tmp_path):
    # Review Focus 2 / requirement: an art pin captures the piece from the pinned
    # frame's own history, not another frame's.
    nightstand_history = tmp_path / "public" / "frames" / FRAME / "art-history.json"
    office_history = tmp_path / "public" / "frames" / OTHER / "art-history.json"
    _write_history(nightstand_history, {"file": "n.jpg", "id": "Collection/n.jpg"})
    _write_history(office_history, {"file": "o.jpg", "id": "Collection/o.jpg"})
    frame = _make(
        tmp_path,
        frames=[FRAME, OTHER],
        art_history={FRAME: nightstand_history, OTHER: office_history},
    )
    assert frame.pin(FRAME, "art", "forever")["piece"] == "Collection/n.jpg"
    assert frame.pin(OTHER, "art", "forever")["piece"] == "Collection/o.jpg"


# --------------------------------------------------------------------------- #
# Per-frame quiet hours: a window, explicit none, and fall back to shared
# --------------------------------------------------------------------------- #


def test_per_frame_quiet_hours_window_is_stored(tmp_path):
    frame = _make(tmp_path, frames=[FRAME, OTHER])
    result = frame.update_settings(
        {"quiet_hours": {"start": "23:30", "end": "05:30"}}, frame=FRAME
    )
    assert result == {"start": "23:30", "end": "05:30"}
    frames = frame.document()["frames"]
    assert frames[FRAME]["quiet_hours"] == {"start": "23:30", "end": "05:30"}
    # The other frame still falls back to the shared quiet hours (null override).
    assert frames[OTHER]["quiet_hours"] is None


def test_per_frame_quiet_hours_can_be_disabled(tmp_path):
    # The office can set no quiet hours at all with {"enabled": false}.
    frame = _make(tmp_path, frames=[FRAME, OTHER])
    result = frame.update_settings({"quiet_hours": {"enabled": False}}, frame=OTHER)
    assert result == {"enabled": False}
    assert frame.document()["frames"][OTHER]["quiet_hours"] == {"enabled": False}


def test_per_frame_quiet_hours_null_falls_back_to_shared(tmp_path):
    # Setting a window then clearing it with null returns the frame to the shared
    # quiet hours (a null override in the document).
    frame = _make(tmp_path, frames=[FRAME])
    frame.update_settings({"quiet_hours": {"start": "23:00", "end": "06:00"}}, frame=FRAME)
    result = frame.update_settings({"quiet_hours": None}, frame=FRAME)
    assert result is None
    assert frame.document()["frames"][FRAME]["quiet_hours"] is None


def test_per_frame_quiet_hours_window_needs_both_times(tmp_path):
    frame = _make(tmp_path, frames=[FRAME])
    with pytest.raises(ArtError) as info:
        frame.update_settings({"quiet_hours": {"start": "23:00"}}, frame=FRAME)
    assert info.value.status == 400


def test_a_shared_key_cannot_be_set_per_frame(tmp_path):
    # now_playing_kinds is shared; naming a frame with it is a 400, so the two
    # scopes never cross.
    frame = _make(tmp_path, frames=[FRAME])
    with pytest.raises(ArtError) as info:
        frame.update_settings({"now_playing_kinds": ["music"]}, frame=FRAME)
    assert info.value.status == 400


def test_a_per_frame_write_leaves_the_other_frame_untouched(tmp_path):
    frame = _make(tmp_path, frames=[FRAME, OTHER])
    frame.update_settings({"quiet_hours": {"enabled": False}}, frame=OTHER)
    frame.update_settings({"quiet_hours": {"start": "22:00", "end": "07:00"}}, frame=FRAME)
    frames = frame.document()["frames"]
    assert frames[OTHER]["quiet_hours"] == {"enabled": False}
    assert frames[FRAME]["quiet_hours"] == {"start": "22:00", "end": "07:00"}


# --------------------------------------------------------------------------- #
# Migration: the old single top-level pin becomes the nightstand's
# --------------------------------------------------------------------------- #


def _write_legacy_state(path: Path, *, pin, seq) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "settings": {
                    "now_playing_kinds": ["music", "podcast"],
                    "quiet_hours": {"start": "22:00", "end": "06:00"},
                },
                "pin": pin,
                "seq": seq,
            }
        ),
        encoding="utf-8",
    )


def test_legacy_top_level_pin_migrates_to_the_nightstand(tmp_path):
    state = tmp_path / "state" / "frame-control.json"
    legacy_pin = {
        "what": "art",
        "piece": "Collection/a.jpg",
        "until": None,
        "seq": 4,
        "set_at": "2026-11-09T07:00:00-08:00",
    }
    _write_legacy_state(state, pin=legacy_pin, seq=4)
    frame = FrameControl(state, frames=[FRAME, OTHER], legacy_frame=FRAME)
    frames = frame.document()["frames"]
    # The old pin is now the nightstand's; the office starts clean.
    assert frames[FRAME]["pin"] == {**legacy_pin, "board": None}
    assert frames[OTHER]["pin"] is None
    # The shared settings survive the migration.
    assert frame.document()["settings"]["now_playing_kinds"] == ["music", "podcast"]


def test_migration_keeps_the_seq_climbing(tmp_path):
    # After migrating a pin at seq 4, the next pin on that frame is strictly
    # greater, so the frame still sees a change it has not applied.
    state = tmp_path / "state" / "frame-control.json"
    legacy_pin = {"what": "weather", "piece": None, "until": None, "seq": 4,
                  "set_at": "2026-11-09T07:00:00-08:00"}
    _write_legacy_state(state, pin=legacy_pin, seq=4)
    frame = FrameControl(state, frames=[FRAME], legacy_frame=FRAME)
    nxt = frame.pin(FRAME, "art", "forever")
    assert nxt["seq"] > 4


def test_legacy_state_with_no_pin_migrates_cleanly(tmp_path):
    state = tmp_path / "state" / "frame-control.json"
    _write_legacy_state(state, pin=None, seq=2)
    frame = FrameControl(state, frames=[FRAME, OTHER], legacy_frame=FRAME)
    frames = frame.document()["frames"]
    assert frames[FRAME]["pin"] is None
    assert frames[OTHER]["pin"] is None


# --------------------------------------------------------------------------- #
# Boards, schedules, gap and the board pin (frame boards, hub config)
# --------------------------------------------------------------------------- #

BOARD = {
    "name": "Desk day",
    "layout": "focus",
    "slots": [{"block": "time", "options": {}}, None, None, None, None],
}


def _board(**changes):
    board = json.loads(json.dumps(BOARD))
    board.update(changes)
    return board


def _entry(board="desk-day", days=("mon", "tue"), start="09:00", end="17:00", alt=None, **extra):
    entry = {
        "board": board,
        "days": list(days),
        "start": start,
        "end": end,
        "alternate_art_minutes": alt,
    }
    entry.update(extra)
    return entry


def _with_boards(tmp_path, **kwargs):
    control = _make(tmp_path, frames=[FRAME, OTHER], **kwargs)
    control.save_board(_board())
    control.save_board(_board(name="Evening"))
    return control


def test_document_always_carries_boards_schedule_and_gap(tmp_path):
    control = _make(tmp_path, frames=[FRAME, OTHER])
    doc = control.document()
    assert doc["boards"] == []
    for fid in (FRAME, OTHER):
        assert doc["frames"][fid]["schedule"] == []
        assert doc["frames"][fid]["gap_minutes"] == 10
        assert doc["frames"][fid]["pin"] is None


def test_old_state_without_boards_loads_cleanly(tmp_path):
    control = _make(tmp_path, frames=[FRAME, OTHER])
    control.state.parent.mkdir(parents=True)
    control.state.write_text(json.dumps({
        "settings": {"now_playing_kinds": ["music"]},
        "frames": {FRAME: {"quiet_hours": None, "pin": {
            "what": "weather", "piece": None, "until": None, "seq": 4, "set_at": "x"}, "seq": 4}},
    }))
    doc = control.document()
    assert doc["boards"] == []
    assert doc["frames"][FRAME]["schedule"] == []
    assert doc["frames"][FRAME]["gap_minutes"] == 10
    assert doc["frames"][FRAME]["pin"]["what"] == "weather"
    assert doc["frames"][FRAME]["pin"]["board"] is None


def test_save_assigns_id_from_name_and_suffixes_collisions(tmp_path):
    control = _make(tmp_path)
    first = control.save_board(_board())
    second = control.save_board(_board())
    third = control.save_board(_board(name="  Desk Day!! "))
    assert first["id"] == "desk-day"
    assert second["id"] == "desk-day-2"
    assert third["id"] == "desk-day-3"
    assert third["name"] == "Desk Day!!"
    assert [b["id"] for b in control.document()["boards"]] == [
        "desk-day", "desk-day-2", "desk-day-3",
    ]


def test_save_with_an_unsluggable_name_still_gets_an_id(tmp_path):
    control = _make(tmp_path)
    assert control.save_board(_board(name="123"))["id"] == "board"


def test_save_with_id_replaces_in_place_and_new_id_creates(tmp_path):
    control = _make(tmp_path)
    control.save_board(_board())
    control.save_board(_board(name="Other"))
    control.save_board(_board(id="desk-day", name="Renamed"))
    boards = control.document()["boards"]
    assert [(b["id"], b["name"]) for b in boards] == [("desk-day", "Renamed"), ("other", "Other")]
    control.save_board(_board(id="fresh", name="Fresh"))
    assert control.document()["boards"][-1]["id"] == "fresh"


def test_save_refuses_bad_boards_with_400_and_stores_nothing(tmp_path):
    control = _make(tmp_path)
    for bad in (
        _board(layout="nope"),
        _board(slots=[None]),
        _board(name=""),
        _board(extra=1),
        "board",
    ):
        with pytest.raises(ArtError) as error:
            control.save_board(bad)
        assert error.value.status == 400
    assert control.document()["boards"] == []


def test_board_cap_is_twelve(tmp_path):
    control = _make(tmp_path)
    for index in range(12):
        control.save_board(_board(name=f"B{index}"))
    with pytest.raises(ArtError) as error:
        control.save_board(_board(name="One more"))
    assert error.value.status == 409
    assert "12" in error.value.message
    # Replacing an existing board is still fine at the cap.
    control.save_board(_board(id="b0", name="B0 again"))


def test_delete_unknown_board_is_404(tmp_path):
    control = _make(tmp_path)
    with pytest.raises(ArtError) as error:
        control.delete_board("nope")
    assert error.value.status == 404


def test_delete_board_removes_it(tmp_path):
    control = _with_boards(tmp_path)
    assert control.delete_board("evening") == "evening"
    assert [b["id"] for b in control.document()["boards"]] == ["desk-day"]


def test_delete_board_in_a_schedule_is_409_and_names_use(tmp_path):
    control = _with_boards(tmp_path)
    control.set_schedule(OTHER, [_entry(board="evening")])
    with pytest.raises(ArtError) as error:
        control.delete_board("evening")
    assert error.value.status == 409
    assert "used" in error.value.message
    assert [b["id"] for b in control.document()["boards"]] == ["desk-day", "evening"]


def test_delete_board_that_is_pinned_is_409(tmp_path):
    control = _with_boards(tmp_path)
    control.pin(FRAME, "board", "forever", board="evening")
    with pytest.raises(ArtError) as error:
        control.delete_board("evening")
    assert error.value.status == 409
    control.unpin(FRAME)
    control.delete_board("evening")


def test_pin_a_board(tmp_path):
    control = _with_boards(tmp_path)
    pin = control.pin(FRAME, "board", "4h", board="desk-day")
    assert pin["what"] == "board"
    assert pin["board"] == "desk-day"
    assert pin["piece"] is None
    assert pin["seq"] == 1
    assert control.document()["frames"][FRAME]["pin"] == pin
    assert control.document()["frames"][OTHER]["pin"] is None


def test_pin_board_needs_an_existing_board(tmp_path):
    control = _with_boards(tmp_path)
    for board in (None, "", "nope", 3):
        with pytest.raises(ArtError) as error:
            control.pin(FRAME, "board", "forever", board=board)
        assert error.value.status in (400, 404)
    assert control.document()["frames"][FRAME]["pin"] is None


def test_other_pins_refuse_a_board(tmp_path):
    control = _with_boards(tmp_path)
    for what in ("art", "weather", "now_playing"):
        with pytest.raises(ArtError) as error:
            control.pin(FRAME, what, "forever", board="desk-day")
        assert error.value.status == 400


def test_other_pins_carry_a_null_board(tmp_path):
    control = _with_boards(tmp_path)
    assert control.pin(FRAME, "weather", "forever")["board"] is None


def test_a_pin_on_a_board_that_no_longer_exists_reads_as_no_pin_and_bumps_seq(tmp_path):
    control = _with_boards(tmp_path)
    control.pin(FRAME, "board", "forever", board="evening")
    # A hand edit (or an older bug) removes the board under the pin.
    raw = json.loads(control.state.read_text())
    raw["boards"] = [b for b in raw["boards"] if b["id"] != "evening"]
    control.state.write_text(json.dumps(raw))
    assert control.document()["frames"][FRAME]["pin"] is None
    pin = control.pin(FRAME, "weather", "forever")
    assert pin["seq"] == 3  # 1 for the board pin, 2 for the implicit clear


@pytest.mark.parametrize("gap", [5, 10, 35, 60])
def test_gap_accepts_five_to_sixty_step_five(tmp_path, gap):
    control = _with_boards(tmp_path)
    result = control.set_schedule(FRAME, [], gap_minutes=gap)
    assert result == {"schedule": [], "gap_minutes": gap}
    assert control.document()["frames"][FRAME]["gap_minutes"] == gap


@pytest.mark.parametrize("gap", [0, 4, 7, 65, 120, True, 10.0, "10"])
def test_gap_refuses_everything_else(tmp_path, gap):
    control = _with_boards(tmp_path)
    with pytest.raises(ArtError) as error:
        control.set_schedule(FRAME, [], gap_minutes=gap)
    assert error.value.status == 400


def test_set_schedule_stores_and_publishes_per_frame(tmp_path):
    control = _with_boards(tmp_path)
    result = control.set_schedule(
        FRAME, [_entry(days=("wed", "mon")), _entry(board="evening", start="18:00", end="22:00")]
    )
    assert result["gap_minutes"] == 10
    first, second = result["schedule"]
    assert first["days"] == ["mon", "wed"]  # normalized to week order
    assert first["id"] != second["id"]
    assert set(first) == {"id", "board", "days", "start", "end", "alternate_art_minutes"}
    assert control.document()["frames"][FRAME]["schedule"] == result["schedule"]
    assert control.document()["frames"][OTHER]["schedule"] == []


def test_set_schedule_replaces_the_whole_list_and_keeps_the_gap(tmp_path):
    control = _with_boards(tmp_path)
    control.set_schedule(FRAME, [_entry()], gap_minutes=20)
    result = control.set_schedule(FRAME, [])
    assert result == {"schedule": [], "gap_minutes": 20}


def test_entry_ids_are_kept_when_given_and_must_be_unique(tmp_path):
    control = _with_boards(tmp_path)
    result = control.set_schedule(FRAME, [_entry(id="am"), _entry(days=("sat",), id="pm")])
    assert [e["id"] for e in result["schedule"]] == ["am", "pm"]
    with pytest.raises(ArtError) as error:
        control.set_schedule(FRAME, [_entry(id="am"), _entry(days=("sat",), id="am")])
    assert error.value.status == 400
    with pytest.raises(ArtError):
        control.set_schedule(FRAME, [_entry(id="Bad Id")])


def test_unknown_and_malformed_frames(tmp_path):
    control = _with_boards(tmp_path)
    with pytest.raises(ArtError) as error:
        control.set_schedule("ghost", [])
    assert error.value.status == 404
    for bad in ("Bad Frame", 3, None):
        with pytest.raises(ArtError) as error:
            control.set_schedule(bad, [])
        assert error.value.status == 400


@pytest.mark.parametrize(
    "entry",
    [
        _entry(board="nope"),
        _entry(board=None),
        _entry(days=()),
        _entry(days=("mon", "mon")),
        _entry(days=("monday",)),
        _entry(days="mon"),
        _entry(start="9:00"),
        _entry(start="24:00"),
        _entry(end="17:60"),
        _entry(start="09:00", end="09:00"),
        _entry(alt=0),
        _entry(alt=4),
        _entry(alt=7),
        _entry(alt=245),
        _entry(alt=True),
        _entry(alt="20"),
        _entry(extra=1),
    ],
)
def test_bad_entries_are_refused(tmp_path, entry):
    control = _with_boards(tmp_path)
    with pytest.raises(ArtError) as error:
        control.set_schedule(FRAME, [entry])
    assert error.value.status == 400
    assert control.document()["frames"][FRAME]["schedule"] == []


def test_missing_entry_keys_are_refused(tmp_path):
    control = _with_boards(tmp_path)
    entry = _entry()
    del entry["alternate_art_minutes"]
    with pytest.raises(ArtError):
        control.set_schedule(FRAME, [entry])
    with pytest.raises(ArtError):
        control.set_schedule(FRAME, "nope")
    with pytest.raises(ArtError):
        control.set_schedule(FRAME, ["nope"])


def test_schedule_cap_is_fourteen(tmp_path):
    control = _with_boards(tmp_path)
    days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    entries = [
        _entry(days=(d,), start=s, end=e)
        for d in days
        for s, e in (("08:00", "09:00"), ("10:00", "11:00"))
    ]
    assert len(control.set_schedule(FRAME, entries)["schedule"]) == 14
    with pytest.raises(ArtError) as error:
        control.set_schedule(FRAME, entries + [_entry(days=("mon",), start="12:00", end="13:00")])
    assert error.value.status == 400
    assert "14" in error.value.message


# -- overlap ---------------------------------------------------------------- #


def _overlaps(control, a, b):
    try:
        control.set_schedule(FRAME, [a, b])
    except ArtError as error:
        assert error.status == 400
        return error.message
    return None


def test_overlap_on_one_day_is_refused_and_names_both_entries(tmp_path):
    control = _with_boards(tmp_path)
    message = _overlaps(
        control,
        _entry(board="desk-day", start="09:00", end="17:00"),
        _entry(board="evening", start="16:00", end="18:00"),
    )
    assert message is not None
    for needle in ("Desk day", "Evening", "09:00", "17:00", "16:00", "18:00"):
        assert needle in message


def test_touching_windows_do_not_overlap(tmp_path):
    control = _with_boards(tmp_path)
    assert _overlaps(
        control,
        _entry(start="09:00", end="12:00"),
        _entry(board="evening", start="12:00", end="15:00"),
    ) is None


def test_same_times_on_different_days_do_not_overlap(tmp_path):
    control = _with_boards(tmp_path)
    assert _overlaps(
        control,
        _entry(days=("mon",), start="09:00", end="17:00"),
        _entry(board="evening", days=("tue",), start="09:00", end="17:00"),
    ) is None


def test_overlap_needs_a_shared_day(tmp_path):
    control = _with_boards(tmp_path)
    assert _overlaps(
        control,
        _entry(days=("mon", "tue"), start="09:00", end="17:00"),
        _entry(board="evening", days=("tue", "wed"), start="10:00", end="11:00"),
    ) is not None


def test_a_midnight_window_spills_into_the_next_day(tmp_path):
    control = _with_boards(tmp_path)
    night = _entry(days=("mon",), start="22:00", end="02:00")
    # Tuesday 01:00 is inside Monday's window.
    assert _overlaps(control, night, _entry(
        board="evening", days=("tue",), start="01:00", end="03:00")) is not None
    # Monday 01:00 is not (the window belongs to its start day).
    assert _overlaps(control, night, _entry(
        board="evening", days=("mon",), start="01:00", end="03:00")) is None
    # Tuesday 02:00 onward is clear.
    assert _overlaps(control, night, _entry(
        board="evening", days=("tue",), start="02:00", end="03:00")) is None
    # Monday 21:00 to 23:00 collides on the same day.
    assert _overlaps(control, night, _entry(
        board="evening", days=("mon",), start="21:00", end="23:00")) is not None


def test_two_wrapping_windows_on_the_same_day_overlap(tmp_path):
    control = _with_boards(tmp_path)
    assert _overlaps(
        control,
        _entry(days=("mon",), start="22:00", end="02:00"),
        _entry(board="evening", days=("mon",), start="23:00", end="01:00"),
    ) is not None


def test_sunday_night_wraps_into_monday(tmp_path):
    control = _with_boards(tmp_path)
    assert _overlaps(
        control,
        _entry(days=("sun",), start="23:00", end="01:00"),
        _entry(board="evening", days=("mon",), start="00:30", end="02:00"),
    ) is not None


def test_a_window_ending_at_midnight_does_not_spill(tmp_path):
    control = _with_boards(tmp_path)
    assert _overlaps(
        control,
        _entry(days=("mon",), start="20:00", end="00:00"),
        _entry(board="evening", days=("tue",), start="00:00", end="01:00"),
    ) is None


def test_frames_are_independent_for_overlap(tmp_path):
    control = _with_boards(tmp_path)
    control.set_schedule(FRAME, [_entry()])
    control.set_schedule(OTHER, [_entry()])


# -- alternation versus gap ------------------------------------------------- #


def test_alternation_must_not_be_shorter_than_the_gap(tmp_path):
    control = _with_boards(tmp_path)
    control.set_schedule(FRAME, [_entry(alt=10)])  # equals the default gap
    with pytest.raises(ArtError) as error:
        control.set_schedule(FRAME, [_entry(alt=5)])
    assert error.value.status == 400
    assert "10" in error.value.message
    control.set_schedule(FRAME, [_entry(alt=5)], gap_minutes=5)
    control.set_schedule(FRAME, [_entry(alt=20)], gap_minutes=20)


def test_raising_the_gap_above_an_alternation_is_refused(tmp_path):
    control = _with_boards(tmp_path)
    control.set_schedule(FRAME, [_entry(alt=15)])
    with pytest.raises(ArtError) as error:
        control.set_schedule(FRAME, [_entry(alt=15)], gap_minutes=20)
    assert error.value.status == 400
    assert "15" in error.value.message and "20" in error.value.message
    assert control.document()["frames"][FRAME]["gap_minutes"] == 10
    # Clearing the alternation in the same write makes the larger gap fine.
    control.set_schedule(FRAME, [_entry(alt=None)], gap_minutes=20)
    assert control.document()["frames"][FRAME]["gap_minutes"] == 20


def test_state_persists_across_instances(tmp_path):
    control = _with_boards(tmp_path)
    control.set_schedule(FRAME, [_entry(alt=30)], gap_minutes=15)
    again = _make(tmp_path, frames=[FRAME, OTHER])
    assert again.document() == control.document()
    assert again.document()["frames"][FRAME]["gap_minutes"] == 15


def test_legacy_single_frame_state_gets_board_schedule_and_gap(tmp_path):
    control = _make(tmp_path, frames=[FRAME, OTHER], legacy_frame=FRAME)
    control.state.parent.mkdir(parents=True)
    control.state.write_text(json.dumps({
        "settings": {},
        "pin": {"what": "art", "piece": "a.jpg", "until": None, "seq": 3, "set_at": "x"},
        "seq": 3,
    }))
    frame = control.document()["frames"][FRAME]
    assert frame["pin"]["what"] == "art"
    assert frame["pin"]["board"] is None
    assert frame["schedule"] == []
    assert frame["gap_minutes"] == 10


def test_legacy_pin_on_a_missing_board_reads_as_no_pin(tmp_path):
    control = _make(tmp_path, frames=[FRAME], legacy_frame=FRAME)
    control.state.parent.mkdir(parents=True)
    control.state.write_text(json.dumps({
        "pin": {"what": "board", "board": "ghost", "until": None, "seq": 3, "set_at": "x"},
        "seq": 3,
    }))
    assert control.document()["frames"][FRAME]["pin"] is None
    assert control.pin(FRAME, "weather", "forever")["seq"] == 5


def test_a_refused_schedule_write_leaves_schedule_and_gap_unchanged(tmp_path):
    control = _with_boards(tmp_path)
    control.set_schedule(FRAME, [_entry(alt=20)], gap_minutes=15)
    before = control.document()
    for schedule, gap in (
        ([_entry(), _entry(board="evening", start="16:00", end="18:00")], 30),
        ([_entry(alt=5)], 10),
        ([_entry(alt=15)], 25),
    ):
        with pytest.raises(ArtError):
            control.set_schedule(FRAME, schedule, gap_minutes=gap)
        assert control.document() == before
