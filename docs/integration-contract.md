# Integration contract

**Owner: Mains Mainuddin — issues #16 and #17**

The CLI and orchestration wrapper integrate Mainuddin's congestion controllers
with Henry's simulator and Adrian's telemetry. The interfaces below define the
coordination contract used by the experiment runner.

## Required public interfaces

| Package | Interface | Required behavior |
|---|---|---|
| src.simulator | Link | Configure bandwidth bits/s, one-way delay seconds, buffer packets, ECN fraction |
| src.simulator | TrafficGenerator | Configure flows, independent controller factory, starts, background bytes/s, packet bytes; expose flows with start_time |
| src.simulator | Scheduler | Configure link, seed, loss probability, jitter; run(traffic, duration, recorder) returns the observer |
| src.telemetry | MetricsRecorder | Observe the simulator without changing state; expose summary() |
| src.telemetry | ExperimentLogger | Capture recorder and optional metadata; write_csv(path) and write_json(path) return paths |
| src.telemetry.plot | plot_results | Optional plotting delegation; return output paths for an input CSV |

`src.integration.Simulation` supplies only orchestration: instantiate
the observer and scheduler, pass the traffic and duration to the scheduler, and
return its recorder. It does not schedule packets or calculate metrics.

The integration readiness check lists missing public factories. It does not
replace them with fallback simulation or telemetry implementations. CLI help and input validation work independently. Running a valid experiment
requires all of the public implementations listed above.

## Output contract used by the acceptance test

- summary.duration: simulated seconds.
- summary.fairness: final Jain's index.
- summary.total_throughput_bytes_per_second: total delivered rate.
- summary.flows: mapping by flow ID with throughput and bytes_acked.
- CSV: nonempty rows with flow_id and bytes_acked (and planned time-series metrics).
- JSON: summary.flows keyed by string flow ID with matching bytes_acked.

Confirm the distinction between interval and cumulative throughput/fairness with
Adrian before final integration.

## Completion checklist

- [x] Henry exposes the link, traffic generator, and scheduler APIs.
- [x] Adrian exposes the recorder and logger APIs.
- [x] Confirm the constructor, feedback, observer, and output contracts together.
- [x] Adapt the integration wiring to the agreed implementations.
- [x] Run the CLI with five flows for 30 simulated seconds.
- [ ] Run both real controller cases in tests/test_integration.py without skips.
- [x] Require fairness >= 0.9, positive throughput for every flow, matching nonempty
  CSV/JSON, capacity compliance, and execution under 30 wall-clock seconds.
- [x] Validate optional plotting when Adrian's plotting API is ready.

Recording doubles in CLI unit tests verify delegation only; the network and
telemetry tests provide end-to-end coverage of the implemented APIs.
