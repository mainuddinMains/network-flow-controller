"""Build Host instances from INI configuration files."""

import configparser
import math
from pathlib import Path

from src.simulator.host import DEFAULT_PROBE_TIMEOUT_S, Host


def build_host_from_ini(
    file_path: Path,
    *,
    fixed_destination: int | None = None,
    fixed_rate: float | None = None,
    fixed_duration: float | None = None,
    fixed_count: int | None = None,
    fixed_output: str | Path | None = None,
    fixed_packet_size: int | None = None,
) -> Host:
    """Load host settings from ``file_path`` and return a configured Host.

    Optional ``host.probe_timeout`` (seconds) overrides the default probe
    response timeout when present. Fixed-sender arguments override values in
    the optional ``fixed_sender`` INI section. ``fixed_sender.packet_size_bytes``
    sets an exact serialized datagram size, including the protocol header.
    """
    reader = configparser.ConfigParser()
    if not reader.read(file_path):
        raise FileNotFoundError(f"host configuration not found: {file_path}")

    probe_timeout = DEFAULT_PROBE_TIMEOUT_S
    if reader.has_option("host", "probe_timeout"):
        probe_timeout = float(reader["host"]["probe_timeout"])

    if reader.has_section("fixed_sender"):
        sender = reader["fixed_sender"]
        if fixed_destination is None and sender.get("destination"):
            fixed_destination = int(sender["destination"])
        if fixed_rate is None and sender.get("rate"):
            fixed_rate = float(sender["rate"])
        if fixed_duration is None and sender.get("duration"):
            fixed_duration = float(sender["duration"])
        if fixed_count is None and sender.get("count"):
            fixed_count = int(sender["count"])
        if fixed_output is None:
            fixed_output = sender.get("output")
        if fixed_packet_size is None and sender.get("packet_size_bytes"):
            fixed_packet_size = int(sender["packet_size_bytes"])

    fixed_configured = any(
        value is not None
        for value in (
            fixed_destination,
            fixed_rate,
            fixed_duration,
            fixed_count,
            fixed_packet_size,
        )
    )
    if fixed_configured:
        if fixed_destination is None or fixed_rate is None:
            raise ValueError(
                "fixed sender destination and rate are required"
            )
        if fixed_duration is None and fixed_count is None:
            raise ValueError("fixed sender duration or count is required")
        if not 0 <= fixed_destination <= 0xFFFF:
            raise ValueError("fixed sender destination must be between 0 and 65535")
        if not math.isfinite(fixed_rate) or fixed_rate <= 0:
            raise ValueError("fixed sender rate must be finite and positive")
        if fixed_duration is not None and (
            not math.isfinite(fixed_duration) or fixed_duration <= 0
        ):
            raise ValueError("fixed sender duration must be finite and positive")
        if fixed_count is not None and fixed_count < 1:
            raise ValueError("fixed sender count must be a positive integer")
        if fixed_output is None:
            fixed_output = Path("results") / "fixed-rate.csv"

    return Host(
        IP_ADDRESS=reader["metadata"]["HOST"],
        PORT=int(reader["metadata"]["PORT"]),
        virtual_address=int(reader["host"]["virtual_address"]),
        entry_router_address=int(reader["routing"]["entry"]),
        probe_timeout=probe_timeout,
        fixed_destination=fixed_destination,
        fixed_rate=fixed_rate,
        fixed_duration=fixed_duration,
        fixed_count=fixed_count,
        fixed_output=fixed_output,
        fixed_packet_size=fixed_packet_size,
    )
