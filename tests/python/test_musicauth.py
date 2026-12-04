"""The helper secret file and the wrong-secret limiter (invented values only)."""

import os
import threading
import time

import pytest

from snaphouse import musicauth

CANARY = "ab" * 32
WRONG = "cd" * 32


def put(state_dir, text=CANARY, mode=0o600, dir_mode=0o700):
    os.chmod(state_dir, dir_mode)
    path = state_dir / musicauth.SECRET_NAME
    path.write_text(text)
    os.chmod(path, mode)
    return path


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_read_secret_returns_a_good_file(tmp_path):
    put(tmp_path)
    assert musicauth.read_secret(tmp_path) == CANARY


def test_loose_mode_file_reads_as_not_set_up(tmp_path):
    put(tmp_path, mode=0o640)
    assert musicauth.read_secret(tmp_path) is None


def test_loose_directory_reads_as_not_set_up(tmp_path):
    put(tmp_path, dir_mode=0o755)
    assert musicauth.read_secret(tmp_path) is None


@pytest.mark.parametrize("text", ["", "abc", "AB" * 32, "zz" * 32, CANARY + "00"])
def test_wrong_shape_reads_as_not_set_up(tmp_path, text):
    put(tmp_path, text=text)
    assert musicauth.read_secret(tmp_path) is None


def test_a_link_reads_as_not_set_up(tmp_path):
    os.chmod(tmp_path, 0o700)
    real = tmp_path / "elsewhere"
    real.write_text(CANARY)
    os.chmod(real, 0o600)
    os.symlink(real, tmp_path / musicauth.SECRET_NAME)
    assert musicauth.read_secret(tmp_path) is None


def test_missing_file_reads_as_not_set_up(tmp_path):
    assert musicauth.read_secret(tmp_path) is None


def test_missing_and_wrong_secret_give_same_forbidden():
    limiter = musicauth.Limiter(Clock())
    assert limiter.check(None, CANARY) == "forbidden"
    assert limiter.check(WRONG, CANARY) == "forbidden"
    assert limiter.check("", CANARY) == "forbidden"
    assert limiter.check(CANARY, CANARY) == "ok"


def test_empty_secret_is_missing_and_never_counted():
    limiter = musicauth.Limiter(Clock())
    for _ in range(50):
        assert limiter.check("", CANARY) == "forbidden"
    assert limiter.check(CANARY, CANARY) == "ok"


def test_no_secret_header_is_never_counted():
    limiter = musicauth.Limiter(Clock())
    for _ in range(50):
        assert limiter.check(None, CANARY) == "forbidden"
    assert limiter.check(CANARY, CANARY) == "ok"


def test_five_wrong_in_a_minute_then_429_even_for_right_secret():
    clock = Clock()
    limiter = musicauth.Limiter(clock)
    for _ in range(5):
        assert limiter.check(WRONG, CANARY) == "forbidden"
    assert limiter.check(CANARY, CANARY) == "limited"
    assert limiter.check(WRONG, CANARY) == "limited"
    clock.t += 59
    assert limiter.check(CANARY, CANARY) == "limited"
    clock.t += 2
    assert limiter.check(CANARY, CANARY) == "ok"


def test_wrong_secrets_spread_over_more_than_a_minute_do_not_block():
    clock = Clock()
    limiter = musicauth.Limiter(clock)
    for _ in range(4):
        limiter.check(WRONG, CANARY)
    clock.t += 61
    for _ in range(4):
        limiter.check(WRONG, CANARY)
    assert limiter.check(CANARY, CANARY) == "ok"


def test_compare_is_constant_time(monkeypatch):
    calls = []
    real = musicauth.hmac.compare_digest
    monkeypatch.setattr(musicauth.hmac, "compare_digest", lambda a, b: calls.append(1) or real(a, b))
    musicauth.Limiter(Clock()).check(WRONG, CANARY)
    assert calls


def test_secret_name_is_separate_from_the_feed():
    assert musicauth.SECRET_NAME == "music-secret"


def test_concurrent_wrong_secrets_never_exceed_the_limit(monkeypatch):
    real = musicauth.hmac.compare_digest

    def slow(a, b):
        time.sleep(0.01)  # widen the window between the limit test and the count
        return real(a, b)

    monkeypatch.setattr(musicauth.hmac, "compare_digest", slow)
    threads_n = 16
    limiter = musicauth.Limiter(Clock())
    barrier = threading.Barrier(threads_n)
    results = []

    def worker():
        barrier.wait()
        results.append(limiter.check(WRONG, CANARY))

    threads = [threading.Thread(target=worker) for _ in range(threads_n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("forbidden") == musicauth.BAD_TRIES
    assert results.count("limited") == threads_n - musicauth.BAD_TRIES


def test_default_clock_is_monotonic():
    assert musicauth.Limiter().check(WRONG, CANARY) == "forbidden"
