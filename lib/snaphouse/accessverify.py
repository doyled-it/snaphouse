"""The hub's Cloudflare Access token verifier.

A small loopback service nginx asks (``auth_request``) whether a request carries a valid
``Cf-Access-Jwt-Assertion`` token for this household's Access application. A valid token
makes the request a ``member`` (see ``docs/cross-repo-features.md``, "Request origin");
anything else, including a missing token, an expired one, one for another application, a
bad signature or keys that cannot be fetched, stays ``tunnel``. The service fails closed.

What it checks, all of it: the token is at most 8 KB and has three segments; the header
says ``alg`` ``RS256`` exactly and names a ``kid`` in the team's key set; the RSASSA-PKCS1-v1_5
SHA-256 signature is valid (the full encoded message is compared, so no padding is
parsed); ``iss`` equals the team domain URL; ``aud`` (a string or a list) holds the
application's AUD tag; ``exp`` is present and not past, ``nbf`` (when present) not ahead,
with 60 s of skew. The allow list of people lives in Cloudflare, not here.

Stdlib only, so the hub venv gains no dependency. The one outbound request is a GET of the
team's public key set (https, no redirects, 5 s, 256 KB). No token and no claim is ever
logged: log lines carry a status and a fixed reason code.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import hmac
import json
import logging
import math
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional

_log = logging.getLogger("snaphouse.accessverify")

MEMBER_HEADER = "X-Snaphouse-Member"
JWT_HEADER = "Cf-Access-Jwt-Assertion"
BASE_HEADER = "X-Snaphouse-Origin-Base"

MAX_TOKEN_CHARS = 8192
SKEW_S = 60
KEY_TTL_S = 3600
UNKNOWN_KID_REFETCH_S = 60
STALE_MAX_S = 24 * 3600
FETCH_TIMEOUT_S = 5.0
MAX_JWKS_BYTES = 256 * 1024
MIN_MODULUS_BITS = 2048

# DER prefix of a SHA-256 DigestInfo (RFC 8017, section 9.2).
_SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


class TokenError(Exception):
    """The token is not valid. ``str(error)`` is a fixed reason code, safe to log."""


def _b64decode(segment: str) -> bytes:
    if not isinstance(segment, str) or not segment.isascii():
        raise TokenError("encoding")
    try:
        return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    except (binascii.Error, ValueError):
        raise TokenError("encoding")


def _no_constant(name: str):
    raise ValueError("non-finite number")


def _no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _json_object(raw: bytes):
    try:
        value = json.loads(
            raw.decode("utf-8"), parse_constant=_no_constant, object_pairs_hook=_no_duplicates
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise TokenError("json")
    if not isinstance(value, dict):
        raise TokenError("json")
    return value


# ---- keys ---------------------------------------------------------------------------


def parse_jwks(document) -> dict[str, tuple[int, int]]:
    """``{kid: (n, e)}`` for the usable RSA keys in a JWKS document; others are skipped."""
    out: dict[str, tuple[int, int]] = {}
    keys = document.get("keys") if isinstance(document, dict) else None
    if not isinstance(keys, list):
        raise ValueError("no key list")
    for entry in keys:
        if not isinstance(entry, dict) or entry.get("kty") != "RSA":
            continue
        kid = entry.get("kid")
        if not isinstance(kid, str) or not kid:
            continue
        try:
            n = int.from_bytes(_b64decode(entry.get("n")), "big")
            e = int.from_bytes(_b64decode(entry.get("e")), "big")
        except TokenError:
            continue
        if n.bit_length() < MIN_MODULUS_BITS or e < 3 or e % 2 == 0 or e.bit_length() > 32:
            continue
        out[kid] = (n, e)
    return out


class KeyStore:
    """The team's signing keys, cached. ``fetch()`` returns the parsed JWKS document."""

    def __init__(self, fetch: Callable[[], object], clock: Callable[[], float] = time.time) -> None:
        self._fetch = fetch
        self._clock = clock
        self._lock = threading.Lock()
        self._keys: dict[str, tuple[int, int]] = {}
        self._last_ok: Optional[float] = None
        self._last_try: Optional[float] = None

    def _refresh(self, now: float) -> None:
        self._last_try = now
        try:
            keys = parse_jwks(self._fetch())
        except Exception as exc:  # any failure keeps what we had
            _log.warning("keys fetch failed reason=%s", type(exc).__name__)
            return
        if keys:
            self._keys = keys
            self._last_ok = now

    def get(self, kid: str) -> Optional[tuple[int, int]]:
        with self._lock:
            now = self._clock()
            if self._last_try is None:
                self._refresh(now)
            elif (self._last_ok is None or now - self._last_ok > KEY_TTL_S) and (
                now - self._last_try > UNKNOWN_KID_REFETCH_S
            ):
                self._refresh(now)
            if self._last_ok is None or now - self._last_ok > STALE_MAX_S:
                return None
            key = self._keys.get(kid)
            if key is None and now - self._last_try > UNKNOWN_KID_REFETCH_S:
                self._refresh(now)
                key = self._keys.get(kid)
            return key


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D102
        return None


def fetch_jwks(url: str) -> object:
    """GET the team's key set. https only, no redirects, bounded in time and size."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("certs url must be https")
    opener = urllib.request.build_opener(
        _NoRedirect, urllib.request.HTTPSHandler(context=ssl.create_default_context())
    )
    request = urllib.request.Request(
        url, headers={"User-Agent": "snaphouse-access-verify (github.com/doyled-it/snaphouse)"}
    )
    with opener.open(request, timeout=FETCH_TIMEOUT_S) as response:
        if response.status != 200:
            raise ValueError("bad status")
        raw = response.read(MAX_JWKS_BYTES + 1)
    if len(raw) > MAX_JWKS_BYTES:
        raise ValueError("key set too large")
    return json.loads(raw.decode("utf-8"))


# ---- tokens -------------------------------------------------------------------------


def _rs256_ok(n: int, e: int, signing_input: bytes, signature: bytes) -> bool:
    """RSASSA-PKCS1-v1_5 with SHA-256 (RFC 8017, 8.2.2) by comparing the whole encoded message."""
    k = (n.bit_length() + 7) // 8
    if len(signature) != k:
        return False
    s = int.from_bytes(signature, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    digest = hashlib.sha256(signing_input).digest()
    tail = _SHA256_PREFIX + digest
    expected = b"\x00\x01" + b"\xff" * (k - len(tail) - 3) + b"\x00" + tail
    return hmac.compare_digest(em, expected)


def _number(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise TokenError("time")
    return float(value)


class Verifier:
    def __init__(
        self,
        keys: KeyStore,
        issuer: str,
        audience: str,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._keys = keys
        self._issuer = issuer
        self._audience = audience
        self._clock = clock

    def verify(self, token) -> None:
        """Raise ``TokenError`` unless the token is valid."""
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_CHARS:
            raise TokenError("shape")
        if not token.isascii():
            raise TokenError("encoding")
        parts = token.split(".")
        if len(parts) != 3 or not all(parts):
            raise TokenError("shape")
        header = _json_object(_b64decode(parts[0]))
        if header.get("alg") != "RS256":
            raise TokenError("alg")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise TokenError("kid")
        key = self._keys.get(kid)
        if key is None:
            raise TokenError("unknown-key")
        signature = _b64decode(parts[2])
        if not _rs256_ok(key[0], key[1], f"{parts[0]}.{parts[1]}".encode("ascii"), signature):
            raise TokenError("signature")
        claims = _json_object(_b64decode(parts[1]))
        if claims.get("iss") != self._issuer:
            raise TokenError("iss")
        aud = claims.get("aud")
        auds = [aud] if isinstance(aud, str) else aud
        if not isinstance(auds, list) or not any(
            isinstance(a, str) and hmac.compare_digest(a.encode(), self._audience.encode())
            for a in auds
        ):
            raise TokenError("aud")
        now = self._clock()
        if "exp" not in claims or _number(claims["exp"]) < now - SKEW_S:
            raise TokenError("exp")
        if "nbf" in claims and _number(claims["nbf"]) > now + SKEW_S:
            raise TokenError("nbf")

    def check(self, token) -> bool:
        try:
            self.verify(token)
        except TokenError:
            return False
        except Exception:  # never let a surprise read as valid
            return False
        return True


# ---- the HTTP surface ---------------------------------------------------------------


def _header(headers, name: str) -> str:
    wanted = name.lower()
    for key in headers.keys():
        if key.lower() == wanted:
            return (headers[key] or "").strip()
    return ""


class AccessApp:
    """``handle(method, path, headers) -> (status, headers, body)``; no body is ever sent."""

    def __init__(self, verifier: Verifier) -> None:
        self._verifier = verifier

    def _member(self, headers) -> bool:
        token = _header(headers, JWT_HEADER)
        return bool(token) and self._verifier.check(token)

    def handle(self, method: str, path: str, headers) -> tuple[int, dict, bytes]:
        route = urllib.parse.urlsplit(path).path
        if route not in ("/verify", "/gate"):
            return 404, {}, b""
        if method != "GET":
            return 405, {"Allow": "GET"}, b""
        if route == "/verify":
            return 200, ({MEMBER_HEADER: "1"} if self._member(headers) else {}), b""
        if _header(headers, BASE_HEADER) == "home":
            return 204, {}, b""
        if self._member(headers):
            return 204, {MEMBER_HEADER: "1"}, b""
        return 403, {}, b""


class _Handler(BaseHTTPRequestHandler):
    app: AccessApp
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:  # noqa: N802
        status, head, body = self.app.handle("GET", self.path, self.headers)
        _log.info("access status=%d", status)
        self.send_response(status)
        for name, value in head.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_PUT = do_DELETE = do_HEAD = do_GET

    def log_message(self, *args) -> None:  # request lines are never logged
        pass


TEAM_DOMAIN_RE = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?\.cloudflareaccess\.com")
AUD_RE = re.compile(r"[0-9a-f]{64}")


def make_server(app: AccessApp, host: str, port: int) -> ThreadingHTTPServer:
    handler = type("Handler", (_Handler,), {"app": app})
    return ThreadingHTTPServer((host, port), handler)


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="The hub's Cloudflare Access token verifier.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--team-domain", required=True, help="e.g. example.cloudflareaccess.com")
    parser.add_argument("--aud", required=True, help="the Access application's AUD tag")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    # Defense in depth behind the apply-time preflight: never serve with a malformed team or
    # AUD. The message names the flag only, never the value.
    if not TEAM_DOMAIN_RE.fullmatch(args.team_domain):
        print("snaphouse-access: --team-domain is malformed", file=sys.stderr)
        return 2
    if not AUD_RE.fullmatch(args.aud):
        print("snaphouse-access: --aud is malformed", file=sys.stderr)
        return 2
    url = f"https://{args.team_domain}/cdn-cgi/access/certs"
    store = KeyStore(lambda: fetch_jwks(url))
    verifier = Verifier(store, issuer=f"https://{args.team_domain}", audience=args.aud)
    make_server(AccessApp(verifier), args.host, args.port).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
