"""Behavior checks for the current discrete-event simulator interfaces."""

import pytest

from src.algorithm import AIMDController
from src.integration import Simulation
from src.simulator import Link, Scheduler, TrafficGenerator
from src.telemetry import MetricsRecorder


@pytest.mark.parametrize(
    "kwargs",
    [
        {"bandwidth": 0},
        {"bandwidth": float("inf")},
        {"propagation_delay": -1},
        {"buffer_size": 0},
        {"ecn_threshold": 1.1},
    ],
)
def test_invalid_link_configuration_is_rejected(kwargs):
    """Reject physical configurations with undefined service or queue sizes."""
    config = {
        "bandwidth": 8_000,
        "propagation_delay": 0.1,
        "buffer_size": 2,
    }
    config.update(kwargs)
    with pytest.raises(ValueError):
        Link(**config)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"n_flows": 0},
        {"packet_bytes": 0},
        {"background_bytes_per_second": -1},
        {"n_flows": 2, "start_times": [0]},
        {"n_flows": 2, "start_times": [0, -1]},
        {"n_flows": 2, "start_times": [0, float("nan")]},
    ],
)
def test_invalid_traffic_configuration_is_rejected(kwargs):
    """Reject invalid flow counts, activation schedules, and traffic rates."""
    config = {"n_flows": 1, "controller_factory": AIMDController}
    config.update(kwargs)
    with pytest.raises(ValueError):
        TrafficGenerator(**config)


def test_flow_controllers_are_independent():
    """Create one independent congestion controller for every flow."""
    traffic = TrafficGenerator(3, AIMDController)
    assert len({id(flow.controller) for flow in traffic.flows.values()}) == 3

    shared = AIMDController()
    with pytest.raises(ValueError, match="new controller"):
        TrafficGenerator(2, lambda: shared)
    with pytest.raises(ValueError, match="new controller"):
        TrafficGenerator(1, lambda: None)


def test_simulation_delivers_required_controller_feedback():
    """Pass scheduler feedback to each controller while recording observations."""
    seen = []

    class CheckingController(AIMDController):
        """Check feedback fields before applying the baseline control policy."""

        def step(self, feedback):
            """Record the received values and perform the normal controller step."""
            assert {"rtt", "loss", "ecn", "bytes_acked"} <= feedback.keys()
            seen.append(dict(feedback))
            return super().step(feedback)

    recorder = Simulation(
        Link(10_000_000, 0.02, 100),
        TrafficGenerator(1, CheckingController),
    ).run(0.3)
    assert len(seen) > 1
    assert any(feedback["bytes_acked"] > 0 for feedback in seen)
    assert len(recorder.history) == len(seen)


def test_seeded_loss_and_jitter_are_reproducible():
    """Repeat an experiment exactly without using global random state."""

    def run(seed):
        simulation = Simulation(
            Link(10_000_000, 0.02, 10),
            TrafficGenerator(3, AIMDController),
            seed=seed,
            loss_probability=0.05,
            jitter=0.001,
        )
        return simulation.run(1).history

    assert run(42) == run(42)
    assert run(42) != run(43)


def test_staggered_flows_observe_their_configured_activation_times():
    """Keep inactive flows out of observations until their start times."""
    traffic = TrafficGenerator(3, AIMDController, start_times=[0, 0.5, 2])
    recorder = Simulation(
        Link(10_000_000, 0.02, 100),
        traffic,
    ).run(1)

    flow_one_rows = [row for row in recorder.history if row["flow_id"] == 1]
    assert flow_one_rows
    assert all(row["time"] >= 0.5 for row in flow_one_rows)
    assert all(row["flow_id"] != 2 for row in recorder.history)
    assert 2 not in recorder.summary()["flows"]


def test_link_capacity_bounds_delivered_bytes():
    """Bound delivered bytes by the physical link capacity."""
    simulation = Simulation(
        Link(1_000_000, 0.02, 5),
        TrafficGenerator(3, AIMDController),
        loss_probability=0.05,
        seed=12,
    )
    summary = simulation.run(2).summary()
    assert summary["total_throughput_bytes_per_second"] > 0
    assert sum(flow["bytes_acked"] for flow in summary["flows"].values()) <= 250_000


def test_background_traffic_consumes_link_capacity():
    """Compete for link capacity without creating a controlled data flow."""

    def make_link():
        return Link(1_000_000, 0.02, 100)

    baseline = Simulation(make_link(), TrafficGenerator(2, AIMDController)).run(2)
    background = Simulation(
        make_link(),
        TrafficGenerator(
            2,
            AIMDController,
            background_bytes_per_second=100_000,
        ),
    ).run(2)
    assert len(background.summary()["flows"]) == 2
    assert (
        background.summary()["total_throughput_bytes_per_second"]
        < baseline.summary()["total_throughput_bytes_per_second"]
    )


def test_observer_does_not_change_simulation_results():
    """Use an alternate recorder without changing scheduler observations."""

    class CountingRecorder(MetricsRecorder):
        """Count observations while delegating metric collection."""

        def __init__(self):
            """Initialize the base recorder and observation counter."""
            super().__init__()
            self.calls = 0

        def record(self, *args, **kwargs):
            """Count and delegate each observation."""
            self.calls += 1
            super().record(*args, **kwargs)

    def run(recorder=None):
        return Simulation(
            Link(10_000_000, 0.02, 100),
            TrafficGenerator(2, AIMDController),
            recorder=recorder,
            seed=7,
        ).run(0.5)

    baseline = run()
    observer = CountingRecorder()
    observed = run(observer)
    assert observed is observer
    assert observer.calls > 0
    assert baseline.history == observed.history


def test_total_loss_and_invalid_simulation_settings():
    """Record total loss and reject invalid durations or scheduler settings."""
    recorder = Simulation(
        Link(10_000_000, 0.02, 100),
        TrafficGenerator(2, AIMDController),
        loss_probability=1,
    ).run(0.1)
    assert recorder.history
    assert all(row["bytes_acked"] == 0 for row in recorder.history)
    assert sum(row["packets_dropped"] for row in recorder.history) > 0
    assert recorder.summary()["fairness"] == 1.0

    with pytest.raises(ValueError):
        Simulation(
            Link(10_000_000, 0.02, 100),
            TrafficGenerator(1, AIMDController),
        ).run(0)
    with pytest.raises(ValueError):
        Scheduler(Link(10_000_000, 0.02, 100), jitter=-1)
    with pytest.raises(ValueError):
        Scheduler(Link(10_000_000, 0.02, 100), loss_probability=2)
