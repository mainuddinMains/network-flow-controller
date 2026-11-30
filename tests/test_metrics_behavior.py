"""Fairness, structured exports, and plotting behavior."""

import csv
import json

import pytest

from src.telemetry import ExperimentLogger, MetricsRecorder, jains_fairness
from src.telemetry.plot import plot_results


@pytest.mark.parametrize(
    "values, expected",
    [
        ([10, 10, 10], 1),
        ([1, 3], 0.8),
        ([100], 1),
        ([0, 0], 1),
        ([1e300, 1e300], 1),
        ([0, 10], 0.5),
    ],
)
def test_fairness_handles_equal_unequal_and_zero_rates(values, expected):
    """Check fairness for equal, unequal, zero, and large finite rates."""
    assert jains_fairness(values) == pytest.approx(expected)


def test_fairness_rejects_empty_rates():
    """Reject fairness calculations without any flow observations."""
    with pytest.raises(ValueError):
        jains_fairness([])


@pytest.mark.parametrize("values", [[-1, 2], [float("nan")], [float("inf")]])
def test_fairness_rejects_invalid_rates(values):
    """Reject undefined or negative throughput measurements."""
    with pytest.raises(ValueError):
        jains_fairness(values)


def _record(recorder, flow_id=0, time=1, bytes_acked=3000):
    feedback = {
        "rtt": 0.1,
        "bytes_acked": bytes_acked,
        "packets_sent": 10,
        "packets_dropped": 1,
    }
    original = feedback.copy()
    recorder.record(time, flow_id, feedback, interval=1)
    assert feedback == original


def test_metrics_units_counters_and_snapshot_isolation():
    """Compute documented units and keep snapshots detached from stored rows."""
    recorder = MetricsRecorder()
    _record(recorder)
    snapshot = recorder.snapshot()
    assert snapshot[0]["throughput"] == 3000
    assert snapshot[0]["rtt"] == 100
    assert snapshot[0]["loss"] == 10
    snapshot[0]["throughput"] = 0
    assert recorder.snapshot()[0]["throughput"] == 3000
    with pytest.raises(TypeError):
        recorder.history[0]["throughput"] = 0
    assert recorder.summary()["fairness"] == 1
    assert recorder.summary()["flows"][0]["bytes_acked"] == 3000


def test_summary_uses_recorded_rates_for_fairness():
    """Summarize cumulative throughput and fairness across recorded flows."""
    recorder = MetricsRecorder()
    _record(recorder, 0, time=2, bytes_acked=6000)
    _record(recorder, 1, time=2, bytes_acked=3000)
    summary = recorder.summary()
    assert summary["flows"][0]["throughput"] == 6000
    assert summary["flows"][1]["throughput"] == 3000
    assert summary["fairness"] == pytest.approx(0.9)
    assert summary["total_throughput_bytes_per_second"] == 9000


def test_csv_and_json_export_current_recorder_schema(tmp_path):
    """Write parseable rows and aggregate values from the current API."""
    recorder = MetricsRecorder()
    _record(recorder)
    logger = ExperimentLogger(recorder, {"seed": 123})
    csv_path = logger.write_csv(tmp_path / "nested" / "run.csv")
    json_path = logger.write_json(tmp_path / "nested" / "run.json")
    with csv_path.open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    payload = json.loads(json_path.read_text())
    assert len(rows) == 1
    assert float(rows[0]["throughput"]) == 3000
    assert float(rows[0]["rtt"]) == 100
    assert payload["summary"]["flows"]["0"]["bytes_acked"] == 3000
    assert payload["metadata"]["seed"] == 123
    assert payload["flows"]["0"]["throughput"] == 3000


def test_empty_export_is_parseable_and_has_empty_summary(tmp_path):
    """Export no fabricated observations for an empty recorder."""
    recorder = MetricsRecorder()
    logger = ExperimentLogger(recorder)
    csv_path = logger.write_csv(tmp_path / "empty.csv")
    json_path = logger.write_json(tmp_path / "empty.json")
    assert csv_path.read_text() == ""
    payload = json.loads(json_path.read_text())
    assert payload["summary"]["flows"] == {}
    assert payload["summary"]["fairness"] == 1.0


def test_plotting_produces_three_pngs(tmp_path, monkeypatch):
    """Generate image artifacts from the documented plotting CSV schema."""
    monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / "matplotlib"))
    source = tmp_path / "plot-input.csv"
    with source.open("w", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["time", "flow_id", "throughput", "queue_depth", "fairness"],
        )
        writer.writeheader()
        writer.writerows(
            [
                {
                    "time": 1,
                    "flow_id": 0,
                    "throughput": 3000,
                    "queue_depth": 4,
                    "fairness": 1,
                },
                {
                    "time": 2,
                    "flow_id": 0,
                    "throughput": 2500,
                    "queue_depth": 2,
                    "fairness": 0.9,
                },
            ]
        )
    outputs = plot_results(source)
    assert {path.name for path in outputs} == {
        "throughput.png",
        "queue.png",
        "fairness.png",
    }
    assert all(path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n") for path in outputs)


@pytest.mark.parametrize(
    "contents",
    [
        "time,flow_id\n1,0\n",
        "time,flow_id,throughput,queue_depth,fairness\n",
        "time,flow_id,throughput,queue_depth,fairness\nnan,0,1,0,1\n",
        "time,flow_id,throughput,queue_depth,fairness\n1,0\n",
        "time,flow_id,throughput,queue_depth,fairness\n1,invalid,1,0,1\n",
    ],
)
def test_plotting_rejects_invalid_csv(tmp_path, contents):
    """Report incomplete, empty, and nonfinite telemetry inputs."""
    source = tmp_path / "bad.csv"
    source.write_text(contents)
    with pytest.raises(ValueError):
        plot_results(source)
