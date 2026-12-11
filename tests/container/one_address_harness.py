#!/usr/bin/env python3
"""Helpers for the one-address container probe (tests/container/one_address.sh).

stdlib only. Two modes:

  echo      a stand-in for a service behind nginx: it answers every GET with the
            X-Snaphouse-Origin header value it received (or "none"), so the probe can read
            what nginx decided the origin was.
  verifier  the real AccessApp and Verifier from lib/snaphouse/accessverify.py, but with a
            key store fed by a throwaway test key instead of the team's published keys. It
            writes a few tokens into a directory first (good, signed by another key, expired),
            then serves on loopback. No production setting is changed to do this.
"""
from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64j(obj) -> str:
    return b64(json.dumps(obj, separators=(",", ":")).encode())


class TestKey:
    def __init__(self, directory: Path, kid: str) -> None:
        self.kid = kid
        self.path = directory / f"{kid}.pem"
        subprocess.run(["openssl", "genrsa", "-out", str(self.path), "2048"], check=True, capture_output=True)
        out = subprocess.run(
            ["openssl", "rsa", "-in", str(self.path), "-noout", "-modulus"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        self.n = int(out.split("=", 1)[1], 16)

    def jwk(self) -> dict:
        n = self.n.to_bytes((self.n.bit_length() + 7) // 8, "big")
        return {"kty": "RSA", "kid": self.kid, "alg": "RS256", "use": "sig", "n": b64(n), "e": b64(b"\x01\x00\x01")}

    def token(self, iss: str, aud: str, exp_in: int, kid: str | None = None) -> str:
        now = int(time.time())
        head = {"alg": "RS256", "kid": kid or self.kid, "typ": "JWT"}
        body = {"iss": iss, "aud": [aud], "iat": now - 5, "nbf": now - 5, "exp": now + exp_in}
        signing_input = f"{b64j(head)}.{b64j(body)}"
        sig = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", str(self.path)],
            input=signing_input.encode(), check=True, capture_output=True,
        ).stdout
        return f"{signing_input}.{b64(sig)}"


def serve_echo(port: int) -> None:
    class Echo(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = (self.headers.get("X-Snaphouse-Origin") or "none").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

        def log_message(self, *args) -> None:
            pass

    ThreadingHTTPServer(("127.0.0.1", port), Echo).serve_forever()


def serve_verifier(port: int, team: str, aud: str, tokens: Path) -> None:
    from snaphouse import accessverify as av

    iss = f"https://{team}"
    work = Path(tempfile.mkdtemp(prefix="access-keys-"))
    good, other = TestKey(work, "probe-good"), TestKey(work, "probe-other")
    tokens.mkdir(parents=True, exist_ok=True)
    (tokens / "good.jwt").write_text(good.token(iss, aud, 600))
    # Same kid as the trusted key but signed by a different key: a forged signature.
    (tokens / "forged.jwt").write_text(other.token(iss, aud, 600, kid=good.kid))
    (tokens / "expired.jwt").write_text(good.token(iss, aud, -3600))
    (tokens / "wrong-aud.jwt").write_text(good.token(iss, "not-this-app", 600))
    store = av.KeyStore(lambda: {"keys": [good.jwk()]})
    verifier = av.Verifier(store, issuer=iss, audience=aud)
    (tokens / "ready").write_text("1")
    av.make_server(av.AccessApp(verifier), "127.0.0.1", port).serve_forever()


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="mode", required=True)
    echo = sub.add_parser("echo")
    echo.add_argument("--port", type=int, required=True)
    ver = sub.add_parser("verifier")
    ver.add_argument("--port", type=int, required=True)
    ver.add_argument("--team", required=True)
    ver.add_argument("--aud", required=True)
    ver.add_argument("--tokens", type=Path, required=True)
    args = parser.parse_args()
    if args.mode == "echo":
        serve_echo(args.port)
    else:
        serve_verifier(args.port, args.team, args.aud, args.tokens)
    return 0


if __name__ == "__main__":
    sys.exit(main())
