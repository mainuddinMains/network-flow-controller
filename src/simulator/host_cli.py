"""Run a host's fixed-rate or adaptive probe sender without interactive input."""

import argparse
import configparser
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from src.simulator.aimd_sender import (
    DEFAULT_ADDITIVE_INCREASE_PPS,
    DEFAULT_CONTROL_INTERVAL_S,
    DEFAULT_INITIAL_RATE_PPS,
    DEFAULT_MAX_RATE_PPS,
    DEFAULT_MAX_SILENT_INTERVALS,
    DEFAULT_MIN_RATE_PPS,
    DEFAULT_MULTIPLICATIVE_DECREASE_FACTOR,
    AIMDSender,
)
from src.simulator.host_builder import build_host_from_ini


@dataclass(frozen=True)
class _AIMDOptions:
    """Resolved AIMD sender settings from config and CLI overrides."""

    destination: int
    duration: float
    initial_rate_pps: float
    min_rate_pps: float
    max_rate_pps: float
    additive_increase_pps: float
    multiplicative_decrease_factor: float
    control_interval_s: float
    probe_timeout_s: float | None
    max_silent_intervals: int
    packet_size_bytes: int | None
    probe_output: Path
    rate_output: Path


def _positive_rate(value: str) -> float:
    """Parse a finite positive probe rate."""
    try:
        rate = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a positive number") from error
    if not math.isfinite(rate) or rate <= 0:
        raise argparse.ArgumentTypeError("must be finite and positive")
    return rate


def _positive_duration(value: str) -> float:
    """Parse a finite positive sender duration."""
    try:
        duration = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a positive number") from error
    if not math.isfinite(duration) or duration <= 0:
        raise argparse.ArgumentTypeError("must be finite and positive")
    return duration


def _positive_count(value: str) -> int:
    """Parse a positive packet count."""
    try:
        count = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a positive integer") from error
    if count < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return count


def _decrease_factor(value: str) -> float:
    """Parse a multiplicative decrease factor strictly between zero and one."""
    try:
        factor = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            "must be a number strictly between 0 and 1"
        ) from error
    if not math.isfinite(factor) or not 0 < factor < 1:
        raise argparse.ArgumentTypeError("must be strictly between 0 and 1")
    return factor


def _read_aimd_options(args: argparse.Namespace) -> _AIMDOptions:
    """Resolve AIMD settings, preferring CLI options over the INI section."""
    reader = configparser.ConfigParser()
    if not reader.read(args.config):
        raise FileNotFoundError(f"host configuration not found: {args.config}")
    sender = reader["aimd_sender"] if reader.has_section("aimd_sender") else {}

    destination = args.destination
    if destination is None and sender.get("destination") is not None:
        destination = int(sender["destination"])
    if destination is None:
        raise ValueError("AIMD destination is required via --destination or config")

    duration = args.duration
    if duration is None and sender.get("duration") is not None:
        duration = float(sender["duration"])
    if duration is None:
        raise ValueError("AIMD duration is required via --duration or config")

    def configured_float(argument: float | None, key: str, default: float) -> float:
        if argument is not None:
            return argument
        value = sender.get(key)
        return default if value is None else float(value)

    initial_rate = configured_float(
        args.rate,
        "initial_rate",
        DEFAULT_INITIAL_RATE_PPS,
    )
    min_rate = configured_float(args.min_rate, "min_rate", DEFAULT_MIN_RATE_PPS)
    max_rate = configured_float(args.max_rate, "max_rate", DEFAULT_MAX_RATE_PPS)
    additive_increase = configured_float(
        args.additive_increase,
        "additive_increase",
        DEFAULT_ADDITIVE_INCREASE_PPS,
    )
    multiplicative_decrease_factor = args.multiplicative_decrease_factor
    if multiplicative_decrease_factor is None:
        raw_factor = sender.get("multiplicative_decrease_factor")
        multiplicative_decrease_factor = (
            DEFAULT_MULTIPLICATIVE_DECREASE_FACTOR
            if raw_factor is None
            else float(raw_factor)
        )
    control_interval = configured_float(
        args.control_interval,
        "control_interval",
        DEFAULT_CONTROL_INTERVAL_S,
    )
    probe_timeout = args.probe_timeout
    if probe_timeout is None and sender.get("probe_timeout") is not None:
        probe_timeout = float(sender["probe_timeout"])

    max_silent_intervals = args.max_silent_intervals
    if max_silent_intervals is None:
        raw_silent_intervals = sender.get("max_silent_intervals")
        max_silent_intervals = (
            DEFAULT_MAX_SILENT_INTERVALS
            if raw_silent_intervals is None
            else int(raw_silent_intervals)
        )

    packet_size_bytes = args.packet_size
    if packet_size_bytes is None and sender.get("packet_size_bytes") is not None:
        packet_size_bytes = int(sender["packet_size_bytes"])

    probe_output = args.output
    if probe_output is None:
        probe_output = Path(sender.get("output", "results/aimd-probes.csv"))
    rate_output = args.rate_output
    if rate_output is None:
        configured_rate_output = sender.get("rate_output")
        rate_output = (
            Path(configured_rate_output)
            if configured_rate_output is not None
            else probe_output.with_name(f"{probe_output.stem}-rate.csv")
        )

    return _AIMDOptions(
        destination=destination,
        duration=duration,
        initial_rate_pps=initial_rate,
        min_rate_pps=min_rate,
        max_rate_pps=max_rate,
        additive_increase_pps=additive_increase,
        multiplicative_decrease_factor=multiplicative_decrease_factor,
        control_interval_s=control_interval,
        probe_timeout_s=probe_timeout,
        max_silent_intervals=max_silent_intervals,
        packet_size_bytes=packet_size_bytes,
        probe_output=Path(probe_output),
        rate_output=Path(rate_output),
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run a fixed-rate or AIMD host probe sender and export CSV records."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--mode", choices=("fixed", "aimd"), default="fixed")
    parser.add_argument("--destination", type=int)
    parser.add_argument(
        "--rate",
        type=_positive_rate,
        help="fixed rate or AIMD initial rate, in packets per second",
    )
    parser.add_argument("--duration", type=_positive_duration)
    parser.add_argument("--count", type=_positive_count)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--rate-output", type=Path)
    parser.add_argument("--min-rate", type=_positive_rate)
    parser.add_argument("--max-rate", type=_positive_rate)
    parser.add_argument("--additive-increase", type=_positive_rate)
    parser.add_argument(
        "--multiplicative-decrease-factor",
        type=_decrease_factor,
    )
    parser.add_argument("--control-interval", type=_positive_duration)
    parser.add_argument("--probe-timeout", type=_positive_duration)
    parser.add_argument("--max-silent-intervals", type=_positive_count)
    parser.add_argument(
        "--packet-size",
        type=_positive_count,
        help="exact serialized datagram size in bytes, including the header",
    )
    args = parser.parse_args(argv)

    host = None
    try:
        if args.mode == "fixed":
            if any(
                value is not None
                for value in (
                    args.rate_output,
                    args.min_rate,
                    args.max_rate,
                    args.additive_increase,
                    args.multiplicative_decrease_factor,
                    args.control_interval,
                    args.probe_timeout,
                    args.max_silent_intervals,
                )
            ):
                raise ValueError("AIMD-only options require --mode aimd")
            host = build_host_from_ini(
                args.config,
                fixed_destination=args.destination,
                fixed_rate=args.rate,
                fixed_duration=args.duration,
                fixed_count=args.count,
                fixed_output=args.output,
                fixed_packet_size=args.packet_size,
            )
            if host.fixed_destination is None or host.fixed_rate is None:
                parser.error(
                    "destination and rate are required via options or "
                    "[fixed_sender]"
                )
            if host.fixed_duration is None and host.fixed_count is None:
                parser.error(
                    "duration or count is required via options or [fixed_sender]"
                )
            if host.fixed_output is None:
                parser.error(
                    "output is required via --output or [fixed_sender].output"
                )

            results = host.run_fixed_rate(
                host.fixed_destination,
                host.fixed_rate,
                duration=host.fixed_duration,
                count=host.fixed_count,
                output=host.fixed_output,
                packet_size_bytes=host.fixed_packet_size,
            )
            output = host.fixed_output
            extra_summary = {}
        else:
            if args.count is not None:
                raise ValueError("--count is not supported in AIMD mode; use duration")
            options = _read_aimd_options(args)
            host = build_host_from_ini(args.config)
            sender = AIMDSender(
                host,
                destination=options.destination,
                duration=options.duration,
                initial_rate_pps=options.initial_rate_pps,
                min_rate_pps=options.min_rate_pps,
                max_rate_pps=options.max_rate_pps,
                additive_increase_pps=options.additive_increase_pps,
                multiplicative_decrease_factor=(
                    options.multiplicative_decrease_factor
                ),
                control_interval_s=options.control_interval_s,
                probe_timeout_s=options.probe_timeout_s,
                max_silent_intervals=options.max_silent_intervals,
                packet_size_bytes=options.packet_size_bytes,
            )
            results = sender.run(options.probe_output, options.rate_output)
            output = options.probe_output
            extra_summary = {
                "rate_output": str(options.rate_output),
                "rate_samples": len(sender.rate_samples),
                "stopped_for_silence": sender.stopped_for_silence,
                "packet_size_bytes": sender.packet_size_bytes,
                "additive_increase_pps": options.additive_increase_pps,
                "multiplicative_decrease_factor": (
                    options.multiplicative_decrease_factor
                ),
            }
    except (OSError, configparser.Error, KeyError, ValueError, RuntimeError) as error:
        parser.error(str(error))
    finally:
        if host is not None:
            host.shutdown()

    print(
        json.dumps(
            {
                "mode": args.mode,
                "attempted": len(results),
                "sent": sum(result.status != "send_failed" for result in results),
                "replied": sum(result.status == "success" for result in results),
                "timed_out": sum(result.status == "timeout" for result in results),
                "send_failed": sum(
                    result.status == "send_failed" for result in results
                ),
                "output": str(output),
                **extra_summary,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
