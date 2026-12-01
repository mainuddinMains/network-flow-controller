"""Scriptable fixed-rate host sender tests."""

import csv
import socket
import struct
import threading
import time

import pytest

from src.simulator.host import HEADER_FORMAT, Host
from src.simulator.host_builder import build_host_from_ini


def _free_udp_port() -> int:
    """Bind briefly to learn an unused UDP port on localhost."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def _reply(identifier: int, source: int, destination: int) -> bytes:
    """Build an echo reply with the request identifier."""
    header = struct.pack(
        HEADER_FORMAT,
        64,
        Host.flags["reply"],
        0,
        identifier,
        source,
        destination,
    )
    return header + b"reply"


def test_fixed_rate_sender_matches_replies_and_writes_csv(tmp_path):
    """A fixed sender sends unique probes and exports per-probe RTT records."""
    host_port = _free_udp_port()
    peer_port = _free_udp_port()
    peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    peer.bind(("127.0.0.1", peer_port))
    peer.settimeout(0.5)

    host = Host(
        IP_ADDRESS="127.0.0.1",
        PORT=host_port,
        virtual_address=10,
        entry_router_address=1,
        probe_timeout=0.5,
    )
    host.entry_router_meta = ("127.0.0.1", peer_port)
    host.start()
    output = tmp_path / "fixed.csv"

    try:
        sender = threading.Thread(
            target=host.run_fixed_rate,
            kwargs={
                "destination": 20,
                "rate": 20,
                "count": 4,
                "output": output,
                "packet_size_bytes": 100,
            },
        )
        sender.start()

        seen = set()
        payloads = set()
        for _ in range(4):
            data, addr = peer.recvfrom(2048)
            header = struct.unpack_from(HEADER_FORMAT, data)
            identifier = header[3]
            payload = data[struct.calcsize(HEADER_FORMAT):]
            assert payload.startswith(b"probe-")
            assert len(data) == 100
            seen.add(identifier)
            payloads.add(payload)
            peer.sendto(
                _reply(identifier, source=20, destination=10),
                addr,
            )
        sender.join(timeout=2)
        assert not sender.is_alive()
    finally:
        host.shutdown()
        peer.close()

    assert len(seen) == 4
    assert len(payloads) == 4
    results = host.probe_results()
    assert len(results) == 4
    assert all(result.status == "success" for result in results)
    assert all(result.sent_at > 0 for result in results)
    assert all(result.sent_at_wall > 1_700_000_000 for result in results)

    with output.open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == 4
    assert all(row["reply_received"] == "True" for row in rows)
    assert len({row["payload"] for row in rows}) == 4
    assert all(len(row["payload"].encode("utf-8")) == 100 - 9 for row in rows)
    assert all(
        float(row["sent_at_unix_seconds"]) > 1_700_000_000 for row in rows
    )
    assert all(float(row["sent_monotonic_seconds"]) > 0 for row in rows)
    assert all(
        float(row["completed_at_unix_seconds"]) > 1_700_000_000
        for row in rows
    )


def test_fixed_sender_builder_config(tmp_path):
    """Load fixed sender settings from an INI configuration."""
    config = tmp_path / "host.ini"
    config.write_text(
        """
[metadata]
HOST = 127.0.0.1
PORT = 62000

[host]
virtual_address = 10

[routing]
entry = 1

[fixed_sender]
destination = 20
rate = 50
duration = 2
count = 100
packet_size_bytes = 100
output = fixed.csv
""".strip()
    )

    host = build_host_from_ini(config)
    try:
        assert host.fixed_destination == 20
        assert host.fixed_rate == 50
        assert host.fixed_duration == 2
        assert host.fixed_count == 100
        assert host.fixed_packet_size == 100
        assert host.fixed_output == "fixed.csv"
    finally:
        host.shutdown()


def test_fixed_sender_config_rejects_missing_rate(tmp_path):
    """Reject incomplete fixed sender config with an actionable message."""
    config = tmp_path / "host.ini"
    config.write_text(
        """
[metadata]
HOST = 127.0.0.1
PORT = 62000

[host]
virtual_address = 10

[routing]
entry = 1

[fixed_sender]
destination = 20
count = 1
""".strip()
    )

    with pytest.raises(ValueError, match="destination and rate are required"):
        build_host_from_ini(config)


def test_fixed_sender_records_timeouts_in_csv(tmp_path):
    """Unanswered probes still get one explicit timeout row."""
    host_port = _free_udp_port()
    peer_port = _free_udp_port()
    peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    peer.bind(("127.0.0.1", peer_port))
    host = Host(
        IP_ADDRESS="127.0.0.1",
        PORT=host_port,
        virtual_address=10,
        entry_router_address=1,
        probe_timeout=0.05,
    )
    host.entry_router_meta = ("127.0.0.1", peer_port)
    output = tmp_path / "timeout.csv"
    try:
        results = host.run_fixed_rate(
            20,
            100,
            count=1,
            output=output,
        )
    finally:
        host.shutdown()
        peer.close()

    assert len(results) == 1
    assert results[0].status == "timeout"
    with output.open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == 1
    assert rows[0]["reply_received"] == "False"
    assert rows[0]["rtt_seconds"] == ""


def test_fixed_sender_payload_ids_are_unique_across_runs():
    """Keep payload IDs distinct across repeated runs on one Host."""
    host_port = _free_udp_port()
    peer_port = _free_udp_port()
    peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    peer.bind(("127.0.0.1", peer_port))
    peer.settimeout(1)
    host = Host("127.0.0.1", host_port, 10, entry_router_address=1)
    host.entry_router_meta = ("127.0.0.1", peer_port)
    host.start()
    payloads = []
    server_errors = []

    def answer_probes():
        try:
            for _ in range(2):
                data, address = peer.recvfrom(2048)
                header = struct.unpack_from(HEADER_FORMAT, data)
                payloads.append(data[struct.calcsize(HEADER_FORMAT):])
                peer.sendto(
                    _reply(header[3], source=20, destination=10),
                    address,
                )
        except Exception as error:
            server_errors.append(error)

    server = threading.Thread(target=answer_probes)
    server.start()
    try:
        first = host.run_fixed_rate(20, 100, count=1)
        second = host.run_fixed_rate(20, 100, count=1)
    finally:
        host.shutdown()
        server.join(timeout=2)
        peer.close()

    assert not server.is_alive()
    assert server_errors == []
    assert first[0].status == second[0].status == "success"
    assert len(payloads) == 2
    assert payloads[0] != payloads[1]


def test_fixed_sender_records_send_failures_in_csv(tmp_path):
    """Failed UDP sends are retained as explicit probe records."""
    host = Host("127.0.0.1", _free_udp_port(), 10, entry_router_address=1)

    def fail_send(datagram, destination):
        raise OSError(
            f"send failed for destination {destination} ({len(datagram)} bytes)"
        )

    host._send_datagram = fail_send
    output = tmp_path / "failed.csv"
    try:
        results = host.run_fixed_rate(20, 100, count=2, output=output)
    finally:
        host.shutdown()

    assert len(results) == 2
    assert all(result.status == "send_failed" for result in results)
    assert all(result.identifier is None for result in results)
    with output.open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == 2
    assert all(row["status"] == "send_failed" for row in rows)
    assert all(row["reply_received"] == "False" for row in rows)
    assert len({row["payload"] for row in rows}) == 2


def test_fixed_sender_does_not_catch_up_after_a_delayed_send():
    """Keep the configured interval after one send takes unusually long."""
    host = Host(
        IP_ADDRESS="127.0.0.1",
        PORT=_free_udp_port(),
        virtual_address=10,
        entry_router_address=1,
        probe_timeout=0.05,
    )
    send_times = []

    def delayed_send(datagram, destination):
        assert datagram
        assert destination
        send_times.append(time.monotonic())
        if len(send_times) == 1:
            time.sleep(0.25)

    host._send_datagram = delayed_send
    try:
        results = host.run_fixed_rate(20, 10, count=3)
    finally:
        host.shutdown()

    assert len(results) == 3
    assert len(send_times) == 3
    assert send_times[2] - send_times[1] >= 0.075
