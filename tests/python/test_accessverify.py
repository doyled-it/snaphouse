"""Tests for the Cloudflare Access token verifier (lib/snaphouse/accessverify.py).

Tokens are signed with the ``openssl`` command line tool, so the verifier (stdlib
only, RS256 with ``pow``) is checked against an independent implementation.
Nothing here is a real key: the keys are generated into a temp directory for the
test session and thrown away.
"""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from snaphouse import accessverify as av

ISS = "https://example-team.cloudflareaccess.com"
AUD = "a" * 64
NOW = 1_800_000_000.0

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="needs the openssl CLI")


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64j(obj) -> str:
    return b64(json.dumps(obj, separators=(",", ":")).encode())


class Key:
    def __init__(self, directory: Path, kid: str) -> None:
        self.kid = kid
        self.path = directory / f"{kid}.pem"
        subprocess.run(
            ["openssl", "genrsa", "-out", str(self.path), "2048"],
            check=True, capture_output=True,
        )
        out = subprocess.run(
            ["openssl", "rsa", "-in", str(self.path), "-noout", "-modulus"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        self.n = int(out.split("=", 1)[1], 16)
        self.e = 65537

    def jwk(self) -> dict:
        n = self.n.to_bytes((self.n.bit_length() + 7) // 8, "big")
        e = self.e.to_bytes(3, "big")
        return {"kty": "RSA", "kid": self.kid, "alg": "RS256", "use": "sig", "n": b64(n), "e": b64(e)}

    def sign(self, signing_input: str) -> bytes:
        return subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", str(self.path)],
            input=signing_input.encode(), check=True, capture_output=True,
        ).stdout

    def token(self, claims: dict | None = None, header: dict | None = None) -> str:
        head = {"alg": "RS256", "kid": self.kid, "typ": "JWT"}
        head.update(header or {})
        body = {"iss": ISS, "aud": [AUD], "exp": NOW + 600, "iat": NOW - 5, "nbf": NOW - 5}
        body.update(claims or {})
        signing_input = f"{b64j(head)}.{b64j(body)}"
        return f"{signing_input}.{b64(self.sign(signing_input))}"


@pytest.fixture(scope="session")
def keys(tmp_path_factory):
    d = tmp_path_factory.mktemp("keys")
    return Key(d, "key-one"), Key(d, "key-two")


def jwks(*ks: Key) -> dict:
    return {"keys": [k.jwk() for k in ks], "public_cert": {"kid": "x", "cert": "ignored"}}


def verifier(keys_, now=NOW, **kw):
    store = av.KeyStore(lambda: jwks(*keys_), clock=lambda: now)
    return av.Verifier(store, issuer=ISS, audience=AUD, clock=lambda: now, **kw)


def test_a_good_token_is_accepted(keys):
    assert verifier(keys[:1]).check(keys[0].token()) is True


def test_aud_may_be_a_string_or_a_list(keys):
    v = verifier(keys[:1])
    assert v.check(keys[0].token({"aud": AUD})) is True
    assert v.check(keys[0].token({"aud": ["other", AUD]})) is True


@pytest.mark.parametrize(
    "claims",
    [
        {"exp": NOW - 61},
        {"nbf": NOW + 61},
        {"aud": ["b" * 64]},
        {"aud": []},
        {"aud": 5},
        {"iss": "https://evil.cloudflareaccess.com"},
        {"iss": ISS + "/"},
        {"iss": None},
    ],
)
def test_bad_claims_are_refused(keys, claims):
    assert verifier(keys[:1]).check(keys[0].token(claims)) is False


def test_a_missing_exp_is_refused(keys):
    body = {"iss": ISS, "aud": [AUD]}
    head = {"alg": "RS256", "kid": keys[0].kid}
    signing_input = f"{b64j(head)}.{b64j(body)}"
    token = f"{signing_input}.{b64(keys[0].sign(signing_input))}"
    assert verifier(keys[:1]).check(token) is False


def test_small_clock_skew_is_allowed(keys):
    v = verifier(keys[:1])
    assert v.check(keys[0].token({"exp": NOW - 30})) is True
    assert v.check(keys[0].token({"nbf": NOW + 30})) is True


@pytest.mark.parametrize("claim", ["exp", "nbf"])
def test_non_numeric_times_are_refused(keys, claim):
    v = verifier(keys[:1])
    for bad in ("9999999999", True, None, float("nan")):
        assert v.check(keys[0].token({claim: bad})) is False


@pytest.mark.parametrize("alg", ["none", "HS256", "RS384", "rs256", "", None])
def test_only_rs256_is_accepted(keys, alg):
    assert verifier(keys[:1]).check(keys[0].token(header={"alg": alg})) is False


def test_a_bad_signature_is_refused(keys):
    token = keys[0].token()
    head, body, sig = token.split(".")
    raw = bytearray(base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4)))
    raw[-1] ^= 1
    assert verifier(keys[:1]).check(f"{head}.{body}.{b64(bytes(raw))}") is False


def test_a_tampered_payload_is_refused(keys):
    head, body, sig = keys[0].token().split(".")
    forged = b64j({"iss": ISS, "aud": [AUD], "exp": NOW + 99999})
    assert verifier(keys[:1]).check(f"{head}.{forged}.{sig}") is False


def test_a_token_signed_by_another_key_is_refused(keys):
    token = keys[1].token(header={"kid": keys[0].kid})
    assert verifier(keys[:1]).check(token) is False


def test_an_unknown_kid_is_refused(keys):
    assert verifier(keys[:1]).check(keys[1].token()) is False


@pytest.mark.parametrize(
    "token",
    ["", "a", "a.b", "a.b.c.d", "...", "x" * 9000, "e30.e30.", "!!!.e30.e30", None, 5],
)
def test_malformed_tokens_are_refused(keys, token):
    assert verifier(keys[:1]).check(token) is False


def test_a_non_ascii_token_is_refused_with_a_token_error_not_a_surprise(keys):
    good = keys[0].token()
    head, body, sig = good.split(".")
    for bad in (f"{head}.{body}\u00e9.{sig}", f"{head}.{body}.{sig}\u00e9", f"\u00e9{head}.{body}.{sig}"):
        with pytest.raises(av.TokenError):
            verifier(keys[:1]).verify(bad)
        assert verifier(keys[:1]).check(bad) is False


def test_a_signature_longer_than_the_modulus_is_refused(keys):
    token = keys[0].token()
    head, body, sig = token.split(".")
    raw = base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4))
    padded = b"\x00" + raw
    assert verifier(keys[:1]).check(f"{head}.{body}.{b64(padded)}") is False


def test_a_signature_plus_the_modulus_is_refused(keys):
    """Signature malleability: s and s + n are the same residue."""
    token = keys[0].token()
    head, body, sig = token.split(".")
    raw = base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4))
    bumped = (int.from_bytes(raw, "big") + keys[0].n).to_bytes(257, "big")
    assert verifier(keys[:1]).check(f"{head}.{body}.{b64(bumped)}") is False


# ---- key cache ----------------------------------------------------------------------


class Fetcher:
    def __init__(self, *docs):
        self.docs = list(docs)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        doc = self.docs[min(self.calls - 1, len(self.docs) - 1)]
        if isinstance(doc, Exception):
            raise doc
        return doc


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


def test_keys_are_fetched_once_and_cached(keys):
    fetch, clock = Fetcher(jwks(*keys)), Clock()
    store = av.KeyStore(fetch, clock=clock)
    assert store.get("key-one") is not None
    assert store.get("key-two") is not None
    assert fetch.calls == 1


def test_keys_are_refreshed_after_the_ttl(keys):
    fetch, clock = Fetcher(jwks(*keys)), Clock()
    store = av.KeyStore(fetch, clock=clock)
    store.get("key-one")
    clock.t += av.KEY_TTL_S + 1
    store.get("key-one")
    assert fetch.calls == 2


def test_an_unknown_kid_refetches_once_a_minute_at_most(keys):
    fetch, clock = Fetcher(jwks(keys[0])), Clock()
    store = av.KeyStore(fetch, clock=clock)
    assert store.get("key-one") is not None
    assert store.get("rotated") is None
    assert store.get("rotated") is None
    assert fetch.calls == 1  # inside the minute after the first fetch
    clock.t += av.UNKNOWN_KID_REFETCH_S + 1
    assert store.get("rotated") is None
    assert fetch.calls == 2


def test_a_rotated_in_key_is_found_after_a_refetch(keys):
    fetch, clock = Fetcher(jwks(keys[0]), jwks(*keys)), Clock()
    store = av.KeyStore(fetch, clock=clock)
    assert store.get("key-one") is not None
    clock.t += av.UNKNOWN_KID_REFETCH_S + 1
    assert store.get("key-two") is not None


def test_unreachable_with_nothing_cached_fails_closed(keys):
    store = av.KeyStore(Fetcher(OSError("down")), clock=Clock())
    assert store.get("key-one") is None
    v = av.Verifier(store, issuer=ISS, audience=AUD, clock=lambda: NOW)
    assert v.check(keys[0].token()) is False


def test_stale_keys_survive_a_failed_refresh_for_a_day_then_fail_closed(keys):
    fetch, clock = Fetcher(jwks(*keys), OSError("down")), Clock()
    store = av.KeyStore(fetch, clock=clock)
    assert store.get("key-one") is not None
    clock.t += av.KEY_TTL_S + 1
    assert store.get("key-one") is not None  # refresh failed, stale keys still serve
    clock.t += av.STALE_MAX_S
    assert store.get("key-one") is None


def test_a_malformed_key_document_keeps_the_old_keys(keys):
    fetch, clock = Fetcher(jwks(keys[0]), {"keys": "nope"}), Clock()
    store = av.KeyStore(fetch, clock=clock)
    assert store.get("key-one") is not None
    clock.t += av.KEY_TTL_S + 1
    assert store.get("key-one") is not None


def test_jwks_entries_that_are_not_usable_rsa_keys_are_skipped(keys):
    doc = jwks(keys[0])
    doc["keys"] += [
        {"kty": "EC", "kid": "ec", "n": "AQ", "e": "AQ"},
        {"kty": "RSA", "kid": "short", "n": b64(b"\x01\x02"), "e": b64(b"\x03")},
        {"kty": "RSA", "kid": "even-e", "n": keys[0].jwk()["n"], "e": b64(b"\x04")},
        {"kty": "RSA", "n": keys[0].jwk()["n"], "e": "AQAB"},
        "junk",
    ]
    parsed = av.parse_jwks(doc)
    assert set(parsed) == {"key-one"}


# ---- the HTTP surface ---------------------------------------------------------------


class CountingStore:
    """A key store that records lookups, so a request with no token is shown to touch nothing."""

    def __init__(self, inner):
        self.inner, self.lookups = inner, 0

    def get(self, kid):
        self.lookups += 1
        return self.inner.get(kid)


def app(keys_, now=NOW):
    store = CountingStore(av.KeyStore(lambda: jwks(*keys_), clock=lambda: now))
    return av.AccessApp(av.Verifier(store, issuer=ISS, audience=AUD, clock=lambda: now)), store


def test_verify_marks_a_valid_token_as_member(keys):
    a, _ = app(keys[:1])
    status, head, _ = a.handle("GET", "/verify", {"Cf-Access-Jwt-Assertion": keys[0].token()})
    assert status == 200
    assert head["X-Snaphouse-Member"] == "1"


def test_verify_answers_200_without_the_mark_for_anything_else(keys):
    a, _ = app(keys[:1])
    for headers in ({}, {"Cf-Access-Jwt-Assertion": ""}, {"Cf-Access-Jwt-Assertion": "junk"},
                    {"Cf-Access-Jwt-Assertion": keys[0].token({"exp": NOW - 999})}):
        status, head, _ = a.handle("GET", "/verify", headers)
        assert status == 200
        assert "X-Snaphouse-Member" not in head


def test_a_request_with_no_token_never_touches_the_keys(keys):
    a, store = app(keys[:1])
    a.handle("GET", "/verify", {})
    a.handle("GET", "/gate", {"X-Snaphouse-Origin-Base": "tunnel"})
    assert store.lookups == 0


def test_header_names_are_case_insensitive(keys):
    a, _ = app(keys[:1])
    _, head, _ = a.handle("GET", "/verify", {"cf-access-jwt-assertion": keys[0].token()})
    assert head["X-Snaphouse-Member"] == "1"


def test_a_client_sent_member_header_means_nothing(keys):
    a, _ = app(keys[:1])
    _, head, _ = a.handle("GET", "/verify", {"X-Snaphouse-Member": "1"})
    assert "X-Snaphouse-Member" not in head


def test_gate_lets_the_home_network_through_without_a_token(keys):
    a, _ = app(keys[:1])
    assert a.handle("GET", "/gate", {"X-Snaphouse-Origin-Base": "home"})[0] == 204


def test_gate_lets_a_member_through_and_refuses_the_rest(keys):
    a, _ = app(keys[:1])
    good = {"X-Snaphouse-Origin-Base": "tunnel", "Cf-Access-Jwt-Assertion": keys[0].token()}
    assert a.handle("GET", "/gate", good)[0] == 204
    for base in ("tunnel", "", "member", "HOME", None):
        headers = {"Cf-Access-Jwt-Assertion": "junk"}
        if base is not None:
            headers["X-Snaphouse-Origin-Base"] = base
        assert a.handle("GET", "/gate", headers)[0] == 403


def test_other_paths_and_methods(keys):
    a, _ = app(keys[:1])
    assert a.handle("GET", "/", {})[0] == 404
    assert a.handle("GET", "/verify/x", {})[0] == 404
    assert a.handle("POST", "/verify", {})[0] == 405
    assert a.handle("GET", "/verify?x=1", {})[0] == 200


def test_a_bodyless_reply_carries_no_reason_text(keys):
    a, _ = app(keys[:1])
    for headers in ({}, {"Cf-Access-Jwt-Assertion": keys[0].token()}):
        _, _, body = a.handle("GET", "/verify", headers)
        assert body == b""
