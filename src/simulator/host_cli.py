"""Run a host's fixed-rate probe sender without interactive input."""

import argparse
import configparser
import json
import math
from collections.abc import Sequence
from pathlib import Path

from src.simulator.host_builder import build_host_from_ini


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


def main(argv: Sequence[str] | None = None) -> int:
    """Load host configuration, send fixed-rate probes, and export CSV."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--destination", type=int)
    parser.add_argument("--rate", type=_positive_rate)
    parser.add_argument("--duration", type=_positive_duration)
    parser.add_argument("--count", type=_positive_count)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)

    try:
        host = build_host_from_ini(
            args.config,
            fixed_destination=args.destination,
            fixed_rate=args.rate,
            fixed_duration=args.duration,
            fixed_count=args.count,
            fixed_output=args.output,
        )
    except (OSError, configparser.Error, KeyError, ValueError) as error:
        parser.error(str(error))

    try:
        if host.fixed_destination is None or host.fixed_rate is None:
            parser.error(
                "destination and rate are required via options or [fixed_sender]"
            )
        if host.fixed_duration is None and host.fixed_count is None:
            parser.error(
                "duration or count is required via options or [fixed_sender]"
            )
        if host.fixed_output is None:
            parser.error("output is required via --output or [fixed_sender].output")

        results = host.run_fixed_rate(
            host.fixed_destination,
            host.fixed_rate,
            duration=host.fixed_duration,
            count=host.fixed_count,
            output=host.fixed_output,
        )
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))
    finally:
        host.shutdown()

    print(
        json.dumps(
            {
                "attempted": len(results),
                "sent": sum(result.status != "send_failed" for result in results),
                "replied": sum(result.status == "success" for result in results),
                "timed_out": sum(result.status == "timeout" for result in results),
                "send_failed": sum(
                    result.status == "send_failed" for result in results
                ),
                "output": str(host.fixed_output),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
