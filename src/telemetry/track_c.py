"""Metrics and plots for real-host Track C congestion-control experiments."""

import csv
import math
from collections import defaultdict
from pathlib import Path


def summarize_probe_csv(
    path: str | Path,
    *,
    duration_seconds: float,
    overload_drop_count: int,
    packet_size_bytes: int,
) -> dict[str, int | float]:
    """Compute delivery, unique-payload goodput, and overload metrics.

    Only successful, unique payloads count as useful data. Send failures are
    excluded from the delivery-ratio denominator because they were not sent.
    Goodput is divided by the configured sending duration; response drain time
    is not included.
    """
    if not math.isfinite(duration_seconds) or duration_seconds <= 0:
        raise ValueError("duration_seconds must be finite and positive")
    if (
        not isinstance(overload_drop_count, int)
        or isinstance(overload_drop_count, bool)
        or overload_drop_count < 0
    ):
        raise ValueError("overload_drop_count must be a non-negative integer")
    if (
        not isinstance(packet_size_bytes, int)
        or isinstance(packet_size_bytes, bool)
        or packet_size_bytes < 1
    ):
        raise ValueError("packet_size_bytes must be a positive integer")

    with Path(path).open(newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)
        required = {"payload", "status"}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError("probe CSV must contain payload and status columns")
        rows = list(reader)

    valid_statuses = {"success", "timeout", "send_failed"}
    if any(row["status"] not in valid_statuses for row in rows):
        raise ValueError("probe CSV contains an unknown status")
    sent_packets = sum(row["status"] != "send_failed" for row in rows)
    successful_rows = [row for row in rows if row["status"] == "success"]
    successful_payloads = {row["payload"] for row in successful_rows}
    if any(not payload for payload in successful_payloads):
        raise ValueError("successful probes must contain a payload")
    try:
        successful_rtts = [float(row["rtt_seconds"]) for row in successful_rows]
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(
            "successful probes must contain a valid rtt_seconds value"
        ) from error
    if any(not math.isfinite(rtt) or rtt < 0 for rtt in successful_rtts):
        raise ValueError("successful probe RTTs must be finite and non-negative")

    unique_payload_bytes = sum(
        len(payload.encode("utf-8")) for payload in successful_payloads
    )
    successful_probes = len(successful_payloads)
    timeout_count = sum(row["status"] == "timeout" for row in rows)
    send_failure_count = sum(row["status"] == "send_failed" for row in rows)
    rtt_mean = sum(successful_rtts) / len(successful_rtts) if successful_rtts else 0.0
    rtt_std = (
        math.sqrt(
            sum((rtt - rtt_mean) ** 2 for rtt in successful_rtts) / len(successful_rtts)
        )
        if successful_rtts
        else 0.0
    )
    return {
        "attempted_probes": len(rows),
        "sent_packets": sent_packets,
        "successful_probes": successful_probes,
        "timeout_count": timeout_count,
        "send_failure_count": send_failure_count,
        "packet_delivery_ratio": (
            successful_probes / sent_packets if sent_packets else 0.0
        ),
        "successful_rtt_mean_seconds": rtt_mean,
        "successful_rtt_std_seconds": rtt_std,
        "successful_rtt_min_seconds": min(successful_rtts, default=0.0),
        "successful_rtt_max_seconds": max(successful_rtts, default=0.0),
        "unique_payload_bytes": unique_payload_bytes,
        "goodput_bytes_per_second": unique_payload_bytes / duration_seconds,
        "overload_drop_count": overload_drop_count,
        "packet_size_bytes": packet_size_bytes,
        "duration_seconds": duration_seconds,
    }


def plot_track_c_comparison(
    rate_path: str | Path,
    overload_path: str | Path,
    output_path: str | Path,
) -> Path:
    """Plot sender rates and cumulative router overload drops on shared time.

    Rate CSV columns are ``mode``, ``repetition``, ``elapsed_seconds``, and
    ``rate_pps``. Overload CSV columns are ``mode``, ``repetition``,
    ``elapsed_seconds``, and ``event``.
    """
    rate_file = Path(rate_path)
    with rate_file.open(newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)
        required = {"mode", "repetition", "elapsed_seconds", "rate_pps"}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError("rate CSV is missing required columns")
        rate_rows = list(reader)
    if not rate_rows:
        raise ValueError("rate CSV contains no samples")

    event_file = Path(overload_path)
    with event_file.open(newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)
        required = {"mode", "repetition", "elapsed_seconds", "event"}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError("overload CSV is missing required columns")
        event_rows = list(reader)

    rates: dict[tuple[str, str], list[tuple[float, float]]] = defaultdict(list)
    events: dict[tuple[str, str], list[float]] = defaultdict(list)
    for row in rate_rows:
        elapsed = float(row["elapsed_seconds"])
        rate = float(row["rate_pps"])
        if not math.isfinite(elapsed) or elapsed < 0:
            raise ValueError("rate sample times must be finite and non-negative")
        if not math.isfinite(rate) or rate < 0:
            raise ValueError("sender rates must be finite and non-negative")
        rates[(row["mode"], row["repetition"])].append((elapsed, rate))
    for row in event_rows:
        elapsed = float(row["elapsed_seconds"])
        if not math.isfinite(elapsed) or elapsed < 0:
            raise ValueError("overload event times must be finite and non-negative")
        if row["event"] == "overload_drop":
            events[(row["mode"], row["repetition"])].append(elapsed)

    import matplotlib

    matplotlib.use("Agg")
    from matplotlib import pyplot as plt

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    figure, rate_axis = plt.subplots()
    event_axis = rate_axis.twinx()
    for (mode, repetition), samples in sorted(rates.items()):
        samples.sort()
        rate_axis.plot(
            [sample[0] for sample in samples],
            [sample[1] for sample in samples],
            label=f"{mode} run {repetition}",
        )
    for (mode, repetition), event_times in sorted(events.items()):
        if not event_times:
            continue
        event_times.sort()
        event_axis.step(
            [0.0, *event_times],
            [0, *range(1, len(event_times) + 1)],
            where="post",
            linestyle=":",
            label=f"{mode} run {repetition} overloads",
        )

    rate_axis.set(
        title="Track C sender rates and router overload drops",
        xlabel="Elapsed sending time (seconds)",
        ylabel="Observed sender rate (packets/second)",
    )
    event_axis.set_ylabel("Cumulative overload drops")
    rate_axis.grid(True, alpha=0.25)
    handles, labels = rate_axis.get_legend_handles_labels()
    event_handles, event_labels = event_axis.get_legend_handles_labels()
    if handles or event_handles:
        rate_axis.legend(handles + event_handles, labels + event_labels)
    figure.tight_layout()
    figure.savefig(output)
    plt.close(figure)
    return output
