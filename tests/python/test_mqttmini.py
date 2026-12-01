"""The stdlib MQTT 3.1.1 client: packet builders, the capped parser, a fuzz pass and
a session against a fake TLS broker that records every byte the client sends.

The security point of this module is that it can only listen. There is no builder
for a PUBLISH packet, the encoder refuses packet type 3, and a broker that records
the client's bytes sees only the five allowed packet types. All values are invented.
"""

from __future__ import annotations

import random
import struct
import time

import pytest

from mqtt_fakes import FakeBroker, make_cert, needs_openssl, publish_packet, var_int
from snaphouse import mqttmini as m

TOPIC = "device/0AAAAAAAAAAAAAA/report"
SECRET = "CANARY-ACCESS-CODE"


# --------------------------------------------------------------------------- #
# Builders: only the five allowed packets exist
# --------------------------------------------------------------------------- #


def test_module_has_no_publish_builder():
    names = [n for n in dir(m) if n.lower().startswith(("build", "encode", "make"))]
    assert not [n for n in names if "publish" in n.lower()]
    assert not hasattr(m, "build_publish")


@pytest.mark.parametrize("ptype", [0, 2, 3, 5, 6, 7, 9, 10, 11, 13, 15, 16, -1])
def test_encoder_rejects_every_type_but_the_allowed_five(ptype):
    with pytest.raises(m.MqttError):
        m.encode_packet(ptype, 0, b"")


def test_allowed_outgoing_types():
    assert m.ALLOWED_OUT == frozenset({1, 4, 8, 12, 14})


def test_connect_packet_shape():
    pkt = m.build_connect("cid", "bblp", SECRET, keepalive=60)
    assert pkt[0] == 0x10
    body = pkt[2:]
    assert body[:10] == b"\x00\x04MQTT\x04\xc2\x00\x3c"  # username+password+clean session, 60 s
    assert b"bblp" in body and SECRET.encode() in body


def test_subscribe_packet_is_qos0_one_topic():
    pkt = m.build_subscribe(7, TOPIC)
    assert pkt[0] == 0x82
    body = pkt[2:]
    assert body[:2] == b"\x00\x07"
    assert body[2:4] == struct.pack("!H", len(TOPIC))
    assert body[4:4 + len(TOPIC)] == TOPIC.encode()
    assert body[-1] == 0


def test_small_packets():
    assert m.build_pingreq() == b"\xc0\x00"
    assert m.build_disconnect() == b"\xe0\x00"
    assert m.build_puback(0x0102) == b"\x40\x02\x01\x02"


def test_subscribe_refuses_a_bad_topic():
    with pytest.raises(m.MqttError):
        m.build_subscribe(1, "")
    with pytest.raises(m.MqttError):
        m.build_subscribe(1, "a" * (m.MAX_TOPIC + 1))
    with pytest.raises(m.MqttError):
        m.build_subscribe(1, "device/+/report")


# --------------------------------------------------------------------------- #
# Parser
# --------------------------------------------------------------------------- #


def feed_all(data: bytes, chunk: int = 0):
    parser = m.Parser()
    if not chunk:
        return parser.feed(data)
    out = []
    for i in range(0, len(data), chunk):
        out.extend(parser.feed(data[i:i + chunk]))
    return out


def test_parses_connack_suback_pingresp():
    got = feed_all(b"\x20\x02\x00\x00" + b"\x90\x03\x00\x01\x00" + b"\xd0\x00")
    assert got[0] == m.Connack(session_present=False, code=0)
    assert got[1] == m.Suback(packet_id=1, codes=(0,))
    assert got[2] == m.Pingresp()


def test_parses_publish_qos0_and_qos1_byte_by_byte():
    pkt0 = publish_packet(TOPIC, b'{"a":1}')
    pkt1 = publish_packet(TOPIC, b'{"b":2}', qos=1, packet_id=9)
    got = feed_all(pkt0 + pkt1, chunk=1)
    assert got == [m.Publish(TOPIC, b'{"a":1}', 0, None), m.Publish(TOPIC, b'{"b":2}', 1, 9)]


def test_qos2_publish_is_refused():
    with pytest.raises(m.MqttError):
        feed_all(publish_packet(TOPIC, b"x", qos=2, packet_id=1))


def test_qos3_publish_is_refused():
    with pytest.raises(m.MqttError):
        feed_all(b"\x36\x05\x00\x01a\x00\x01")


def test_unknown_and_unexpected_types_are_refused():
    for first in (0x00, 0x10, 0x40, 0x50, 0x60, 0x70, 0x80, 0xA0, 0xB0, 0xC0, 0xE0, 0xF0):
        with pytest.raises(m.MqttError):
            feed_all(bytes([first, 0x00]))


def test_malformed_variable_length_integer_is_refused():
    with pytest.raises(m.MqttError):
        feed_all(b"\x30\xff\xff\xff\xff\x01")


def test_remaining_length_over_the_cap_is_refused_before_buffering():
    parser = m.Parser()
    over = m.MAX_REMAINING + 1
    with pytest.raises(m.MqttError):
        parser.feed(b"\x30" + var_int(over))
    assert len(parser._buf) <= 8  # nothing was allocated for the body


def test_remaining_length_at_the_cap_is_accepted_when_complete():
    topic = "t"
    payload = b"x" * (m.MAX_REMAINING - 3)
    got = feed_all(publish_packet(topic, payload))
    assert len(got) == 1 and len(got[0].payload) == len(payload)


def test_topic_over_the_cap_is_refused():
    body = struct.pack("!H", m.MAX_TOPIC + 1) + b"a" * (m.MAX_TOPIC + 1)
    with pytest.raises(m.MqttError):
        feed_all(bytes([0x30]) + var_int(len(body)) + body)


def test_topic_longer_than_packet_is_refused():
    with pytest.raises(m.MqttError):
        feed_all(b"\x30\x04\x00\x20ab")


def test_bad_flags_and_lengths_are_refused():
    for pkt in (b"\x21\x02\x00\x00", b"\x20\x03\x00\x00\x00", b"\xd1\x00", b"\xd0\x01\x00",
                b"\x90\x02\x00\x01", b"\x20\x02\x00\x09"):
        with pytest.raises(m.MqttError):
            feed_all(pkt)


def test_a_failed_parser_stays_failed():
    parser = m.Parser()
    with pytest.raises(m.MqttError):
        parser.feed(b"\x00\x00")
    with pytest.raises(m.MqttError):
        parser.feed(b"\xd0\x00")


def test_non_utf8_topic_is_refused():
    body = b"\x00\x02\xff\xfe"
    with pytest.raises(m.MqttError):
        feed_all(bytes([0x30]) + var_int(len(body)) + body)


def test_fuzz_random_bytes_raise_only_the_module_error():
    rng = random.Random(1234)
    for _ in range(3000):
        data = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 80)))
        parser = m.Parser()
        try:
            parser.feed(data)
        except m.MqttError:
            pass
        assert len(parser._buf) <= m.MAX_REMAINING + 8


def test_fuzz_truncated_and_mutated_real_packets():
    rng = random.Random(99)
    seeds = [
        b"\x20\x02\x00\x00", b"\x90\x03\x00\x01\x00", b"\xd0\x00",
        publish_packet(TOPIC, b'{"print":{"gcode_state":"RUNNING"}}'),
        publish_packet(TOPIC, b"{}", qos=1, packet_id=3),
    ]
    for _ in range(4000):
        data = bytearray(rng.choice(seeds))
        if rng.random() < 0.5:
            data = data[:rng.randrange(len(data) + 1)]
        for _ in range(rng.randrange(0, 4)):
            if data:
                data[rng.randrange(len(data))] = rng.randrange(256)
        parser = m.Parser()
        try:
            parser.feed(bytes(data))
        except m.MqttError:
            pass
        assert len(parser._buf) <= m.MAX_REMAINING + 8


def test_fuzz_does_not_loop_on_zero_bytes_and_ff():
    for blob in (b"\x00" * 5000, b"\xff" * 5000, b"\x30\x00" * 2000):
        parser = m.Parser()
        start = time.monotonic()
        try:
            parser.feed(blob)
        except m.MqttError:
            pass
        assert time.monotonic() - start < 2


# --------------------------------------------------------------------------- #
# Backoff
# --------------------------------------------------------------------------- #


def test_backoff_is_bounded_and_jittered():
    rng = random.Random(5)
    b = m.Backoff(rng=rng.random)
    waits = [b.next() for _ in range(12)]
    assert all(m.BACKOFF_MIN <= w <= m.BACKOFF_MAX for w in waits)
    assert waits[0] < 7 and waits[-1] > 250
    assert waits[-1] <= 300 and waits[-2] <= 300
    b.reset()
    assert b.next() < 7


def test_backoff_jitter_differs():
    values = {m.Backoff(rng=random.Random(i).random).next() for i in range(10)}
    assert len(values) > 1


# --------------------------------------------------------------------------- #
# Session against a fake TLS broker
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def certs(tmp_path_factory):
    import shutil
    if shutil.which("openssl") is None:
        pytest.skip("openssl is not installed")
    d = tmp_path_factory.mktemp("certs")
    return {"a": make_cert(d, "printer-a"), "b": make_cert(d, "printer-b")}


def connect(broker, *, deadline_s=10.0):
    deadline = time.monotonic() + deadline_s
    sock = m.open_tls("127.0.0.1", broker.port, deadline=deadline)
    return sock, deadline


@needs_openssl
def test_session_subscribes_and_reads_messages_and_only_sends_allowed_packets(certs):
    cert, key = certs["a"]
    msgs = [publish_packet(TOPIC, b'{"print":{"mc_percent":5}}'),
            publish_packet(TOPIC, b'{"print":{"mc_percent":6}}', qos=1, packet_id=4)]
    with FakeBroker(*certs["a"], messages=msgs, hold_s=1.0) as broker:
        sock, deadline = connect(broker)
        session = m.Session(sock)
        session.start(client_id="snaphouse-test", username="bblp", password=SECRET,
                      topic=TOPIC, deadline=deadline)
        first = session.next_message(2.0)
        second = session.next_message(2.0)
        assert first.payload == b'{"print":{"mc_percent":5}}'
        assert second.qos == 1
        session.close()
        time.sleep(0.3)
        types = [t for t, _, _ in broker.packets()]
    assert types[0] == 1 and types[1] == 8
    assert set(types) <= {1, 8, 12, 14, 4}
    assert 4 in types  # the QoS 1 message was acknowledged
    assert types[-1] == 14
    assert 3 not in types


@needs_openssl
def test_session_sends_pingreq_when_idle(certs):
    with FakeBroker(*certs["a"], hold_s=1.5) as broker:
        sock, deadline = connect(broker)
        session = m.Session(sock, ping_every=0.2)
        session.start(client_id="c", username="bblp", password=SECRET, topic=TOPIC, deadline=deadline)
        end = time.monotonic() + 0.8
        while time.monotonic() < end:
            assert session.next_message(0.1) is None
        session.close()
        types = [t for t, _, _ in broker.packets()]
    assert types.count(12) >= 2


@needs_openssl
def test_connack_refusal_raises_without_the_secret_in_the_message(certs):
    with FakeBroker(*certs["a"], connack_code=5, hold_s=0.5) as broker:
        sock, deadline = connect(broker)
        session = m.Session(sock)
        with pytest.raises(m.MqttError) as err:
            session.start(client_id="c", username="bblp", password=SECRET, topic=TOPIC, deadline=deadline)
        assert SECRET not in str(err.value) and "bblp" not in str(err.value)
        assert "refused" in str(err.value)


@needs_openssl
def test_suback_failure_raises(certs):
    with FakeBroker(*certs["a"], suback_code=0x80, hold_s=0.5) as broker:
        sock, deadline = connect(broker)
        session = m.Session(sock)
        with pytest.raises(m.MqttError):
            session.start(client_id="c", username="bblp", password=SECRET, topic=TOPIC, deadline=deadline)


@needs_openssl
def test_unknown_packet_from_the_broker_closes_the_session(certs):
    with FakeBroker(*certs["a"], garbage_after_suback=b"\xf0\x00", hold_s=0.5) as broker:
        sock, deadline = connect(broker)
        session = m.Session(sock)
        session.start(client_id="c", username="bblp", password=SECRET, topic=TOPIC, deadline=deadline)
        with pytest.raises(m.MqttError):
            session.next_message(1.0)
        assert session.closed


@needs_openssl
def test_connect_deadline_applies_when_the_broker_is_silent(certs):
    import socket as pysocket
    silent = pysocket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen(1)
    port = silent.getsockname()[1]
    start = time.monotonic()
    with pytest.raises(m.MqttError):
        sock = m.open_tls("127.0.0.1", port, deadline=time.monotonic() + 0.6)
        m.Session(sock).start(client_id="c", username="bblp", password=SECRET, topic=TOPIC,
                              deadline=time.monotonic() + 0.6)
    assert time.monotonic() - start < 3
    silent.close()


@needs_openssl
def test_address_filter_refuses_before_connecting(certs):
    with FakeBroker(*certs["a"]) as broker:
        with pytest.raises(m.MqttError):
            m.open_tls("127.0.0.1", broker.port, deadline=time.monotonic() + 3,
                       allow_address=lambda ip: False)
        assert broker.connections == 0


@needs_openssl
def test_fingerprint_matches_the_certificate(certs):
    import hashlib
    import ssl
    cert, _ = certs["a"]
    der = ssl.PEM_cert_to_DER_cert(cert.read_text())
    with FakeBroker(*certs["a"], hold_s=0.3) as broker:
        sock, _ = connect(broker)
        assert m.peer_fingerprint(sock) == hashlib.sha256(der).hexdigest()
        sock.close()


@needs_openssl
def test_idle_broker_is_noticed_after_the_silence_limit(certs):
    with FakeBroker(*certs["a"], hold_s=2.0) as broker:
        sock, deadline = connect(broker)
        t = [0.0]
        session = m.Session(sock, ping_every=100, silence_limit=0.3, clock=lambda: t[0])
        session.start(client_id="c", username="bblp", password=SECRET, topic=TOPIC, deadline=deadline)
        t[0] = 5.0
        with pytest.raises(m.MqttError):
            session.next_message(0.1)


# --------------------------------------------------------------------------- #
# liveness counts completed packets; the pending queue is capped
# --------------------------------------------------------------------------- #


class FakeSock:
    def __init__(self, chunks, on_timeout=None):
        self.chunks = list(chunks)
        self.sent = []
        self.on_timeout = on_timeout

    def settimeout(self, t):
        pass

    def recv(self, n):
        if not self.chunks:
            if self.on_timeout:
                self.on_timeout()  # lets a fake clock move on, as real time would
            raise __import__("socket").timeout()
        return self.chunks.pop(0)

    def sendall(self, data):
        self.sent.append(data)

    def close(self):
        pass


def test_trickled_bytes_of_an_unfinished_packet_do_not_count_as_alive():
    t = [0.0]
    sock = FakeSock([b"\x30\xff\xff\x0f", b"x"])  # a header promising a large packet, then a trickle
    session = m.Session(sock, ping_every=1000, silence_limit=50, clock=lambda: t[0])
    t[0] = 10.0
    session.next_message(0.0)
    session.next_message(0.0)
    assert session._last_rx == 0.0
    t[0] = 60.0
    with pytest.raises(m.MqttError):
        session.next_message(0.0)


def test_a_completed_packet_calls_on_alive_and_refreshes_liveness():
    t = [0.0]
    beats = []
    sock = FakeSock([b"\xd0\x00"], on_timeout=lambda: t.__setitem__(0, t[0] + 1.0))
    session = m.Session(sock, ping_every=1000, silence_limit=50, clock=lambda: t[0], on_alive=lambda: beats.append(1))
    session._alive_enabled = True  # as after a confirmed subscription
    t[0] = 40.0
    assert session.next_message(0.5) is None
    assert beats == [1] and session._last_rx == 40.0


def test_pending_messages_are_capped_dropping_the_oldest():
    sock = FakeSock([b"".join(publish_packet(TOPIC, str(i).encode()) for i in range(200))])
    session = m.Session(sock)
    first = session.next_message(0.5)
    assert len(session._pending) <= m.MAX_PENDING
    assert int(first.payload) >= 200 - m.MAX_PENDING - 1  # the oldest were dropped


@needs_openssl
def test_a_refused_connack_never_calls_on_alive_and_names_the_access_code(certs):
    beats = []
    with FakeBroker(*certs["a"], connack_code=5, hold_s=0.5) as broker:
        sock, deadline = connect(broker)
        session = m.Session(sock, on_alive=lambda: beats.append(1))
        with pytest.raises(m.MqttError) as err:
            session.start(client_id="c", username="bblp", password=SECRET, topic=TOPIC, deadline=deadline)
    assert beats == []
    assert str(err.value) == "the printer refused the connection (check the access code)"
    assert SECRET not in str(err.value)


@needs_openssl
def test_on_alive_fires_once_the_subscription_is_confirmed(certs):
    beats = []
    with FakeBroker(*certs["a"], hold_s=0.5) as broker:
        sock, deadline = connect(broker)
        session = m.Session(sock, on_alive=lambda: beats.append(1))
        session.start(client_id="c", username="bblp", password=SECRET, topic=TOPIC, deadline=deadline)
        session.close()
    assert beats  # at least the start itself
