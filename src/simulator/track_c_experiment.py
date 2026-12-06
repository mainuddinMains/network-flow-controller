"""Run repeated fixed-rate versus AIMD Track C host experiments."""

import argparse
import bisect
import csv
import json
import logging
import math
import time
from collections.abc import Sequence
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
from src.simulator.host import (
    DEFAULT_PROBE_TIMEOUT_S,
    HEADER_SIZE,
    MAX_PACKET_SIZE_B,
    ProbeResult,
)
from src.simulator.host_builder import build_host_from_ini
from src.simulator.router_builder import build_router_from_ini
from src.telemetry.track_c import plot_track_c_comparison, summarize_probe_csv

DEFAULT_DURATION_SECONDS = 60.0
DEFAULT_REPETITIONS = 3
DEFAULT_PACKET_SIZE_BYTES = 1000
DEFAULT_BOTTLENECK_BITS_PER_SECOND = 800_000.0
DEFAULT_FIXED_RATE_PPS = 120.0
DEFAULT_BOTTLENECK_NEXT_HOP = 4
_MIN_PROBE_PACKET_SIZE_BYTES = HEADER_SIZE + len("probe-" + "0" * 12 + "-" + "0" * 16)


class _OverloadCapture(logging.Handler):
    """Capture monotonic times for structured overload-drop log events."""

    def __init__(self) -> None:
        """Create an empty event-time list."""
        super().__init__(level=logging.WARNING)
        self.timestamps: list[float] = []

    def emit(self, record: logging.LogRecord) -> None:
        """Retain the monotonic time of overload-drop events only."""
        if "event=overload_drop" in record.getMessage():
            self.timestamps.append(time.monotonic())


def _write_csv(path: Path, fieldnames: tuple[str, ...], rows: list[dict]) -> Path:
    """Write a CSV header and rows, creating parent directories as needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    return path


def _fixed_rate_samples(
    duration_seconds: float,
    rate_pps: float,
    interval_seconds: float,
) -> list[dict[str, int | float | str]]:
    """Create target-rate samples across the fixed sender's run interval."""
    elapsed_values = [0.0]
    elapsed = interval_seconds
    while elapsed < duration_seconds:
        elapsed_values.append(elapsed)
        elapsed += interval_seconds
    if elapsed_values[-1] != duration_seconds:
        elapsed_values.append(duration_seconds)
    return [
        {
            "elapsed_seconds": elapsed,
            "rate_pps": rate_pps,
            "target_rate_pps": rate_pps,
            "successful_replies": 0,
            "timeouts": 0,
            "pending_probes": 0,
            "event": "fixed",
        }
        for elapsed in elapsed_values
    ]


def _measure_interval_rates(
    samples: list[dict],
    probe_results: Sequence[ProbeResult],
    *,
    started_at: float,
    duration_seconds: float,
) -> list[dict]:
    """Add observed send rate beside each sender target-rate sample."""
    send_times = sorted(
        result.sent_at for result in probe_results if result.status != "send_failed"
    )
    samples = [
        sample
        for sample in samples
        if sample["elapsed_seconds"] < duration_seconds
        and not sample["event"].startswith("drain_")
    ]
    for index, sample in enumerate(samples):
        sample["target_rate_pps"] = sample["rate_pps"]
        start = started_at + sample["elapsed_seconds"]
        end_elapsed = (
            samples[index + 1]["elapsed_seconds"]
            if index + 1 < len(samples)
            else duration_seconds
        )
        end = started_at + end_elapsed
        if end <= start:
            sample["rate_pps"] = 0.0
            continue
        first = bisect.bisect_left(send_times, start)
        last = bisect.bisect_left(send_times, end)
        sample["rate_pps"] = (last - first) / (end - start)
    return samples


def _aggregate_runs(summaries: list[dict]) -> list[dict]:
    """Summarize successful repetitions without excluding failed-run counts."""
    aggregate_rows = []
    for mode in ("fixed", "aimd"):
        mode_runs = [row for row in summaries if row["mode"] == mode]
        completed = [row for row in mode_runs if row.get("status") == "success"]
        row = {
            "mode": mode,
            "completed_runs": len(completed),
            "failed_runs": len(mode_runs) - len(completed),
        }
        for source, output in (
            ("packet_delivery_ratio", "response_fraction"),
            ("successful_rtt_mean_seconds", "successful_rtt"),
            ("timeout_count", "timeout_count"),
        ):
            values = [float(run[source]) for run in completed]
            mean = sum(values) / len(values) if values else None
            standard_deviation = (
                math.sqrt(sum((value - mean) ** 2 for value in values) / len(values))
                if values
                else None
            )
            if output == "successful_rtt":
                row["successful_rtt_mean_across_runs_seconds"] = mean
                row["successful_rtt_std_across_runs_seconds"] = standard_deviation
                row["successful_rtt_min_across_runs_seconds"] = min(
                    values, default=None
                )
                row["successful_rtt_max_across_runs_seconds"] = max(
                    values, default=None
                )
            else:
                row[f"{output}_mean"] = mean
                row[f"{output}_std"] = standard_deviation
                row[f"{output}_min"] = min(values, default=None)
                row[f"{output}_max"] = max(values, default=None)
        aggregate_rows.append(row)
    return aggregate_rows


def _run_single_experiment(
    *,
    mode: str,
    repetition: int,
    seed: int,
    run_directory: Path,
    router_config_dir: Path,
    host_a_config: Path,
    host_b_config: Path,
    duration_seconds: float,
    packet_size_bytes: int,
    bottleneck_bits_per_second: float,
    fixed_rate_pps: float,
    aimd_initial_rate_pps: float,
    aimd_min_rate_pps: float,
    aimd_max_rate_pps: float,
    additive_increase_pps: float,
    multiplicative_decrease_factor: float,
    control_interval_seconds: float,
    max_silent_intervals: int,
    probe_timeout_seconds: float | None,
    bottleneck_next_hop: int,
) -> tuple[dict, list[dict], list[dict]]:
    """Run one mode with a fresh topology and collect its output."""
    run_directory.mkdir(parents=True, exist_ok=True)
    probe_path = run_directory / "probes.csv"
    rate_path = run_directory / "rate.csv"
    routers = []
    host_a = None
    host_b = None
    capture = None
    router_logger = None
    network_logger = logging.getLogger("netlog")
    previous_network_level = network_logger.level
    previous_router_level = None
    previous_router_propagate = None
    router_seeds = {
        name: seed + index * 1000 for index, name in enumerate("ABCD", start=1)
    }
    try:
        for name in "ABCD":
            overrides = (
                {bottleneck_next_hop: bottleneck_bits_per_second}
                if name == "B"
                else None
            )
            router = build_router_from_ini(
                router_config_dir / f"router{name}.ini",
                capacity_overrides_bits_per_second=overrides,
                seed_override=router_seeds[name],
            )
            routers.append(router)

        router_b = routers[1]
        if router_b.virtual_address != 2:
            raise ValueError("routerB.ini must configure virtual address 2")
        if bottleneck_next_hop not in router_b.neighboring_sockets:
            raise ValueError("the bottleneck next hop must be a Router B neighbor")
        for router in routers:
            if router.loss_chance != 0 or any(router.link_loss.values()):
                raise ValueError(
                    "Track C comparison requires injected random loss to be zero"
                )
            if router is not router_b and (
                router.outbound_capacity or router.outbound_capacity_bits_per_second
            ):
                raise ValueError(
                    "Track C comparison allows a bottleneck only on Router B's "
                    "configured next hop"
                )
        if router_b.outbound_capacity:
            raise ValueError(
                "Router B must not have a packets-per-second bottleneck in this run"
            )
        if set(router_b.outbound_capacity_bits_per_second) != {bottleneck_next_hop}:
            raise ValueError(
                "Router B must have only the configured Track C bit-rate bottleneck"
            )

        host_a = build_host_from_ini(host_a_config)
        host_b = build_host_from_ini(host_b_config)
        if probe_timeout_seconds is not None:
            host_a.probe_timeout = probe_timeout_seconds

        router_logger = logging.getLogger(f"netlog.router-{router_b.virtual_address}")
        previous_router_level = router_logger.level
        previous_router_propagate = router_logger.propagate
        network_logger.setLevel(logging.ERROR)
        router_logger.setLevel(logging.WARNING)
        router_logger.propagate = False
        capture = _OverloadCapture()
        router_logger.addHandler(capture)

        for router in routers:
            router.start()
        host_b.start()

        started_at = time.monotonic()

        if mode == "fixed":
            probe_results = host_a.run_fixed_rate(
                destination=5,
                rate=fixed_rate_pps,
                duration=duration_seconds,
                output=probe_path,
                packet_size_bytes=packet_size_bytes,
            )
            run_rates = _fixed_rate_samples(
                duration_seconds,
                fixed_rate_pps,
                control_interval_seconds,
            )
        else:
            sender = AIMDSender(
                host_a,
                destination=5,
                duration=duration_seconds,
                initial_rate_pps=aimd_initial_rate_pps,
                min_rate_pps=aimd_min_rate_pps,
                max_rate_pps=aimd_max_rate_pps,
                additive_increase_pps=additive_increase_pps,
                multiplicative_decrease_factor=multiplicative_decrease_factor,
                control_interval_s=control_interval_seconds,
                probe_timeout_s=probe_timeout_seconds,
                max_silent_intervals=max_silent_intervals,
                packet_size_bytes=packet_size_bytes,
            )
            probe_results = sender.run(probe_path, rate_path)
            run_rates = [
                {
                    "elapsed_seconds": sample.elapsed_seconds,
                    "rate_pps": sample.rate_pps,
                    "successful_replies": sample.successful_replies,
                    "timeouts": sample.timeouts,
                    "pending_probes": sample.pending_probes,
                    "event": sample.event,
                }
                for sample in sender.rate_samples
            ]

        run_rates = _measure_interval_rates(
            run_rates,
            probe_results,
            started_at=started_at,
            duration_seconds=duration_seconds,
        )
        summary = summarize_probe_csv(
            probe_path,
            duration_seconds=duration_seconds,
            overload_drop_count=router_b.overload_drops,
            packet_size_bytes=packet_size_bytes,
        )
        summary.update(
            {
                "mode": mode,
                "repetition": repetition,
                "status": "success",
                "seed": seed,
                "router_seeds": json.dumps(router_seeds, sort_keys=True),
                "configured_rate_pps": (
                    fixed_rate_pps if mode == "fixed" else aimd_initial_rate_pps
                ),
                "bottleneck_bits_per_second": bottleneck_bits_per_second,
            }
        )
        rate_rows = [
            {
                "mode": mode,
                "repetition": repetition,
                **sample,
            }
            for sample in run_rates
        ]
        overload_rows = [
            {
                "mode": mode,
                "repetition": repetition,
                "elapsed_seconds": event_time - started_at,
                "event": "overload_drop",
            }
            for event_time in capture.timestamps
        ]
        return summary, rate_rows, overload_rows
    finally:
        if capture is not None and router_logger is not None:
            router_logger.removeHandler(capture)
        if previous_router_level is not None and router_logger is not None:
            router_logger.setLevel(previous_router_level)
        if previous_router_propagate is not None and router_logger is not None:
            router_logger.propagate = previous_router_propagate
        network_logger.setLevel(previous_network_level)
        if host_a is not None:
            host_a.shutdown()
        if host_b is not None:
            host_b.shutdown()
        for router in routers:
            router.shutdown()


def run_track_c_comparison(
    output_directory: str | Path = Path("results/track-c"),
    *,
    router_config_dir: str | Path | None = None,
    host_a_config: str | Path | None = None,
    host_b_config: str | Path | None = None,
    duration_seconds: float = DEFAULT_DURATION_SECONDS,
    repetitions: int = DEFAULT_REPETITIONS,
    packet_size_bytes: int = DEFAULT_PACKET_SIZE_BYTES,
    bottleneck_bits_per_second: float = DEFAULT_BOTTLENECK_BITS_PER_SECOND,
    fixed_rate_pps: float = DEFAULT_FIXED_RATE_PPS,
    aimd_initial_rate_pps: float = DEFAULT_INITIAL_RATE_PPS,
    aimd_min_rate_pps: float = DEFAULT_MIN_RATE_PPS,
    aimd_max_rate_pps: float = DEFAULT_MAX_RATE_PPS,
    additive_increase_pps: float = DEFAULT_ADDITIVE_INCREASE_PPS,
    multiplicative_decrease_factor: float = (DEFAULT_MULTIPLICATIVE_DECREASE_FACTOR),
    control_interval_seconds: float = DEFAULT_CONTROL_INTERVAL_S,
    max_silent_intervals: int = DEFAULT_MAX_SILENT_INTERVALS,
    probe_timeout_seconds: float | None = None,
    bottleneck_next_hop: int = DEFAULT_BOTTLENECK_NEXT_HOP,
    seed: int = 0,
) -> dict[str, object]:
    """Run at least three fixed-rate and three AIMD experiments.

    Both modes use the same path, serialized packet size, bottleneck,
    propagation delays, and duration. Results include per-run probe CSVs,
    summary and time-series CSVs, a JSON report, and a rate/overload plot.
    """
    if (
        not isinstance(duration_seconds, (int, float))
        or isinstance(duration_seconds, bool)
        or not math.isfinite(duration_seconds)
        or duration_seconds <= 0
    ):
        raise ValueError("duration_seconds must be finite and positive")
    if (
        not isinstance(repetitions, int)
        or isinstance(repetitions, bool)
        or repetitions < 3
    ):
        raise ValueError("repetitions must be an integer of at least three")
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise ValueError("seed must be an integer")
    if (
        not isinstance(packet_size_bytes, int)
        or isinstance(packet_size_bytes, bool)
        or not _MIN_PROBE_PACKET_SIZE_BYTES <= packet_size_bytes <= MAX_PACKET_SIZE_B
    ):
        raise ValueError(
            "packet_size_bytes must fit the probe header and ID and be at most "
            f"{MAX_PACKET_SIZE_B}"
        )
    for name, value in (
        ("bottleneck_bits_per_second", bottleneck_bits_per_second),
        ("fixed_rate_pps", fixed_rate_pps),
        ("aimd_initial_rate_pps", aimd_initial_rate_pps),
        ("aimd_min_rate_pps", aimd_min_rate_pps),
        ("aimd_max_rate_pps", aimd_max_rate_pps),
        ("additive_increase_pps", additive_increase_pps),
        ("control_interval_seconds", control_interval_seconds),
    ):
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(value)
            or value <= 0
        ):
            raise ValueError(f"{name} must be finite and positive")
    if (
        not isinstance(multiplicative_decrease_factor, (int, float))
        or isinstance(multiplicative_decrease_factor, bool)
        or not math.isfinite(multiplicative_decrease_factor)
        or not 0 < multiplicative_decrease_factor < 1
    ):
        raise ValueError(
            "multiplicative_decrease_factor must be finite and strictly between 0 and 1"
        )
    if probe_timeout_seconds is not None and (
        not isinstance(probe_timeout_seconds, (int, float))
        or isinstance(probe_timeout_seconds, bool)
        or not math.isfinite(probe_timeout_seconds)
        or probe_timeout_seconds <= 0
    ):
        raise ValueError("probe_timeout_seconds must be finite and positive")
    effective_probe_timeout_seconds = (
        DEFAULT_PROBE_TIMEOUT_S
        if probe_timeout_seconds is None
        else probe_timeout_seconds
    )
    if not 0 < aimd_min_rate_pps <= aimd_initial_rate_pps <= aimd_max_rate_pps:
        raise ValueError("AIMD rates must satisfy 0 < min <= initial <= max")
    if (
        not isinstance(max_silent_intervals, int)
        or isinstance(max_silent_intervals, bool)
        or max_silent_intervals < 1
    ):
        raise ValueError("max_silent_intervals must be a positive integer")
    if (
        not isinstance(bottleneck_next_hop, int)
        or isinstance(bottleneck_next_hop, bool)
        or not 0 <= bottleneck_next_hop <= 0xFFFF
    ):
        raise ValueError("bottleneck_next_hop must be an integer from 0 to 65535")

    service_rate_pps = bottleneck_bits_per_second / (packet_size_bytes * 8)
    if fixed_rate_pps <= service_rate_pps:
        raise ValueError("fixed_rate_pps must exceed the bottleneck service rate")
    if aimd_initial_rate_pps >= service_rate_pps:
        raise ValueError("aimd_initial_rate_pps must start below the service rate")

    module_directory = Path(__file__).resolve().parent
    router_config_dir = (
        Path(router_config_dir)
        if router_config_dir is not None
        else module_directory / "router configurations"
    )
    host_a_config = (
        Path(host_a_config)
        if host_a_config is not None
        else module_directory / "host configurations" / "hostA.ini"
    )
    host_b_config = (
        Path(host_b_config)
        if host_b_config is not None
        else module_directory / "host configurations" / "hostB.ini"
    )
    output_directory = Path(output_directory)
    summaries = []
    rate_rows = []
    overload_rows = []

    for mode in ("fixed", "aimd"):
        for repetition in range(1, repetitions + 1):
            run_seed = seed + repetition - 1
            run_started = time.perf_counter()
            try:
                summary, samples, overloads = _run_single_experiment(
                    mode=mode,
                    repetition=repetition,
                    seed=run_seed,
                    run_directory=output_directory / mode / f"run-{repetition}",
                    router_config_dir=router_config_dir,
                    host_a_config=host_a_config,
                    host_b_config=host_b_config,
                    duration_seconds=duration_seconds,
                    packet_size_bytes=packet_size_bytes,
                    bottleneck_bits_per_second=bottleneck_bits_per_second,
                    fixed_rate_pps=fixed_rate_pps,
                    aimd_initial_rate_pps=aimd_initial_rate_pps,
                    aimd_min_rate_pps=aimd_min_rate_pps,
                    aimd_max_rate_pps=aimd_max_rate_pps,
                    additive_increase_pps=additive_increase_pps,
                    multiplicative_decrease_factor=multiplicative_decrease_factor,
                    control_interval_seconds=control_interval_seconds,
                    max_silent_intervals=max_silent_intervals,
                    probe_timeout_seconds=effective_probe_timeout_seconds,
                    bottleneck_next_hop=bottleneck_next_hop,
                )
                summary["elapsed_wall_seconds"] = time.perf_counter() - run_started
            except (OSError, RuntimeError, ValueError) as error:
                summary = {
                    "mode": mode,
                    "repetition": repetition,
                    "status": "failed",
                    "seed": run_seed,
                    "router_seeds": json.dumps(
                        {
                            name: run_seed + index * 1000
                            for index, name in enumerate("ABCD", start=1)
                        },
                        sort_keys=True,
                    ),
                    "elapsed_wall_seconds": time.perf_counter() - run_started,
                    "failure": f"{type(error).__name__}: {error}",
                }
                samples, overloads = [], []
            summaries.append(summary)
            rate_rows.extend(samples)
            overload_rows.extend(overloads)

    summary_fields = (
        "mode",
        "repetition",
        "status",
        "seed",
        "router_seeds",
        "elapsed_wall_seconds",
        "failure",
        "attempted_probes",
        "sent_packets",
        "successful_probes",
        "timeout_count",
        "send_failure_count",
        "packet_delivery_ratio",
        "successful_rtt_mean_seconds",
        "successful_rtt_std_seconds",
        "successful_rtt_min_seconds",
        "successful_rtt_max_seconds",
        "unique_payload_bytes",
        "goodput_bytes_per_second",
        "overload_drop_count",
        "packet_size_bytes",
        "duration_seconds",
        "bottleneck_bits_per_second",
        "configured_rate_pps",
    )
    rate_fields = (
        "mode",
        "repetition",
        "elapsed_seconds",
        "rate_pps",
        "target_rate_pps",
        "successful_replies",
        "timeouts",
        "pending_probes",
        "event",
    )
    overload_fields = ("mode", "repetition", "elapsed_seconds", "event")
    summary_path = _write_csv(
        output_directory / "summary.csv",
        summary_fields,
        summaries,
    )
    rate_path = _write_csv(
        output_directory / "rate-timeseries.csv",
        rate_fields,
        rate_rows,
    )
    overload_path = _write_csv(
        output_directory / "overload-events.csv",
        overload_fields,
        overload_rows,
    )
    plot_path = (
        plot_track_c_comparison(
            rate_path,
            overload_path,
            output_directory / "rate-overload.png",
        )
        if rate_rows
        else None
    )
    config = {
        "topology": "Host A -> Router A -> Router B -> Router D -> Host B",
        "bottleneck_link": "Router B -> Router D",
        "duration_seconds": duration_seconds,
        "repetitions_per_mode": repetitions,
        "base_seed": seed,
        "seed_policy": (
            "same seed per repetition across modes; each router uses "
            "run seed + 1000 * router index"
        ),
        "packet_size_bytes": packet_size_bytes,
        "bottleneck_bits_per_second": bottleneck_bits_per_second,
        "injected_random_loss": False,
        "fixed_rate_pps": fixed_rate_pps,
        "aimd_initial_rate_pps": aimd_initial_rate_pps,
        "aimd_min_rate_pps": aimd_min_rate_pps,
        "aimd_max_rate_pps": aimd_max_rate_pps,
        "additive_increase_pps": additive_increase_pps,
        "multiplicative_decrease_factor": multiplicative_decrease_factor,
        "control_interval_seconds": control_interval_seconds,
        "max_silent_intervals": max_silent_intervals,
        "probe_timeout_seconds": effective_probe_timeout_seconds,
        "response_drain_seconds": effective_probe_timeout_seconds + 0.25,
        "goodput_interval": "sender duration; response drain excluded",
        "response_fraction_denominator": (
            "probes sent; local send failures are reported separately"
        ),
        "successful_rtt_definition": (
            "monotonic send time to matching echo reply; successful probes only"
        ),
        "random_loss_note": (
            "injected random loss disabled; router seeds recorded but do not "
            "alter this condition"
        ),
    }
    aggregate_rows = _aggregate_runs(summaries)
    report_path = output_directory / "summary.json"
    report_path.write_text(
        json.dumps(
            {
                "configuration": config,
                "runs": summaries,
                "aggregates": aggregate_rows,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    aggregate_path = _write_csv(
        output_directory / "aggregate-summary.csv",
        (
            "mode",
            "completed_runs",
            "failed_runs",
            "response_fraction_mean",
            "response_fraction_std",
            "response_fraction_min",
            "response_fraction_max",
            "successful_rtt_mean_across_runs_seconds",
            "successful_rtt_std_across_runs_seconds",
            "successful_rtt_min_across_runs_seconds",
            "successful_rtt_max_across_runs_seconds",
            "timeout_count_mean",
            "timeout_count_std",
            "timeout_count_min",
            "timeout_count_max",
        ),
        aggregate_rows,
    )
    return {
        "output_directory": str(output_directory),
        "summary_csv": str(summary_path),
        "summary_json": str(report_path),
        "rate_csv": str(rate_path),
        "overload_events_csv": str(overload_path),
        "aggregate_csv": str(aggregate_path),
        "plot": str(plot_path) if plot_path is not None else None,
        "runs": summaries,
    }


def _positive_float(value: str) -> float:
    """Parse a finite positive float for the command-line interface."""
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise argparse.ArgumentTypeError("must be finite and positive")
    return result


def _positive_int(value: str) -> int:
    """Parse a positive integer for the command-line interface."""
    result = int(value)
    if result < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return result


def _decrease_factor(value: str) -> float:
    """Parse a multiplicative decrease factor strictly between zero and one."""
    result = _positive_float(value)
    if result >= 1:
        raise argparse.ArgumentTypeError("must be strictly between 0 and 1")
    return result


def main(argv: Sequence[str] | None = None) -> int:
    """Run the repeated Track C comparison from command-line settings."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("results/track-c"))
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--duration", type=_positive_float, default=60.0)
    parser.add_argument("--repetitions", type=_positive_int, default=3)
    parser.add_argument("--packet-size", type=_positive_int, default=1000)
    parser.add_argument("--bottleneck-bps", type=_positive_float, default=800000)
    parser.add_argument("--fixed-rate", type=_positive_float, default=120)
    parser.add_argument("--aimd-initial-rate", type=_positive_float, default=20)
    parser.add_argument("--aimd-min-rate", type=_positive_float, default=5)
    parser.add_argument("--aimd-max-rate", type=_positive_float, default=150)
    parser.add_argument(
        "--additive-increase",
        type=_positive_float,
        default=DEFAULT_ADDITIVE_INCREASE_PPS,
    )
    parser.add_argument(
        "--multiplicative-decrease-factor",
        type=_decrease_factor,
        default=DEFAULT_MULTIPLICATIVE_DECREASE_FACTOR,
    )
    parser.add_argument("--control-interval", type=_positive_float, default=1)
    parser.add_argument("--max-silent-intervals", type=_positive_int, default=3)
    parser.add_argument("--probe-timeout", type=_positive_float)
    args = parser.parse_args(argv)
    try:
        report = run_track_c_comparison(
            args.output,
            seed=args.seed,
            duration_seconds=args.duration,
            repetitions=args.repetitions,
            packet_size_bytes=args.packet_size,
            bottleneck_bits_per_second=args.bottleneck_bps,
            fixed_rate_pps=args.fixed_rate,
            aimd_initial_rate_pps=args.aimd_initial_rate,
            aimd_min_rate_pps=args.aimd_min_rate,
            aimd_max_rate_pps=args.aimd_max_rate,
            additive_increase_pps=args.additive_increase,
            multiplicative_decrease_factor=args.multiplicative_decrease_factor,
            control_interval_seconds=args.control_interval,
            max_silent_intervals=args.max_silent_intervals,
            probe_timeout_seconds=args.probe_timeout,
        )
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
