"""A fake MQTT 3.1.1 broker over TLS for the printer reader tests.

It records every byte the client sends and splits them into packets, so a test can
assert that nothing but CONNECT, SUBSCRIBE, PINGREQ, DISCONNECT and PUBACK ever
arrives. Certificates are throwaway and made with the ``openssl`` binary; a test
that needs one skips when it is missing. Every value here is invented.
"""

from __future__ import annotations

import shutil
import socket
import ssl
import struct
import subprocess
import threading
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import pytest

needs_openssl = pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl is not installed")


def make_cert(directory: Path, name: str) -> Tuple[Path, Path]:
    """A self-signed certificate and key (invented subject), returned as (cert, key)."""
    cert, key = directory / f"{name}.crt", directory / f"{name}.key"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
         "-out", str(cert), "-days", "2", "-subj", f"/CN={name}.invalid"],
        check=True, capture_output=True,
    )
    return cert, key


def var_int(n: int) -> bytes:
    out = bytearray()
    while True:
        digit, n = n % 128, n // 128
        out.append(digit | (0x80 if n else 0))
        if not n:
            return bytes(out)


def publish_packet(topic: str, payload: bytes, qos: int = 0, packet_id: int = 1) -> bytes:
    body = struct.pack("!H", len(topic.encode())) + topic.encode()
    if qos:
        body += struct.pack("!H", packet_id)
    body += payload
    return bytes([0x30 | (qos << 1)]) + var_int(len(body)) + body


def split_client_packets(data: bytes) -> List[Tuple[int, int, bytes]]:
    """(type, flags, body) for each packet in what the client wrote."""
    out, i = [], 0
    while i < len(data):
        first = data[i]
        i += 1
        mult, length = 1, 0
        while True:
            b = data[i]
            i += 1
            length += (b & 0x7F) * mult
            if not b & 0x80:
                break
            mult *= 128
        out.append((first >> 4, first & 0x0F, data[i:i + length]))
        i += length
    return out


class FakeBroker:
    """Accepts TLS clients one at a time and plays a fixed script."""

    def __init__(self, certfile: Path, keyfile: Path, *, messages: Sequence[bytes] = (),
                 connack_code: int = 0, suback_code: int = 0, hold_s: float = 2.0,
                 garbage_after_suback: bytes = b"") -> None:
        self._ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._ctx.load_cert_chain(str(certfile), str(keyfile))
        self._listener = socket.socket()
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(4)
        self._listener.settimeout(0.2)
        self.port = self._listener.getsockname()[1]
        self.messages = list(messages)
        self.connack_code = connack_code
        self.suback_code = suback_code
        self.hold_s = hold_s
        self.garbage = garbage_after_suback
        self.received = bytearray()
        self.connections = 0
        self.tls_failures = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "FakeBroker":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        self._listener.close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    def packets(self) -> List[Tuple[int, int, bytes]]:
        return split_client_packets(bytes(self.received))

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                raw, _ = self._listener.accept()
            except (socket.timeout, OSError):
                continue
            self.connections += 1
            try:
                conn = self._ctx.wrap_socket(raw, server_side=True)
            except (ssl.SSLError, OSError):
                self.tls_failures += 1
                raw.close()
                continue
            try:
                self._serve(conn)
            except (OSError, ssl.SSLError):
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def _read_packet(self, conn) -> Optional[bytes]:
        head = conn.recv(1)
        if not head:
            return None
        raw = bytearray(head)
        mult, length = 1, 0
        while True:
            b = conn.recv(1)
            if not b:
                return None
            raw += b
            length += (b[0] & 0x7F) * mult
            if not b[0] & 0x80:
                break
            mult *= 128
        while length:
            chunk = conn.recv(length)
            if not chunk:
                return None
            raw += chunk
            length -= len(chunk)
        self.received += raw
        return bytes(raw)

    def _read_with_retry(self, conn) -> Optional[bytes]:
        for _ in range(100):
            try:
                return self._read_packet(conn)
            except socket.timeout:
                if self._stop.is_set():
                    return None
        return None

    def _serve(self, conn) -> None:
        conn.settimeout(0.2)
        if self._read_with_retry(conn) is None:
            return
        conn.sendall(bytes([0x20, 0x02, 0x00, self.connack_code]))
        if self.connack_code:
            return
        sub = self._read_with_retry(conn)
        if sub is None:
            return
        packet_id = sub[2:4] if (sub[0] >> 4) == 8 else b"\x00\x01"
        conn.sendall(bytes([0x90, 0x03]) + packet_id + bytes([self.suback_code]))
        if self.garbage:
            conn.sendall(self.garbage)
        for message in self.messages:
            conn.sendall(message)
        end = threading.Event()
        timer = threading.Timer(self.hold_s, end.set)
        timer.daemon = True
        timer.start()
        try:
            while not end.is_set() and not self._stop.is_set():
                try:
                    packet = self._read_packet(conn)
                except socket.timeout:
                    continue
                if packet is None:
                    break
                if packet[0] >> 4 == 12:
                    conn.sendall(bytes([0xD0, 0x00]))
        finally:
            timer.cancel()
