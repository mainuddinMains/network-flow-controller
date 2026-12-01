"""Outbound bottleneck capacity tests for router links."""

import logging
import socket
import struct
import time
from pathlib import Path

from src.simulator.host_builder import build_host_from_ini
from src.simulator.router import HEADER_FORMAT, Router
from src.simulator.router_builder import build_router_from_ini


class _Capture(logging.Handler):
    """Collect structured network event records."""

    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


def _free_udp_port() -> int:
    """Bind briefly to learn an unused UDP port on localhost."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def _pack_datagram(identifier: int, payload: bytes = b"x") -> bytes:
    """Build a valid datagram for a bottleneck test."""
    header = struct.pack(
        HEADER_FORMAT,
        64,
        0,
        0,
        identifier,
        0,
        5,
    )
    return header + payload


def _recv_identifier(peer: socket.socket, timeout: float) -> int | None:
    """Return the identifier from the next datagram, or None."""
    peer.settimeout(timeout)
    try:
        data, _ = peer.recvfrom(2048)
    except socket.timeout:
        return None
    identifier = struct.unpack_from("!H", data, offset=3)[0]
    return identifier


def _wait_until(predicate, timeout: float = 2.0) -> bool:
    """Poll a condition until it becomes true or the timeout expires."""
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_builder_loads_optional_bottleneck(tmp_path):
    """Load a packets-per-second bottleneck for one outbound neighbor."""
    config = tmp_path / "router.ini"
    config.write_text(
        """
[metadata]
HOST = 127.0.0.1
PORT = 61000

[host]
virtual_address = 2
bandwidth = 1000
buffer_size = 500

[routing]
neighbors = 4
destinations = 5
local_forwarding = 4
delays = 10

[loss]
loss_chance = 0

[bottleneck]
next_hop = 4
capacity_packets_per_second = 25
""".strip()
    )

    router = build_router_from_ini(config)
    try:
        assert router.outbound_capacity == {4: 25.0}
    finally:
        router.shutdown()


def test_builder_loads_optional_bit_rate_bottleneck(tmp_path):
    """Load a bit-rate bottleneck for one outbound neighbor."""
    config = tmp_path / "router-bps.ini"
    config.write_text(
        """
[metadata]
HOST = 127.0.0.1
PORT = 61001

[host]
virtual_address = 2
bandwidth = 1000
buffer_size = 500

[routing]
neighbors = 4
destinations = 5
local_forwarding = 4
delays = 10

[loss]
loss_chance = 0

[bottleneck]
next_hop = 4
capacity_bits_per_second = 800000
""".strip()
    )

    router = build_router_from_ini(config)
    try:
        assert router.outbound_capacity_bits_per_second == {4: 800000.0}
    finally:
        router.shutdown()


def test_fast_and_slow_sends_respect_capacity():
    """Drop a burst above capacity and accept repeatedly paced sends."""
    router_port = _free_udp_port()
    peer_port = _free_udp_port()
    peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    peer.bind(("127.0.0.1", peer_port))
    peer.settimeout(0.5)

    router = Router(
        IP_ADDRESS="127.0.0.1",
        PORT=router_port,
        virtual_address=1,
        bandwidth=1000,
        buffer_size=65535,
        neighbors=[2],
        forwarding_table={5: 2},
        delays={2: 0.0},
        loss=0.0,
        seed=1,
        outbound_capacity={2: 10.0},
    )
    router.address_to_real_dest_map = {2: ("127.0.0.1", peer_port)}
    router.start()
    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    capture = _Capture()
    root = logging.getLogger("netlog")
    root.addHandler(capture)

    try:
        client.sendto(_pack_datagram(1), ("127.0.0.1", router_port))
        assert _recv_identifier(peer, 1.0) == 1

        for identifier in range(2, 12):
            client.sendto(
                _pack_datagram(identifier),
                ("127.0.0.1", router_port),
            )
        assert _wait_until(lambda: router.overload_drops >= 1)
        assert router.loss_drops == 0

        burst_received = []
        deadline = time.perf_counter() + 0.5
        while time.perf_counter() < deadline:
            identifier = _recv_identifier(peer, 0.05)
            if identifier is None:
                break
            burst_received.append(identifier)

        overload_before = router.overload_drops
        time.sleep(0.11)
        paced_ids = [12, 13, 14]
        for identifier in paced_ids:
            client.sendto(_pack_datagram(identifier), ("127.0.0.1", router_port))
            assert _recv_identifier(peer, 1.0) == identifier
            time.sleep(0.11)

        assert router.overload_drops == overload_before
        assert router.loss_drops == 0
    finally:
        client.close()
        router.shutdown()
        peer.close()
        root.removeHandler(capture)

    messages = [record.getMessage() for record in capture.records]
    assert any("event=overload_drop" in message for message in messages)


def test_bit_rate_capacity_serializes_before_propagation():
    """Busy bit-rate links drop arrivals and delay delivery until serialization."""
    router_port = _free_udp_port()
    peer_port = _free_udp_port()
    peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    peer.bind(("127.0.0.1", peer_port))

    datagram = _pack_datagram(1, b"x" * 92)
    router = Router(
        IP_ADDRESS="127.0.0.1",
        PORT=router_port,
        virtual_address=1,
        bandwidth=1000,
        buffer_size=65535,
        neighbors=[2],
        forwarding_table={5: 2},
        delays={2: 0.05},
        loss=0.0,
        seed=1,
        outbound_capacity_bits_per_second={2: len(datagram) * 8 / 0.1},
    )
    router.address_to_real_dest_map = {2: ("127.0.0.1", peer_port)}
    router.start()
    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        started = time.monotonic()
        client.sendto(datagram, ("127.0.0.1", router_port))
        client.sendto(
            _pack_datagram(2, b"x" * 92),
            ("127.0.0.1", router_port),
        )

        assert _wait_until(lambda: router.overload_drops == 1)
        assert _recv_identifier(peer, 0.08) is None
        assert _recv_identifier(peer, 0.5) == 1
        assert time.monotonic() - started >= 0.12

        client.sendto(_pack_datagram(3, b"x" * 92), ("127.0.0.1", router_port))
        assert _recv_identifier(peer, 0.5) == 3
        assert router.overload_drops == 1
    finally:
        client.close()
        router.shutdown()
        peer.close()


def test_fixed_rate_sender_exercises_router_bottleneck(tmp_path):
    """Verify issue 73 probes overload and clear the configured B-to-D link."""
    root = Path(__file__).resolve().parents[1]
    simulator_dir = root / "src" / "simulator"
    router_config_dir = simulator_dir / "router configurations"
    host_config_dir = simulator_dir / "host configurations"

    router_b_source = router_config_dir / "routerB.ini"
    router_b_config = tmp_path / "routerB.ini"
    router_b_config.write_text(
        router_b_source.read_text(encoding="utf-8").rstrip()
        + "\n\n[bottleneck]\n"
        + "next_hop = 4\n"
        + "capacity_bits_per_second = 8000\n",
        encoding="utf-8",
    )
    routers = [
        build_router_from_ini(
            router_b_config
            if name == "B"
            else router_config_dir / f"router{name}.ini"
        )
        for name in "ABCD"
    ]
    router_b = routers[1]
    host_a = build_host_from_ini(host_config_dir / "hostA.ini")
    slow_host_a = None
    host_b = build_host_from_ini(host_config_dir / "hostB.ini")

    try:
        for router in routers:
            router.start()
        host_b.start()

        fast_results = host_a.run_fixed_rate(
            destination=5,
            rate=40,
            count=20,
        )
        assert router_b.overload_drops > 0
        assert any(result.status == "success" for result in fast_results)
        assert any(result.status == "timeout" for result in fast_results)

        overloads_after_fast_run = router_b.overload_drops
        slow_host_a = build_host_from_ini(host_config_dir / "hostA.ini")
        slow_results = slow_host_a.run_fixed_rate(
            destination=5,
            rate=5,
            count=4,
        )
        assert all(result.status == "success" for result in slow_results)
        assert router_b.overload_drops == overloads_after_fast_run
    finally:
        host_a.shutdown()
        if slow_host_a is not None:
            slow_host_a.shutdown()
        host_b.shutdown()
        for router in routers:
            router.shutdown()
