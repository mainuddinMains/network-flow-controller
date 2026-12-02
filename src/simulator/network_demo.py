"""Start the whole mini-internet in one process and show packets hop by hop.

Run from the repository root::

    python -m src.simulator.network_demo

This starts every router and host from the INI files in
``router configurations/`` and ``host configurations/``. Host A sends a
message to Host B, Host B answers with its own message, and each hop is
printed in plain language. Use ``--raw`` to print the full structured event
log instead.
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
_TYPE_LABELS = {"data": "message", "echo": "echo request", "reply": "echo reply"}


def _wait_until(condition, timeout: float = 2.0) -> bool:
    """Poll ``condition`` until it is true or ``timeout`` seconds pass."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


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
        packet_type = fields.get("type", "")
        label = _TYPE_LABELS.get(packet_type, packet_type)
        packet = f"[packet {fields.get('id', '?')} {label}]"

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
    """Start all routers and hosts, exchange messages between A and B, stop."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--message", default="Hello from Host A", help="Text Host A sends"
    )
    parser.add_argument(
        "--reply", default="Hello from Host B", help="Text Host B sends back"
    )
    parser.add_argument(
        "--count", type=int, default=3, help="Number of message exchanges"
    )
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
        completed = 0
        for _ in range(args.count):
            seen_b, seen_a = len(host_b.storage), len(host_a.storage)
            host_a.send_message(host_b.virtual_address, args.message)
            if not _wait_until(lambda: len(host_b.storage) > seen_b):
                print("    (Host B did not receive the message)")
                continue
            host_b.send_message(host_a.virtual_address, args.reply)
            if _wait_until(lambda: len(host_a.storage) > seen_a):
                completed += 1
            else:
                print("    (Host A did not receive the reply)")
        print(f"\nDone: {completed} of {args.count} exchanges completed.")
    finally:
        for device in (host_a, host_b, *routers):
            device.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
