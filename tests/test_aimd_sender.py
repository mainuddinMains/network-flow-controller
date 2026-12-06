"""Tests for interval-based AIMD probe sending."""

import csv
import json
import socket
import struct
import threading

import pytest

from src.algorithm import RateAIMDController
from src.simulator.aimd_sender import AIMDSender
from src.simulator.host import HEADER_FORMAT, Host
from src.simulator.host_cli import main


def _free_udp_port() -> int:
    """Bind briefly to learn an unused UDP port on localhost."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def _free_router_socket() -> socket.socket:
    """Bind a free port in the host's router address range."""
    for port in range(60001, 65536):
        router = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            router.bind(("127.0.0.1", port))
        except OSError:
            router.close()
            continue
        return router
    raise OSError("no free router-convention UDP port")


def _reply(identifier: int, source: int, destination: int) -> bytes:
    """Build an echo reply with the matching probe identifier."""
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


def test_rate_controller_updates_once_and_clamps():
    """Timeouts multiply the rate by the configured factor and clamp bounds."""
    controller = RateAIMDController(
        initial_rate_pps=20,
        min_rate_pps=5,
        max_rate_pps=30,
        additive_increase_pps=5,
    )

    assert controller.update(successful_replies=4, timeouts=0) == 25
    assert controller.update(successful_replies=3, timeouts=1) == pytest.approx(21.25)
    assert controller.update(successful_replies=0, timeouts=0) == pytest.approx(21.25)
    assert controller.update(successful_replies=1, timeouts=0) == pytest.approx(26.25)
    assert controller.update(successful_replies=10, timeouts=0) == 30
    assert controller.update(successful_replies=10, timeouts=0) == 30
    assert controller.update(successful_replies=10, timeouts=0) == 30
    assert controller.update(successful_replies=0, timeouts=4) == pytest.approx(25.5)
    assert controller.update(successful_replies=0, timeouts=4) == pytest.approx(21.675)
    while controller.rate_pps > controller.min_rate_pps:
        controller.update(successful_replies=0, timeouts=1)
    assert controller.rate_pps == 5


@pytest.mark.parametrize("factor", [0, 1, 1.1])
def test_rate_controller_rejects_invalid_multiplicative_decrease_factor(factor):
    """Require a true multiplicative decrease factor between zero and one."""
    with pytest.raises(ValueError, match="multiplicative_decrease_factor"):
        RateAIMDController(multiplicative_decrease_factor=factor)


def test_aimd_sender_stops_after_timeout_only_intervals(tmp_path):
    """A silent receiver causes backoff and bounded sender shutdown."""
    peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    peer.bind(("127.0.0.1", _free_udp_port()))
    host = Host(
        "127.0.0.1",
        _free_udp_port(),
        virtual_address=10,
        entry_router_address=1,
        probe_timeout=0.05,
    )
    host.entry_router_meta = peer.getsockname()
    sender = AIMDSender(
        host,
        destination=20,
        duration=2,
        initial_rate_pps=20,
        min_rate_pps=5,
        max_rate_pps=50,
        additive_increase_pps=5,
        control_interval_s=0.05,
        probe_timeout_s=0.05,
        max_silent_intervals=2,
        packet_size_bytes=100,
    )
    probes_path = tmp_path / "silent-probes.csv"
    rates_path = tmp_path / "silent-rates.csv"

    try:
        with pytest.raises(ValueError, match="must be different files"):
            sender.run(probes_path, probes_path)
        results = sender.run(probes_path, rates_path)
    finally:
        host.shutdown()
        peer.close()

    assert sender.stopped_for_silence
    assert results
    assert all(result.status == "timeout" for result in results)
    events = [sample.event for sample in sender.rate_samples]
    assert "decrease" in events
    assert "stop_silent" in events
    assert all(5 <= sample.rate_pps <= 20 for sample in sender.rate_samples)

    with probes_path.open(newline="", encoding="utf-8") as file:
        probe_rows = list(csv.DictReader(file))
    with rates_path.open(newline="", encoding="utf-8") as file:
        rate_rows = list(csv.DictReader(file))
    assert probe_rows
    assert all(row["status"] == "timeout" for row in probe_rows)
    assert any(row["event"] == "stop_silent" for row in rate_rows)


def test_aimd_host_cli_loads_config_and_recovers_after_replies(
    tmp_path,
    capsys,
):
    """CLI reads AIMD config, exports records, and increases after recovery."""
    host_port = _free_udp_port()
    router = _free_router_socket()
    router_port = router.getsockname()[1]
    router.settimeout(0.05)
    config = tmp_path / "host.ini"
    probe_output = tmp_path / "aimd-probes.csv"
    rate_output = tmp_path / "aimd-rates.csv"
    config.write_text(
        f"""
[metadata]
HOST = 127.0.0.1
PORT = {host_port}

[host]
virtual_address = 10

[routing]
entry = {router_port - 60000}

[aimd_sender]
destination = 20
duration = 0.55
initial_rate = 20
min_rate = 5
max_rate = 50
additive_increase = 5
control_interval = 0.1
probe_timeout = 0.07
max_silent_intervals = 3
output = {probe_output}
rate_output = {rate_output}
packet_size_bytes = 100
""".strip()
    )
    stop_server = threading.Event()
    received = []

    def answer_after_initial_loss():
        while not stop_server.is_set():
            try:
                data, address = router.recvfrom(2048)
            except socket.timeout:
                continue
            header = struct.unpack_from(HEADER_FORMAT, data)
            received.append(header[3])
            if len(received) > 2:
                router.sendto(
                    _reply(header[3], source=20, destination=10),
                    address,
                )

    server = threading.Thread(target=answer_after_initial_loss)
    server.start()
    try:
        assert main(["--config", str(config), "--mode", "aimd"]) == 0
    finally:
        stop_server.set()
        server.join(timeout=2)
        router.close()

    assert not server.is_alive()
    assert len(received) >= 4
    with probe_output.open(newline="", encoding="utf-8") as file:
        probe_rows = list(csv.DictReader(file))
    with rate_output.open(newline="", encoding="utf-8") as file:
        rate_rows = list(csv.DictReader(file))
    assert {row["status"] for row in probe_rows} >= {"success", "timeout"}
    assert len({row["payload"] for row in probe_rows}) == len(probe_rows)
    assert all(
        len(row["payload"].encode("utf-8")) == 100 - struct.calcsize(HEADER_FORMAT)
        for row in probe_rows
    )
    events = [row["event"] for row in rate_rows]
    assert "decrease" in events
    assert "increase" in events
    assert events.index("decrease") < events.index("increase")

    summary = json.loads(capsys.readouterr().out)
    assert summary["mode"] == "aimd"
    assert summary["stopped_for_silence"] is False
    assert summary["rate_output"] == str(rate_output)
