"""The Claude usage feed: body schema, display values, secret file, rate limit, store, CLI.

Every value is invented. ``CANARY`` is a made-up secret that must never reach a log,
a response, a status line or any stored document.
"""

from __future__ import annotations

import io
import json
import logging
import os
import stat
from datetime import datetime, timezone

import pytest

from snaphouse import claudefeed, feed

CANARY = "c0ffee" + "5" * 58  # a made-up 64 hex character secret
T0 = datetime(2026, 3, 8, 14, 0, tzinfo=timezone.utc)


def limit(id="five_hour", label="5 hours", percent=42.4, resets_at="2026-03-08T18:30:15+00:00"):
    return {"id": id, "label": label, "percent": percent, "resets_at": resets_at}


def body(*limits):
    return json.dumps({"claude": {"limits": list(limits)}}).encode()


# --------------------------------------------------------------------------- #
# schema
# --------------------------------------------------------------------------- #


def test_valid_bodies():
    got = claudefeed.parse_body(body(limit(), limit("weekly", "Week", 7, "2026-03-12T09:00:00-05:00")))
    assert [l["id"] for l in got] == ["five_hour", "weekly"]
    assert claudefeed.parse_body(body(limit(percent=0))) and claudefeed.parse_body(body(limit(percent=100)))
    assert claudefeed.parse_body(b'{"claude": null}') is None
    assert claudefeed.parse_body(body(limit(resets_at="2026-03-08T18:30Z")))


BAD_LIMITS = [
    limit(id="monthly"), limit(id=None), limit(label="Week"), limit("weekly", "5 hours"),
    limit(percent=-0.1), limit(percent=100.1), limit(percent=True), limit(percent="5"),
    limit(percent=None), limit(percent=float("1e999")),
    limit(resets_at="2026-03-08T18:30:00"), limit(resets_at="2026-03-08"), limit(resets_at=5),
    limit(resets_at="2026-13-08T18:30:00Z"), limit(resets_at="x" * 100), limit(resets_at=None),
    {**limit(), "extra": 1}, {k: v for k, v in limit().items() if k != "label"}, "five_hour", None, 5,
]


@pytest.mark.parametrize("bad", BAD_LIMITS, ids=range(len(BAD_LIMITS)))
def test_each_bad_limit_is_a_400_with_the_fixed_sentence(bad):
    with pytest.raises(claudefeed.FeedError) as err:
        claudefeed.parse_body(json.dumps({"claude": {"limits": [bad]}}).encode())
    assert err.value.status == 400 and err.value.message == claudefeed.BAD_BODY


BAD_BODIES = [
    b"", b"not json", b"[]", b"null", b"5", b'"x"', b"{}", b'{"claude": 5}', b'{"claude": {}}',
    b'{"claude": {"limits": []}}', b'{"claude": {"limits": {}}}', b'{"claude": {"limits": null}}',
    b'{"claude": {"limits": [], "x": 1}}', b'{"claude": null, "printer": null}',
    b'{"printer": null}', b'{"claude": {"limits": [{"id": "five_hour", "label": "5 hours", "percent": NaN, "resets_at": "2026-03-08T18:30:00Z"}]}}',
    b'{"claude": {"limits": [{"id": "five_hour", "label": "5 hours", "percent": Infinity, "resets_at": "2026-03-08T18:30:00Z"}]}}',
    b"\xff\xfe",
]


@pytest.mark.parametrize("raw", BAD_BODIES, ids=range(len(BAD_BODIES)))
def test_bad_bodies(raw):
    with pytest.raises(claudefeed.FeedError) as err:
        claudefeed.parse_body(raw)
    assert err.value.status == 400


def test_duplicate_ids_and_more_than_two_limits_are_refused():
    with pytest.raises(claudefeed.FeedError):
        claudefeed.parse_body(body(limit(), limit()))
    with pytest.raises(claudefeed.FeedError):
        claudefeed.parse_body(body(limit(), limit("weekly", "Week"), limit("weekly", "Week")))


def test_shown_values_round_percent_and_cut_the_reset_to_the_minute_in_utc():
    shown = claudefeed.shown(claudefeed.parse_body(body(limit(percent=42.5, resets_at="2026-03-08T13:30:59-05:00"))))
    assert shown == {"limits": [{"id": "five_hour", "label": "5 hours", "percent": 43, "resets_at": "2026-03-08T18:30:00Z"}]}
    assert isinstance(shown["limits"][0]["percent"], int)
    assert claudefeed.shown(None) is None
    assert claudefeed.shown([]) is None


# --------------------------------------------------------------------------- #
# secret file
# --------------------------------------------------------------------------- #


def make_state(tmp_path, secret=CANARY, mode=0o600, dir_mode=0o700):
    state = tmp_path / "boards"
    state.mkdir(mode=dir_mode)
    os.chmod(state, dir_mode)
    if secret is not None:
        path = state / claudefeed.SECRET_NAME
        path.write_text(secret)
        os.chmod(path, mode)
    return state


def test_read_secret(tmp_path):
    assert claudefeed.read_secret(make_state(tmp_path)) == CANARY


@pytest.mark.parametrize("secret, mode, dir_mode", [
    (None, 0o600, 0o700), ("short", 0o600, 0o700), (CANARY, 0o644, 0o700), (CANARY, 0o600, 0o755),
    ("Z" * 64, 0o600, 0o700), (CANARY + "\nmore", 0o600, 0o700),
])
def test_an_unusable_secret_file_reads_as_not_set_up(tmp_path, secret, mode, dir_mode):
    assert claudefeed.read_secret(make_state(tmp_path, secret, mode, dir_mode)) is None


def test_a_symlinked_secret_is_not_followed(tmp_path):
    state = make_state(tmp_path, secret=None)
    real = tmp_path / "elsewhere"
    real.write_text(CANARY)
    os.chmod(real, 0o600)
    (state / claudefeed.SECRET_NAME).symlink_to(real)
    assert claudefeed.read_secret(state) is None


def test_the_secret_check_uses_a_constant_time_compare(tmp_path, monkeypatch):
    calls = []
    real = claudefeed.hmac.compare_digest

    def spy(a, b):
        calls.append((type(a), type(b)))
        return real(a, b)

    monkeypatch.setattr(claudefeed.hmac, "compare_digest", spy)
    assert claudefeed.secret_matches(CANARY, CANARY) is True
    assert claudefeed.secret_matches(CANARY, "wrong") is False
    assert claudefeed.secret_matches(CANARY, None) is False
    assert claudefeed.secret_matches(CANARY, "é" * 70) is False
    assert len(calls) >= 3


# --------------------------------------------------------------------------- #
# rate limit
# --------------------------------------------------------------------------- #


def test_rate_limit_blocks_after_five_wrong_tries_until_the_minute_ends():
    now = [100.0]
    rl = claudefeed.RateLimit(clock=lambda: now[0])
    for _ in range(4):
        assert not rl.blocked()
        rl.wrong()
    assert not rl.blocked()
    rl.wrong()
    assert rl.blocked()
    now[0] += 59
    assert rl.blocked()
    now[0] += 2
    assert not rl.blocked()
    rl.wrong()
    assert not rl.blocked()


def test_wrong_tries_spread_over_more_than_a_minute_do_not_add_up():
    now = [0.0]
    rl = claudefeed.RateLimit(clock=lambda: now[0])
    for _ in range(4):
        rl.wrong()
    now[0] += 61
    for _ in range(4):
        rl.wrong()
    assert not rl.blocked()


# --------------------------------------------------------------------------- #
# store
# --------------------------------------------------------------------------- #


def test_store_round_trip_is_private_and_atomic(tmp_path):
    state = make_state(tmp_path, secret=None)
    limits = claudefeed.parse_body(body(limit()))
    claudefeed.save_store(state, T0, limits)
    path = state / claudefeed.STORE_NAME
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    got = claudefeed.load_store(state)
    assert got.received == T0 and got.limits == limits
    claudefeed.save_store(state, T0, None)
    assert claudefeed.load_store(state).limits is None
    assert [p.name for p in state.iterdir()] == [claudefeed.STORE_NAME]


@pytest.mark.parametrize("text", ["", "x", "[]", '{"version": 1}', '{"version": 1, "as_of": "nope", "limits": null}',
                                  '{"version": 1, "as_of": "2026-03-08T14:00:00Z", "limits": [{"id": "x"}]}'])
def test_a_missing_or_bad_store_is_no_data(tmp_path, text):
    state = make_state(tmp_path, secret=None)
    assert claudefeed.load_store(state) is None
    (state / claudefeed.STORE_NAME).write_text(text)
    assert claudefeed.load_store(state) is None


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def run(args, state, tty=True, now=lambda: T0):
    out = io.StringIO()
    code = feed.main(args, out=out, state_dir=state, owner=lambda: None, is_tty=lambda: tty, now=now)
    return code, out.getvalue()


def test_setup_creates_the_secret_prints_it_once_and_keeps_it_private(tmp_path):
    state = make_state(tmp_path, secret=None)
    code, text = run(["setup"], state)
    assert code == 0
    secret = (state / claudefeed.SECRET_NAME).read_text()
    assert len(secret) == 64 and int(secret, 16) >= 0
    assert text.count(secret) == 1
    assert stat.S_IMODE((state / claudefeed.SECRET_NAME).stat().st_mode) == 0o600
    assert stat.S_IMODE(state.stat().st_mode) == 0o700
    again_code, again = run(["setup"], state)
    assert again_code == 0 and secret not in again
    assert (state / claudefeed.SECRET_NAME).read_text() == secret


def test_setup_and_rotate_refuse_when_output_is_not_a_terminal(tmp_path):
    state = make_state(tmp_path, secret=None)
    code, text = run(["setup"], state, tty=False)
    assert code != 0 and not (state / claudefeed.SECRET_NAME).exists()
    assert "terminal" in text
    make_state_secret = state / claudefeed.SECRET_NAME
    make_state_secret.write_text(CANARY)
    os.chmod(make_state_secret, 0o600)
    code, text = run(["rotate"], state, tty=False)
    assert code != 0 and make_state_secret.read_text() == CANARY and CANARY not in text


def test_rotate_replaces_the_secret_and_prints_only_the_new_one(tmp_path):
    state = make_state(tmp_path)
    code, text = run(["rotate"], state)
    new = (state / claudefeed.SECRET_NAME).read_text()
    assert code == 0 and new != CANARY and text.count(new) == 1 and CANARY not in text
    assert stat.S_IMODE((state / claudefeed.SECRET_NAME).stat().st_mode) == 0o600


def test_rotate_without_a_secret_says_to_run_setup(tmp_path):
    state = make_state(tmp_path, secret=None)
    code, text = run(["rotate"], state)
    assert code != 0 and "setup" in text


def test_status_never_prints_the_secret_and_reports_the_age(tmp_path):
    state = make_state(tmp_path)
    code, text = run(["status"], state, tty=False)
    assert code == 0 and CANARY not in text and "no post yet" in text
    claudefeed.save_store(state, T0, claudefeed.parse_body(body(limit())))
    later = datetime(2026, 3, 8, 14, 5, tzinfo=timezone.utc)
    code, text = run(["status"], state, tty=False, now=lambda: later)
    assert "300" in text and CANARY not in text and "42" not in text
    (tmp_path / "x").mkdir()
    code, text = run(["status"], make_state(tmp_path / "x", secret=None), tty=False)
    assert "not set up" in text


def test_there_is_no_show_command_and_setup_needs_the_directory(tmp_path):
    state = make_state(tmp_path)
    code, text = run(["show"], state)
    assert code == 2 and CANARY not in text
    code, text = run(["setup"], tmp_path / "missing")
    assert code != 0


def test_a_loose_directory_is_refused_by_setup(tmp_path):
    state = make_state(tmp_path, secret=None, dir_mode=0o755)
    code, text = run(["setup"], state)
    assert code != 0 and not (state / claudefeed.SECRET_NAME).exists()


# --------------------------------------------------------------------------- #
# review fixes (round 1)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("when", [
    "9999-12-31T23:59:00-23:59", "0001-01-01T00:00:00+01:00", "0001-01-01T00:00:00Z", "9999-12-31T23:59:59Z",
    "1999-12-31T23:59:59Z", "2101-01-01T00:00:00Z", "2100-12-31T23:59:59-01:00",
])
def test_resets_at_outside_2000_to_2100_utc_is_a_400(when):
    with pytest.raises(claudefeed.FeedError) as err:
        claudefeed.parse_body(body(limit(resets_at=when)))
    assert err.value.status == 400 and err.value.message == claudefeed.BAD_BODY


@pytest.mark.parametrize("when", ["2000-01-01T00:00:00Z", "2100-12-31T23:59:59Z", "2000-01-01T05:00:00+05:00"])
def test_resets_at_inside_the_window_is_accepted(when):
    assert claudefeed.parse_body(body(limit(resets_at=when)))


@pytest.mark.parametrize("raw", [
    b'{"claude": {"limits": []}, "claude": null}',
    b'{"claude": null, "claude": null}',
    b'{"claude": {"limits": [{"id": "five_hour", "id": "weekly", "label": "5 hours", "percent": 1, "resets_at": "2026-03-08T18:30:00Z"}]}}',
    b'{"claude": {"limits": [{"id": "five_hour", "label": "5 hours", "percent": 1, "percent": 2, "resets_at": "2026-03-08T18:30:00Z"}]}}',
    b'{"claude": {"limits": [], "limits": []}}',
])
def test_repeated_json_keys_are_a_400(raw):
    with pytest.raises(claudefeed.FeedError) as err:
        claudefeed.parse_body(raw)
    assert err.value.status == 400


def test_a_trailing_newline_in_the_secret_file_is_not_set_up(tmp_path):
    state = make_state(tmp_path, secret=CANARY + "\n")
    assert claudefeed.read_secret(state) is None


def test_setup_and_rotate_never_write_a_newline(tmp_path):
    state = make_state(tmp_path, secret=None)
    run(["setup"], state)
    assert "\n" not in (state / claudefeed.SECRET_NAME).read_text()
    run(["rotate"], state)
    assert "\n" not in (state / claudefeed.SECRET_NAME).read_text()
    assert claudefeed.read_secret(state) is not None


def test_load_store_does_not_follow_a_symlink(tmp_path):
    state = make_state(tmp_path, secret=None)
    real = tmp_path / "elsewhere.json"
    real.write_text(json.dumps({"version": 1, "as_of": "2026-03-08T14:00:00Z", "limits": None}))
    (state / claudefeed.STORE_NAME).symlink_to(real)
    assert claudefeed.load_store(state) is None


def test_load_store_does_not_hang_on_a_fifo(tmp_path):
    state = make_state(tmp_path, secret=None)
    os.mkfifo(state / claudefeed.STORE_NAME)
    assert claudefeed.load_store(state) is None


def test_load_store_reads_a_regular_file_and_is_bounded(tmp_path):
    state = make_state(tmp_path, secret=None)
    (state / claudefeed.STORE_NAME).write_text(" " * (claudefeed.MAX_BODY_BYTES * 3) + "{}")
    assert claudefeed.load_store(state) is None
