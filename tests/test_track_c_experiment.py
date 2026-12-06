"""Tests for the repeated Track C comparison workflow."""

import csv
import json
import logging

import pytest

from src.simulator.host import HEADER_SIZE
from src.simulator.track_c_experiment import run_track_c_comparison


def test_track_c_comparison_runs_three_repetitions_with_matching_packet_sizes(
    tmp_path,
):
    """Run both senders repeatedly and export the comparison artifacts."""
    output = tmp_path / "track-c"
    network_logger = logging.getLogger("netlog")
    router_logger = logging.getLogger("netlog.router-2")
    previous_levels = (network_logger.level, router_logger.level)
    previous_propagate = router_logger.propagate
    network_logger = logging.getLogger("netlog")
    router_logger = logging.getLogger("netlog.router-2")
    previous_levels = (network_logger.level, router_logger.level)
    previous_propagate = router_logger.propagate
    report = run_track_c_comparison(
        output,
        duration_seconds=0.15,
        repetitions=3,
        packet_size_bytes=1000,
        bottleneck_bits_per_second=800_000,
        fixed_rate_pps=120,
        aimd_initial_rate_pps=20,
        control_interval_seconds=0.05,
        probe_timeout_seconds=0.25,
    )

    runs = report["runs"]
    assert len(runs) == 6
    assert [run["mode"] for run in runs].count("fixed") == 3
    assert [run["mode"] for run in runs].count("aimd") == 3
    assert all(run["packet_size_bytes"] == 1000 for run in runs)
    assert all(run["duration_seconds"] == 0.15 for run in runs)
    assert (network_logger.level, router_logger.level) == previous_levels
    assert router_logger.propagate is previous_propagate
    assert (network_logger.level, router_logger.level) == previous_levels
    assert router_logger.propagate is previous_propagate
    fixed_runs = [run for run in runs if run["mode"] == "fixed"]
    aimd_runs = [run for run in runs if run["mode"] == "aimd"]
    assert all(run["successful_probes"] > 0 for run in runs)
    assert sum(run["overload_drop_count"] for run in fixed_runs) > 0
    assert all(run["overload_drop_count"] == 0 for run in aimd_runs)
    assert all(
        (output / mode / f"run-{repetition}" / "probes.csv").is_file()
        for mode in ("fixed", "aimd")
        for repetition in range(1, 4)
    )
    assert all(
        (output / name).is_file()
        for name in (
            "summary.csv",
            "summary.json",
            "rate-timeseries.csv",
            "overload-events.csv",
            "rate-overload.png",
        )
    )
    with (output / "summary.json").open(encoding="utf-8") as file:
        summary = json.load(file)
    assert summary["configuration"]["probe_timeout_seconds"] == 0.25
    assert summary["configuration"]["response_drain_seconds"] == 0.5
    assert summary["configuration"]["injected_random_loss"] is False
    assert summary["configuration"]["additive_increase_pps"] == 10
    assert summary["configuration"]["multiplicative_decrease_factor"] == 0.85
    with (output / "summary.json").open(encoding="utf-8") as file:
        summary = json.load(file)
    assert summary["configuration"]["probe_timeout_seconds"] == 0.25
    assert summary["configuration"]["response_drain_seconds"] == 0.5

    with (output / "rate-timeseries.csv").open(
        newline="",
        encoding="utf-8",
    ) as file:
        rate_rows = list(csv.DictReader(file))
    for repetition in range(1, 4):
        aimd_rates = [
            row
            for row in rate_rows
            if row["mode"] == "aimd" and row["repetition"] == str(repetition)
        ]
        assert aimd_rates
        assert all(float(row["elapsed_seconds"]) < 0.15 for row in aimd_rates)
        assert float(aimd_rates[0]["target_rate_pps"]) == 20
        assert float(aimd_rates[0]["rate_pps"]) > 0

    for mode in ("fixed", "aimd"):
        with (output / mode / "run-1" / "probes.csv").open(
            newline="",
            encoding="utf-8",
        ) as file:
            rows = list(csv.DictReader(file))
        assert rows
        assert all(
            len(row["payload"].encode("utf-8")) == 1000 - HEADER_SIZE
            for row in rows
        )


def test_track_c_comparison_validates_packet_size_before_rate_calculation(tmp_path):
    """Reject an invalid packet size with the documented validation error."""
    with pytest.raises(ValueError, match="packet_size_bytes"):
        run_track_c_comparison(tmp_path, packet_size_bytes=0)


def test_track_c_comparison_rejects_non_decreasing_factor(tmp_path):
    """Reject factors that do not strictly reduce the sending rate."""
    with pytest.raises(ValueError, match="multiplicative_decrease_factor"):
        run_track_c_comparison(tmp_path, multiplicative_decrease_factor=1)
