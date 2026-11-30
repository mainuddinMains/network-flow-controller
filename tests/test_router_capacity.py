"""Outbound bottleneck capacity tests for router links."""

import logging
import socket
import struct
import time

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


def _pack_datagram(identifier: int) -> bytes:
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
    return header + b"x"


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
