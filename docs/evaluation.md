# Evaluation results

These are reproducible observations of the educational bottleneck model. They
are not measurements of a production TCP implementation or a real network.

## Configuration

The baseline comparison uses five simultaneously starting flows, 30 simulated
seconds, a 10 Mbps link, 20 ms one-way propagation, a 100-packet buffer, 1500-byte
payloads, ECN above 50% occupancy, seed 0, and no added random loss or jitter.
The CLI initializes pacing RTT to 41.2 ms. The integration tests also exercise
the public API with its default initial RTT of 40 ms.

```bash
python -m src.simulator --flows 5 --duration 30 --bandwidth 10Mbps --algorithm aimd --seed 0 --output results/aimd
python -m src.simulator --flows 5 --duration 30 --bandwidth 10Mbps --algorithm reno --seed 0 --output results/reno
python -m src.telemetry.plot --input results/aimd/run.csv
```

## Observed results

| Run | Controlled-flow throughput (Mbps) | Summary Jain fairness | Dropped attempts (%) | Lowest flow rate (bytes/s) |
|---|---:|---:|---:|---:|
| AIMD baseline | 7.7248 | 0.998785 | 0.000000 | 187150 |
| Reno model | 7.6104 | 0.999306 | 0.514446 | 183250 |

Both algorithms meet the required fairness threshold of 0.9 and keep every flow
active. Reno has slightly higher fairness here, but lower throughput and more
startup drops. All reported Reno drops occur in feedback intervals between
0.1773 and 0.2397 simulated seconds. Slow-start bursts contribute to this tradeoff;
these results do not establish that Reno always improves the AIMD baseline.

Throughput is the sum of unique payload bytes acknowledged by the end time,
divided by experiment duration and converted to bits/second. Summary fairness
compares each flow's rate over its active duration. Outstanding packets at the
cutoff do not count as acknowledged bytes. Buffer capacity includes the packet
being serialized, and reverse ACK bandwidth is not modeled.

## Staggered traffic with loss and cross-traffic

```bash
python -m src.simulator --flows 3 --duration 30 --start-times 0,5,10 --cross-traffic 1Mbps --loss 0.01 --jitter 2ms --output results/staggered
```

Observed controlled throughput is **6.9244 Mbps**, fairness is **0.989833**, and
controlled transmission loss is **0.927454%**. All three flows deliver payload.
Their cumulative active-duration rates are 306950, 393420, and 346125 bytes/s.
The realized random loss percentage can differ from the configured probability.
The 1 Mbps background source shares the FIFO but is excluded from flow metrics.

## Track C fixed-rate versus tuned AIMD host comparison

The host-based Track C runner was executed for three 60-second repetitions per
mode using the same Host A–Router A–Router B–Router D–Host B path and configured
propagation delays. Router B to Router D used an 800,000 bit/s no-waiting-buffer
bottleneck. With 1,000-byte serialized datagrams, its ideal service rate is
100 packets/s. Injected random loss was disabled. The fixed sender targeted
120 packets/s; AIMD started at 20 packets/s with 5–150 packets/s bounds, a
10 packets/s additive increase, a 0.85 multiplicative decrease factor,
one-second control intervals, and a one-second response timeout.

The sender ran for 60 seconds per repetition. Its response-drain period was
1.25 seconds (the one-second timeout plus 250 ms). Delivery ratio counts probes
sent during the sending interval; goodput is unique successfully echoed payload
bytes divided by 60 seconds, excluding the protocol header and response drain.
Probe payloads were padded to keep the serialized datagram size identical in
both modes. The comparison CSV includes target and observed packet rates;
observed rates are measured in one-second sending windows.
AIMD halves its rate at most once per congestion event: a timeout only
triggers a decrease if its probe was sent at or after the latest decrease.
In AIMD run 1, before the first overload event at 4.1 seconds, successful echo
RTTs ranged from 164 to 364 ms (median 180 ms), so the one-second timeout was
about 2.7 times the largest observed unloaded RTT.

Results from 4 December, with the current AIMD rule:

| Mode | Run | Sent / delivered | Delivery ratio | Unique payload goodput (kB/s) | Overload drops |
|---|---:|---:|---:|---:|---:|
| Fixed 120 packets/s | 1 | 6517 / 3797 | 58.26% | 62.71 | 2720 |
| Fixed 120 packets/s | 2 | 6518 / 3780 | 57.99% | 62.43 | 2738 |
| Fixed 120 packets/s | 3 | 6510 / 3794 | 58.28% | 62.66 | 2716 |
| AIMD, initial 20 packets/s | 1 | 4280 / 4110 | 96.03% | 67.88 | 170 |
| AIMD, initial 20 packets/s | 2 | 4164 / 4087 | 98.15% | 67.50 | 77 |
| AIMD, initial 20 packets/s | 3 | 4291 / 4206 | 98.02% | 69.47 | 85 |
| Fixed mean | — | — | 58.18% | 62.60 | 2725 |
| AIMD mean | — | — | 97.40% | 68.29 | 111 |

The observed fixed sending rate averaged 108.58 packets/s, below its configured
120 packets/s target but above the bottleneck's 100 packets/s ideal service
rate. AIMD's observed average was 70.74 packets/s. In AIMD run 1, the target
reached 100 packets/s; timeout feedback reduced it to 85 and then 72.25
packets/s in successive intervals. Clean feedback later resumed additive
increases of 10 packets/s. The independent Router B overload log corroborates
these sender-side timeout signals without the sender inspecting router state.

In this repeat, tuned AIMD averaged about 9% higher payload goodput than
fixed-rate, with a much higher delivery ratio and far fewer overload drops.
This is a measured outcome, not a guarantee: a higher multiplicative decrease
factor retains more of the sending rate after timeout feedback and can increase
overload. Results vary with pacing and operating-system
scheduling. The zero-waiting-buffer model also discards arrivals during
serialization, so timing variation affects utilization.

The reproducible command is:

```bash
python -m src.simulator.track_c_experiment --seed 20261206 --output results/track-c
```

The run used for the table is preserved locally under
`results/track-c-tuned-20261202/` (ignored by Git). It contains per-run probe
CSVs, summary CSV/JSON, the observed/target rate time series, overload event
times, and the combined plot.
See [the detailed congestion-control explanation](congestion-control-explanation.md)
for sender operation and direct links to the source files and artifacts.

The seeded report-data refresh is stored under
`results/report-data-20261206/` (ignored by Git); its `data-index.json` maps the
raw runs, aggregate CSVs, and labeled result tables. The host comparison runner
accepts `--seed` and records paired per-run seeds, successful-probe RTT
statistics, timeout and send-failure counts, wall-clock duration, status, and
cross-run aggregates. Random loss remains disabled in this comparison, so its
recorded seeds do not drive random loss decisions. The discrete-event baseline
does not model per-probe deadlines; its packet drops are reported separately
and its timeout count is marked not modeled, rather than equated with drops.

## Validation

The current Track C implementation passed all **187 tests** with
`pytest tests\ -q`; `ruff check src\ tests\` and `git diff --check` passed.
Track C tests cover exact packet sizing, the fixed/AIMD comparison workflow,
router serialization and overload logging, AIMD backoff/recovery, and
silent-receiver behavior.

The suite tests the fixed pytest import path, abstract controller interface,
numeric RTT updates, congestion response, state transitions, physical FIFO
service, buffer drops, ECN, immutable feedback, ACK return delay, rejection of
ambiguous retransmission RTT samples, seeded reproducibility, observer
isolation, telemetry units, CSV/JSON consistency, plotting, and CLI input errors.

The five-flow integration test uses both controllers for 30 simulated seconds,
requires summary fairness >= 0.9 and positive throughput for every flow, bounds
delivery by link capacity, verifies nonempty consistent CSV/JSON, and enforces
less than 30 wall-clock seconds per experiment. The full suite also builds real
PNG plots; initial font-cache construction can add setup time to the overall
suite without affecting the integration-run limit.

```bash
ruff check src/ tests/
python -m pytest tests/ -v --cov=src --cov-report=term-missing
```

The experiment JSON files retain configuration and units, allowing reruns of
these comparisons. To establish broader performance conclusions, compare more
seeds and link/delay/buffer settings. Convergence time after a joining flow is
not automatically summarized; use the staggered time series to study it.
