"""Command-line tests for non-interactive host probe sending."""

import csv
import socket
import struct
import threading
from pathlib import Path

from src.simulator.host import HEADER_FORMAT, Host
from src.simulator.host_builder import build_host_from_ini
from src.simulator.host_cli import main
from src.simulator.router_builder import build_router_from_ini


def _free_udp_port() -> int:
    """Bind briefly to learn an unused UDP port on localhost."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def _free_router_socket() -> socket.socket:
    """Bind the host's address convention to an unused router port."""
    for port in range(60001, 65536):
        router = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            router.bind(("127.0.0.1", port))
        except OSError:
            router.close()
            continue
        return router
    raise OSError("no free router-convention UDP port")


def test_host_cli_runs_without_input_and_saves_csv(tmp_path, capsys):
    """CLI flags override config and produce a matched probe CSV."""
    host_port = _free_udp_port()
    router = _free_router_socket()
    router_port = router.getsockname()[1]
    router.settimeout(2)
    entry = router_port - 60000
    config = tmp_path / "host.ini"
    config.write_text(
        f"""
[metadata]
HOST = 127.0.0.1
PORT = {host_port}

[host]
virtual_address = 10

[routing]
entry = {entry}
""".strip()
    )
    output = tmp_path / "probes.csv"
    identifiers = []
    payloads = []
    server_errors = []

    def echo_requests():
        try:
            for _ in range(3):
                data, address = router.recvfrom(2048)
                header = struct.unpack_from(HEADER_FORMAT, data)
                identifiers.append(header[3])
                payloads.append(data[struct.calcsize(HEADER_FORMAT):])
                reply = struct.pack(
                    HEADER_FORMAT,
                    64,
                    Host.flags["reply"],
                    0,
                    header[3],
                    20,
                    10,
                )
                router.sendto(reply + b"reply", address)
        except Exception as error:
            server_errors.append(error)

    server = threading.Thread(target=echo_requests)
    server.start()
    try:
        assert main(
            [
                "--config",
                str(config),
                "--destination",
                "20",
                "--rate",
                "20",
                "--duration",
                "0.13",
                "--count",
                "10",
                "--packet-size",
                "100",
                "--output",
                str(output),
            ]
        ) == 0
    finally:
        server.join(timeout=3)
        router.close()

    assert not server.is_alive()
    assert server_errors == []
    assert len(identifiers) == 3
    assert len(set(payloads)) == 3
    assert all(
        len(payload) == 100 - struct.calcsize(HEADER_FORMAT)
        for payload in payloads
    )
    with output.open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == 3
    assert all(row["reply_received"] == "True" for row in rows)
    assert all(float(row["sent_at_unix_seconds"]) > 0 for row in rows)
    assert all(float(row["rtt_seconds"]) > 0 for row in rows)
    assert '"sent": 3' in capsys.readouterr().out


def test_fixed_rate_cli_round_trips_through_configured_router_topology(
    tmp_path,
    capsys,
):
    """Send fixed-rate probes from Host A to Host B through routers A-D."""
    repo_root = Path(__file__).resolve().parents[1]
    simulator_dir = repo_root / "src" / "simulator"
    router_config_dir = simulator_dir / "router configurations"
    host_config_dir = simulator_dir / "host configurations"
    routers = [
        build_router_from_ini(router_config_dir / f"router{name}.ini")
        for name in "ABCD"
    ]
    host_b = build_host_from_ini(host_config_dir / "hostB.ini")
    output = tmp_path / "topology-probes.csv"

    try:
        for router in routers:
            router.start()
        host_b.start()

        assert main(
            [
                "--config",
                str(host_config_dir / "hostA.ini"),
                "--destination",
                "5",
                "--rate",
                "20",
                "--count",
                "3",
                "--output",
                str(output),
            ]
        ) == 0
    finally:
        host_b.shutdown()
        for router in routers:
            router.shutdown()

    with output.open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == 3
    assert all(row["status"] == "success" for row in rows)
    assert len({row["payload"] for row in rows}) == 3
    assert all(float(row["rtt_seconds"]) > 0 for row in rows)
    assert '"replied": 3' in capsys.readouterr().out
