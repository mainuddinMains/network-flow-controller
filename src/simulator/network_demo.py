"""Start the whole mini-internet in one process and show packets hop by hop.

Run from the repository root::

    python -m src.simulator.network_demo

This starts every router and host from the INI files in
``router configurations/`` and ``host configurations/``, sends echo probes
from Host A to Host B, and prints each hop in plain language. Use ``--raw``
to print the full structured event log instead.
"""

import argparse
import configparser
import contextlib
import io
import logging
import re
import time
from pathlib import Path
from typing import Sequence

from src.simulator.host_builder import build_host_from_ini
from src.simulator.router_builder import build_router_from_ini
from src.telemetry.netlog import get_device_logger

_HERE = Path(__file__).resolve().parent
ROUTER_DIR = _HERE / "router configurations"
HOST_DIR = _HERE / "host configurations"

_FIELD = re.compile(r"(\w+)=(.*?)(?= \w+=|$)")
_QUIET_EVENTS = {"init", "start", "shutdown", "delay", "receive"}


def _device_names() -> dict[int, str]:
    """Map each virtual address to a readable name such as ``Router B``."""
    names = {}
    for directory, kind in ((ROUTER_DIR, "Router"), (HOST_DIR, "Host")):
        for path in sorted(directory.glob("*.ini")):
            reader = configparser.ConfigParser()
            reader.read(path)
            address = int(reader["host"]["virtual_address"])
            names[address] = f"{kind} {path.stem[len(kind):].upper()}"
    return names


class _HopPrinter(logging.Handler):
    """Turn structured ``netlog`` records into one readable line per hop."""

    def __init__(self, names: dict[int, str]) -> None:
        """Store the address-to-name map used when printing hops."""
        super().__init__()
        self._labels = names

    def _label(self, address: str | None) -> str:
        """Return the readable name for a virtual address string."""
        try:
            return self._labels.get(int(address), f"node {address}")
        except (TypeError, ValueError):
            return f"node {address}"

    def emit(self, record: logging.LogRecord) -> None:
        """Print sends, forwards, deliveries, and any warning or error."""
        message = record.getMessage()
        fields = dict(_FIELD.findall(message))
        event = fields.get("event")
        device = record.name.rsplit(".", 1)[-1]
        kind, _, address = device.partition("-")
        here = self._label(address)
        packet = f"[packet {fields.get('id', '?')} {fields.get('type', '')}]"

        if record.levelno >= logging.WARNING:
            print(f"  !! {here}: {message}")
        elif kind == "host" and event == "send":
            print(
                f"\n{packet} {here} sends to {self._label(fields.get('dest'))}"
            )
            print(f"    {here} -> {self._label(fields.get('next_hop'))}")
        elif kind == "router" and event == "forward":
            delay_ms = float(fields.get("delay_s", 0)) * 1000
            print(
                f"    {here} -> {self._label(fields.get('next_hop'))}"
                f"   (link delay {delay_ms:g} ms, ttl {fields.get('ttl')})"
            )
        elif kind == "host" and event == "receive":
            payload = fields.get("payload", "")
            print(f"    {here} received it: \"{payload}\"")
        elif event not in _QUIET_EVENTS:
            print(f"    {here}: {message}")


def main(argv: Sequence[str] | None = None) -> int:
    """Start all routers and hosts, send probes from Host A to Host B, stop."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--message", default="hello", help="Probe payload text")
    parser.add_argument("--count", type=int, default=3, help="Probes to send")
    parser.add_argument(
        "--raw", action="store_true", help="Print the full structured event log"
    )
    args = parser.parse_args(argv)

    names = _device_names()
    if not args.raw:
        root = get_device_logger("demo").parent
        root.handlers = [_HopPrinter(names)]

    routers, hosts = [], {}
    try:
        for path in sorted(ROUTER_DIR.glob("*.ini")):
            # The builder prints a blank line per router; keep the demo tidy.
            with contextlib.redirect_stdout(io.StringIO()):
                routers.append(build_router_from_ini(path))
        for path in sorted(HOST_DIR.glob("*.ini")):
            hosts[path.stem] = build_host_from_ini(path)
    except OSError as error:
        parser.error(
            f"could not open a network port ({error}). Is another copy of the "
            "network already running?"
        )

    host_a, host_b = hosts["hostA"], hosts["hostB"]
    print("Network started:", ", ".join(names[a] for a in sorted(names)))
    try:
        for router in routers:
            router.start()
        host_b.start()
        host_a.start()
        for _ in range(args.count):
            host_a.send_probe(host_b.virtual_address, args.message)
            time.sleep(host_a.probe_timeout + 0.2)
        replied = sum(r.status == "success" for r in host_a.probe_results())
        print(f"\nDone: {replied} of {args.count} probes got a reply.")
    finally:
        for device in (host_a, host_b, *routers):
            device.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
