#!/usr/bin/env python3
"""Minimal MQTT 3.1.1 client (stdlib only): QoS 0 publish/subscribe, TLS, last will.

Shared by the Pi services and agent/edge_agent.py (copy both files to the device).
shortcut: QoS 0 only, no persistent sessions; enough for commands + retained state.
"""

from __future__ import annotations

import select
import socket
import ssl
import struct
import time

CONNECT, CONNACK, PUBLISH, SUBSCRIBE, SUBACK = 1, 2, 3, 8, 9
PINGREQ, PINGRESP, DISCONNECT = 12, 13, 14
CONNACK_ERRORS = {1: "bad protocol", 2: "client id rejected", 3: "server unavailable",
                  4: "bad username or password", 5: "not authorized"}


class MQTTError(RuntimeError):
    pass


def _str(value: str | bytes) -> bytes:
    data = value.encode("utf-8") if isinstance(value, str) else value
    return struct.pack("!H", len(data)) + data


def encode_length(n: int) -> bytes:
    out = bytearray()
    while True:
        byte, n = n % 128, n // 128
        out.append(byte | (0x80 if n else 0))
        if not n:
            return bytes(out)


def packet(ptype: int, body: bytes, flags: int = 0) -> bytes:
    return bytes([(ptype << 4) | flags]) + encode_length(len(body)) + body


def parse_publish(flags: int, body: bytes) -> tuple[str, bytes, bool]:
    tlen = struct.unpack("!H", body[:2])[0]
    topic = body[2:2 + tlen].decode("utf-8", "replace")
    rest = body[2 + tlen:]
    if (flags >> 1) & 0x03:  # QoS > 0 carries a packet id
        rest = rest[2:]
    return topic, rest, bool(flags & 0x01)


def topic_matches(pattern: str, topic: str) -> bool:
    p, t = pattern.split("/"), topic.split("/")
    for i, part in enumerate(p):
        if part == "#":
            return True
        if i >= len(t) or (part != "+" and part != t[i]):
            return False
    return len(p) == len(t)


class Client:
    def __init__(self, client_id: str, host: str, port: int = 8883, username: str | None = None,
                 password: str | None = None, tls: bool = True, ca_file: str | None = None,
                 server_name: str | None = None, keepalive: int = 60,
                 will: tuple[str, bytes, bool] | None = None, timeout: float = 10.0):
        self.client_id, self.host, self.port = client_id, host, int(port)
        self.username, self.password = username, password
        self.tls, self.ca_file, self.server_name = tls, ca_file, server_name
        self.keepalive, self.will, self.timeout = keepalive, will, timeout
        self.sock = None
        self._buf = b""
        self._last_send = 0.0
        self._pid = 0

    # --- connection -------------------------------------------------------
    def connect(self) -> None:
        raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
        if self.tls:
            ctx = ssl.create_default_context(cafile=self.ca_file)
            raw = ctx.wrap_socket(raw, server_hostname=self.server_name or self.host)
        self.sock = raw
        flags = 0x02  # clean session
        payload = _str(self.client_id)
        if self.will:
            topic, message, retain = self.will
            flags |= 0x04 | (0x20 if retain else 0)
            payload += _str(topic) + _str(message)
        if self.username is not None:
            flags |= 0x80
            payload += _str(self.username)
        if self.password is not None:
            flags |= 0x40
            payload += _str(self.password)
        body = _str("MQTT") + bytes([4, flags]) + struct.pack("!H", self.keepalive) + payload
        self._send(packet(CONNECT, body))
        ptype, _, body = self._read(self.timeout)
        if ptype != CONNACK or len(body) < 2:
            raise MQTTError("no connack")
        if body[1]:
            raise MQTTError(CONNACK_ERRORS.get(body[1], f"connack {body[1]}"))

    def disconnect(self) -> None:
        if self.sock is None:
            return
        try:
            self._send(packet(DISCONNECT, b""))
        except OSError:
            pass
        try:
            self.sock.close()
        finally:
            self.sock = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *exc):
        self.disconnect()
        return False

    # --- io ---------------------------------------------------------------
    def _send(self, data: bytes) -> None:
        if self.sock is None:
            raise MQTTError("not connected")
        self.sock.sendall(data)
        self._last_send = time.monotonic()

    def _fill(self, deadline: float) -> bool:
        pending = getattr(self.sock, "pending", lambda: 0)()
        wait = max(0.0, deadline - time.monotonic())
        if not pending and not select.select([self.sock], [], [], wait)[0]:
            return False
        chunk = self.sock.recv(65536)
        if not chunk:
            raise MQTTError("connection closed")
        self._buf += chunk
        return True

    def _try_parse(self):
        if len(self._buf) < 2:
            return None
        mult, length, i = 1, 0, 1
        while True:
            if i >= len(self._buf):
                return None
            byte = self._buf[i]
            length += (byte & 0x7F) * mult
            mult *= 128
            i += 1
            if not byte & 0x80:
                break
            if i > 4:
                raise MQTTError("bad remaining length")
        if len(self._buf) < i + length:
            return None
        header = self._buf[0]
        body = self._buf[i:i + length]
        self._buf = self._buf[i + length:]
        return header >> 4, header & 0x0F, body

    def _read(self, timeout: float):
        deadline = time.monotonic() + timeout
        while True:
            parsed = self._try_parse()
            if parsed:
                return parsed
            if not self._fill(deadline):
                return None, 0, b""

    def publish(self, topic: str, payload: bytes | str, retain: bool = False) -> None:
        data = payload.encode("utf-8") if isinstance(payload, str) else payload
        self._send(packet(PUBLISH, _str(topic) + data, 0x01 if retain else 0))

    def subscribe(self, *topics: str) -> None:
        self._pid = self._pid % 65535 + 1
        body = struct.pack("!H", self._pid) + b"".join(_str(t) + b"\x00" for t in topics)
        self._send(packet(SUBSCRIBE, body, 0x02))
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            ptype, flags, body = self._read(deadline - time.monotonic())
            if ptype == SUBACK:
                if any(code == 0x80 for code in body[2:]):
                    raise MQTTError("subscribe refused")
                return
            if ptype == PUBLISH:  # retained messages may arrive before SUBACK
                self._early = getattr(self, "_early", []) + [parse_publish(flags, body)]
        raise MQTTError("no suback")

    def recv(self, timeout: float = 1.0):
        """Next (topic, payload, retain) or None. Keeps the connection alive."""
        early = getattr(self, "_early", None)
        if early:
            return early.pop(0)
        deadline = time.monotonic() + timeout
        while True:
            if time.monotonic() - self._last_send > self.keepalive / 2:
                self._send(packet(PINGREQ, b""))
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            ptype, flags, body = self._read(min(left, self.keepalive / 2))
            if ptype == PUBLISH:
                return parse_publish(flags, body)


if __name__ == "__main__":
    assert encode_length(0) == b"\x00" and encode_length(321) == b"\xc1\x02"
    assert topic_matches("edge/dev/+/state", "edge/dev/pc/state")
    assert topic_matches("edge/#", "edge/a/b") and not topic_matches("edge/+", "edge/a/b")
    print("mqtt_lite self-check ok")
