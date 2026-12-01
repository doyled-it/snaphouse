"""A small, listen-only MQTT 3.1.1 client over TLS, stdlib only.

It exists for one job: subscribe to a printer's report topic and read what it
publishes. It is built so that it cannot do anything else.

* **No PUBLISH.** There is no function that builds a PUBLISH packet, and
  :func:`encode_packet` refuses packet type 3 (and every type outside
  :data:`ALLOWED_OUT`). The only packets this module ever writes are CONNECT,
  SUBSCRIBE (QoS 0, exactly one topic), PINGREQ, DISCONNECT and PUBACK (the answer to
  a QoS 1 message from the broker).
* **Capped parser.** A packet body is at most :data:`MAX_REMAINING` (256 KB), a topic
  at most :data:`MAX_TOPIC` (256 bytes) and a variable length integer at most four
  bytes. The length is checked as soon as its bytes arrive, before any body is
  buffered. A packet type the client does not expect (anything but CONNACK, PUBLISH,
  SUBACK, PINGRESP), a QoS 2 message, a bad flag or a malformed length raises
  :class:`MqttError` and closes the connection. Nothing else is ever raised by the
  parser.
* **Deadlines.** A total deadline covers DNS, connect, TLS, CONNACK and SUBACK;
  every read has a timeout; a broker silent for longer than the silence limit is
  dropped.

Error messages are fixed sentences. They never carry the host, user name, password,
topic or payload.

TLS: the printer's certificate is self-signed, so the chain is not verified here.
The caller pins the leaf certificate instead (:func:`peer_fingerprint`) and must
check it before :meth:`Session.start` sends the access code.
"""

from __future__ import annotations

import hashlib
import ipaddress
import random
import socket
import ssl
import struct
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

MAX_REMAINING = 256 * 1024
MAX_TOPIC = 256
MAX_LENGTH_BYTES = 4

CONNECT, CONNACK, PUBLISH, PUBACK, SUBSCRIBE, SUBACK, PINGREQ, PINGRESP, DISCONNECT = (
    1, 2, 3, 4, 8, 9, 12, 13, 14)
#: The only packet types this client writes. PUBLISH (3) is deliberately absent.
ALLOWED_OUT = frozenset({CONNECT, PUBACK, SUBSCRIBE, PINGREQ, DISCONNECT})
#: The only packet types this client accepts from the broker.
ALLOWED_IN = frozenset({CONNACK, PUBLISH, SUBACK, PINGRESP})

KEEPALIVE_S = 60
PING_EVERY_S = 30.0
SILENCE_LIMIT_S = 90.0
MAX_PENDING = 64
BACKOFF_MIN = 5.0
BACKOFF_MAX = 300.0


class MqttError(Exception):
    """Every failure of this module. The message is a fixed sentence, never data."""


# --------------------------------------------------------------------------- #
# Encoding (five packet types, no PUBLISH)
# --------------------------------------------------------------------------- #


def _var_int(n: int) -> bytes:
    if not 0 <= n <= MAX_REMAINING:
        raise MqttError("packet too large")
    out = bytearray()
    while True:
        digit, n = n % 128, n // 128
        out.append(digit | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _utf8(text: str) -> bytes:
    raw = text.encode("utf-8")
    if len(raw) > 0xFFFF:
        raise MqttError("text too long")
    return struct.pack("!H", len(raw)) + raw


def encode_packet(ptype: int, flags: int, body: bytes) -> bytes:
    """Frame a packet. Only the five allowed outgoing types are accepted."""
    if ptype not in ALLOWED_OUT:
        raise MqttError("this client does not write that packet type")
    return bytes([(ptype << 4) | (flags & 0x0F)]) + _var_int(len(body)) + body


def build_connect(client_id: str, username: str, password: str, keepalive: int = KEEPALIVE_S) -> bytes:
    """CONNECT with a user name, a password and a clean session."""
    body = (b"\x00\x04MQTT\x04" + bytes([0xC2]) + struct.pack("!H", keepalive)
            + _utf8(client_id) + _utf8(username) + _utf8(password))
    return encode_packet(CONNECT, 0, body)


def build_subscribe(packet_id: int, topic: str) -> bytes:
    """SUBSCRIBE to exactly one concrete topic at QoS 0 (no wildcards)."""
    raw = topic.encode("utf-8") if isinstance(topic, str) else b""
    if not raw or len(raw) > MAX_TOPIC or b"+" in raw or b"#" in raw or b"\x00" in raw:
        raise MqttError("bad topic")
    if not 1 <= packet_id <= 0xFFFF:
        raise MqttError("bad packet id")
    return encode_packet(SUBSCRIBE, 0x02, struct.pack("!H", packet_id) + _utf8(topic) + b"\x00")


def build_pingreq() -> bytes:
    return encode_packet(PINGREQ, 0, b"")


def build_disconnect() -> bytes:
    return encode_packet(DISCONNECT, 0, b"")


def build_puback(packet_id: int) -> bytes:
    return encode_packet(PUBACK, 0, struct.pack("!H", packet_id & 0xFFFF))


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Connack:
    session_present: bool
    code: int


@dataclass(frozen=True)
class Suback:
    packet_id: int
    codes: Tuple[int, ...]


@dataclass(frozen=True)
class Pingresp:
    pass


@dataclass(frozen=True)
class Publish:
    topic: str
    payload: bytes = field(repr=False)
    qos: int
    packet_id: Optional[int]


class Parser:
    """Incremental parser for what a broker sends. Raises only :class:`MqttError`."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self._failed = False

    def feed(self, data: bytes) -> List[object]:
        if self._failed:
            raise MqttError("bad packet")
        self._buf += data
        out: List[object] = []
        try:
            pos = 0
            while True:
                parsed = self._next(pos)
                if parsed is None:
                    break
                packet, pos = parsed
                out.append(packet)
            del self._buf[:pos]
        except MqttError:
            self._failed = True
            raise
        return out

    def _next(self, pos: int) -> Optional[Tuple[object, int]]:
        buf = self._buf
        if len(buf) - pos < 2:
            if len(buf) - pos == 1:
                self._check_first(buf[pos])
            return None
        first = buf[pos]
        self._check_first(first)
        length, used = 0, 0
        for i in range(MAX_LENGTH_BYTES):
            idx = pos + 1 + i
            if idx >= len(buf):
                return None
            byte = buf[idx]
            length += (byte & 0x7F) << (7 * i)
            used = i + 1
            if not byte & 0x80:
                break
        else:
            raise MqttError("bad packet length")
        if length > MAX_REMAINING:
            raise MqttError("packet too large")
        start = pos + 1 + used
        end = start + length
        if len(buf) < end:
            return None
        return self._decode(first >> 4, first & 0x0F, bytes(buf[start:end])), end

    @staticmethod
    def _check_first(first: int) -> None:
        if (first >> 4) not in ALLOWED_IN:
            raise MqttError("unexpected packet type")

    @staticmethod
    def _decode(ptype: int, flags: int, body: bytes) -> object:
        if ptype == PUBLISH:
            return _decode_publish(flags, body)
        if flags != 0:
            raise MqttError("bad packet flags")
        if ptype == CONNACK:
            if len(body) != 2 or body[0] & 0xFE or body[1] > 5:
                raise MqttError("bad connack")
            return Connack(bool(body[0] & 1), body[1])
        if ptype == SUBACK:
            if len(body) < 3 or any(c not in (0, 1, 2, 0x80) for c in body[2:]):
                raise MqttError("bad suback")
            return Suback(struct.unpack("!H", body[:2])[0], tuple(body[2:]))
        if ptype == PINGRESP:
            if body:
                raise MqttError("bad pingresp")
            return Pingresp()
        raise MqttError("unexpected packet type")  # pragma: no cover


def _decode_publish(flags: int, body: bytes) -> Publish:
    qos = (flags >> 1) & 3
    if qos not in (0, 1):
        raise MqttError("unsupported qos")
    if len(body) < 2:
        raise MqttError("bad publish")
    tlen = struct.unpack("!H", body[:2])[0]
    if tlen == 0 or tlen > MAX_TOPIC or 2 + tlen > len(body):
        raise MqttError("bad topic length")
    try:
        topic = body[2:2 + tlen].decode("utf-8")
    except UnicodeDecodeError:
        raise MqttError("bad topic") from None
    if "\x00" in topic:
        raise MqttError("bad topic")
    rest = body[2 + tlen:]
    packet_id: Optional[int] = None
    if qos:
        if len(rest) < 2:
            raise MqttError("bad publish")
        packet_id = struct.unpack("!H", rest[:2])[0]
        if packet_id == 0:
            raise MqttError("bad publish")
        rest = rest[2:]
    return Publish(topic, rest, qos, packet_id)


# --------------------------------------------------------------------------- #
# Backoff
# --------------------------------------------------------------------------- #


class Backoff:
    """Reconnect delays that double from 5 s to 5 min, with jitter, always in bounds."""

    def __init__(self, rng: Callable[[], float] = random.random) -> None:
        self._rng = rng
        self._n = 0

    def next(self) -> float:
        base = min(BACKOFF_MAX, BACKOFF_MIN * (2 ** self._n))
        self._n = min(self._n + 1, 16)
        return max(BACKOFF_MIN, min(BACKOFF_MAX, base * (0.8 + 0.4 * self._rng())))

    def reset(self) -> None:
        self._n = 0


# --------------------------------------------------------------------------- #
# Connection
# --------------------------------------------------------------------------- #


def _resolve(host: str, port: int, remaining: float) -> List[str]:
    try:
        return [str(ipaddress.ip_address(host))]
    except ValueError:
        pass
    result: List[str] = []

    def work() -> None:
        try:
            for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
                if info[0] in (socket.AF_INET, socket.AF_INET6):
                    result.append(info[4][0])
        except OSError:
            pass

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(max(remaining, 0.0))
    return list(result)


def open_tls(
    host: str,
    port: int,
    *,
    deadline: float,
    allow_address: Optional[Callable[[str], bool]] = None,
    context: Optional[ssl.SSLContext] = None,
    clock: Callable[[], float] = time.monotonic,
) -> ssl.SSLSocket:
    """TCP connect and TLS handshake, within ``deadline`` (a ``clock`` time).

    ``allow_address`` is asked about every resolved address before any connection;
    a name that resolves only to refused addresses never connects. The certificate
    chain is not verified (the printer's is self-signed); pin the leaf with
    :func:`peer_fingerprint`.
    """
    remaining = deadline - clock()
    if remaining <= 0:
        raise MqttError("connect timed out")
    addresses = _resolve(host, port, remaining)
    if not addresses:
        raise MqttError("could not resolve the printer")
    if allow_address is not None:
        addresses = [a for a in addresses if allow_address(a)]
        if not addresses:
            raise MqttError("the printer address is not allowed")
    if context is None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        context.minimum_version = ssl.TLSVersion.TLSv1_2
    last = "could not connect"
    for address in addresses:
        remaining = deadline - clock()
        if remaining <= 0:
            raise MqttError("connect timed out")
        raw: Optional[socket.socket] = None
        try:
            raw = socket.create_connection((address, port), timeout=remaining)
            raw.settimeout(max(deadline - clock(), 0.05))
            return context.wrap_socket(raw, server_hostname=None)
        except socket.timeout:
            last = "connect timed out"
        except (OSError, ssl.SSLError):
            last = "could not connect"
        if raw is not None:
            try:
                raw.close()
            except OSError:
                pass
    raise MqttError(last)


def peer_fingerprint(sock: ssl.SSLSocket) -> str:
    """SHA-256 (lowercase hex) of the peer's leaf certificate."""
    der = sock.getpeercert(binary_form=True)
    if not der:
        raise MqttError("no certificate")
    return hashlib.sha256(der).hexdigest()


class Session:
    """One connection: CONNECT, SUBSCRIBE, then read messages."""

    def __init__(
        self,
        sock: ssl.SSLSocket,
        *,
        ping_every: float = PING_EVERY_S,
        silence_limit: float = SILENCE_LIMIT_S,
        clock: Callable[[], float] = time.monotonic,
        on_alive: Optional[Callable[[], None]] = None,
    ) -> None:
        self._sock = sock
        self._on_alive = on_alive
        self._alive_enabled = False  # set once the subscription is confirmed: a refused login is no proof of life
        self._parser = Parser()
        self._ping_every = ping_every
        self._silence_limit = silence_limit
        self._clock = clock
        self._pending: List[Publish] = []
        self._last_rx = clock()
        self._last_ping = self._last_rx
        self.closed = False

    # -- plumbing -------------------------------------------------------- #

    def _send(self, data: bytes) -> None:
        try:
            self._sock.sendall(data)
        except (OSError, ssl.SSLError):
            self.close(quiet=True)
            raise MqttError("send failed") from None

    def _recv(self, timeout: float) -> List[object]:
        if self.closed:
            raise MqttError("connection closed")
        try:
            self._sock.settimeout(max(timeout, 0.01))
            data = self._sock.recv(65536)
        except socket.timeout:
            return []
        except (OSError, ssl.SSLError):
            self.close(quiet=True)
            raise MqttError("receive failed") from None
        if not data:
            self.close(quiet=True)
            raise MqttError("connection closed by the printer")
        try:
            packets = self._parser.feed(data)
        except MqttError:
            self.close(quiet=True)
            raise
        if packets:
            # Only a completed packet proves the printer is there: a peer that trickles
            # the bytes of a packet that never finishes must not keep the link "alive".
            self._last_rx = self._clock()
            if self._on_alive is not None and self._alive_enabled:
                self._on_alive()
        return packets

    def _hold(self, message: "Publish") -> None:
        self._pending.append(message)
        if len(self._pending) > MAX_PENDING:
            del self._pending[0]

    def _expect(self, kind: type, deadline: float):
        while True:
            remaining = deadline - self._clock()
            if remaining <= 0:
                self.close(quiet=True)
                raise MqttError("timed out waiting for the printer")
            for packet in self._recv(remaining):
                if isinstance(packet, kind):
                    return packet
                if isinstance(packet, Publish):
                    self._hold(packet)

    # -- public ---------------------------------------------------------- #

    def start(self, *, client_id: str, username: str, password: str, topic: str, deadline: float) -> None:
        """CONNECT and SUBSCRIBE, waiting for CONNACK and SUBACK within ``deadline``."""
        self._send(build_connect(client_id, username, password))
        ack = self._expect(Connack, deadline)
        if ack.code != 0:
            self.close(quiet=True)
            if ack.code in (4, 5):  # bad user name or password, not authorised
                raise MqttError("the printer refused the connection (check the access code)")
            raise MqttError("the printer refused the connection")
        self._send(build_subscribe(1, topic))
        sub = self._expect(Suback, deadline)
        if sub.packet_id != 1 or not sub.codes or sub.codes[0] == 0x80:
            self.close(quiet=True)
            raise MqttError("the printer refused the subscription")
        self._last_rx = self._clock()
        self._last_ping = self._last_rx
        self._alive_enabled = True
        if self._on_alive is not None:
            self._on_alive()  # the confirmed subscription is the first proof of life

    def next_message(self, timeout: float) -> Optional[Publish]:
        """The next message within ``timeout`` seconds, or None. Keeps the link alive."""
        end = self._clock() + timeout
        while True:
            if self._pending:
                return self._take(self._pending.pop(0))
            now = self._clock()
            if now - self._last_rx > self._silence_limit:
                self.close(quiet=True)
                raise MqttError("the printer went silent")
            if now - self._last_ping >= self._ping_every:
                self._send(build_pingreq())
                self._last_ping = now
            remaining = end - now
            if remaining <= 0:
                return None
            for packet in self._recv(min(remaining, 1.0)):
                if isinstance(packet, Publish):
                    self._hold(packet)
                elif isinstance(packet, (Pingresp, Suback)):
                    continue
                else:
                    self.close(quiet=True)
                    raise MqttError("unexpected packet")

    def _take(self, message: Publish) -> Publish:
        if message.qos == 1 and message.packet_id is not None:
            self._send(build_puback(message.packet_id))
        return message

    def close(self, quiet: bool = False) -> None:
        if self.closed:
            return
        self.closed = True
        if not quiet:
            try:
                self._sock.sendall(build_disconnect())
            except (OSError, ssl.SSLError):
                pass
        try:
            self._sock.close()
        except OSError:
            pass
