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

## Track C fixed-rate versus AIMD host comparison

The host-based Track C runner was executed for three 60-second repetitions per
mode using the same Host A–Router A–Router B–Router D–Host B path and configured
propagation delays. Router B to Router D used an 800,000 bit/s no-waiting-buffer
bottleneck. With 1,000-byte serialized datagrams, its ideal service rate is
100 packets/s. Injected random loss was disabled. The fixed sender targeted
120 packets/s; AIMD started at 20 packets/s with 5–150 packets/s bounds, a
5 packets/s additive increase, one-second control intervals, and the default
one-second response timeout.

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
| Fixed 120 packets/s | 1 | 5490 / 4043 | 73.64% | 66.78 | 1447 |
| Fixed 120 packets/s | 2 | 5291 / 3829 | 72.37% | 63.24 | 1462 |
| Fixed 120 packets/s | 3 | 5892 / 4222 | 71.66% | 69.73 | 1670 |
| AIMD, initial 20 packets/s | 1 | 1990 / 1951 | 98.04% | 32.22 | 28 |
| AIMD, initial 20 packets/s | 2 | 3177 / 3158 | 99.40% | 52.16 | 19 |
| AIMD, initial 20 packets/s | 3 | 3113 / 3098 | 99.52% | 51.17 | 15 |
| Fixed mean | — | — | 72.56% | 66.58 | 1526 |
| AIMD mean | — | — | 98.99% | 45.18 | 21 |

The observed fixed sending rate averaged 92.63 packets/s, below both its
configured 120 packets/s target and the bottleneck's 100 packets/s ideal
service rate; it still caused overload drops because the bottleneck has no
waiting buffer, so two arrivals closer than 10 ms apart collide. AIMD's
observed average was 45.98 packets/s. AIMD run 1 was disturbed by the
machine: between 33 and 46 seconds Router B logged overload drops in tight
clusters (five within 0.3 ms) while AIMD sent only 15–45 packets/s, which
points to the operating system pausing and then releasing queued packets.

### Effect of the one-decrease-per-event rule

The same experiment was run with the previous AIMD rule, which halved the
rate in every interval that contained any timeout, immediately before the
run above on the same machine. The fixed sender's results were nearly
identical in both batches, so conditions were comparable.

| AIMD rule | Mean delivery ratio | Mean goodput (kB/s) | Mean overload drops | Back-to-back decreases (3 runs) |
|---|---:|---:|---:|---:|
| Previous: halve on any timeout | 99.57% | 40.81 | 11 | 7 |
| Current: halve once per event | 98.99% | 45.18 | 21 | 0 |
| *Fixed sender, previous-rule batch* | *73.46%* | *67.06* | *1467* | — |
| *Fixed sender, current-rule batch* | *72.56%* | *66.58* | *1526* | — |

Under the previous rule, losses from one overload usually reached the sender
in two consecutive one-second intervals, because a probe is only declared lost
after its one-second timeout. The rate was therefore halved twice in a row,
in one run down to 6.2 packets/s, and the 5 packets/s additive increase then
needed many seconds to recover. The earlier 30 November run shows the same
pattern: in its AIMD run 2 the target fell from 90 to 45 packets/s at
15 seconds and again to 22.5 packets/s at 16 seconds. With the current rule
there were no back-to-back decreases, and mean goodput rose by 11% (by about
26% in the two undisturbed runs), for a few more overload drops.

Sender-side feedback is correlated with the separate Router B overload log
without letting the sender inspect router state.

In this run, fixed-rate sending achieved higher payload goodput, but delivered
far fewer probes and caused many more overload drops. AIMD favored delivery
ratio and fewer drops at the cost of lower goodput. Results vary with pacing
and operating-system scheduling. The zero-waiting-buffer model also discards
arrivals during serialization, so timing variation affects utilization. These
are observations from this educational probe experiment, not a general claim
that AIMD always has lower goodput or higher delivery ratio.

The reproducible command is:

```bash
python -m src.simulator.track_c_experiment --output results/track-c
```

The run used for the table is preserved locally under
`results/track-c-20261204-fixed/`, and the previous-rule comparison under
`results/track-c-20261204-original/` (both ignored by Git). It contains per-run probe
CSVs, summary CSV/JSON, the observed/target rate time series, overload event
times, and the combined plot.
See [the detailed congestion-control explanation](congestion-control-explanation.md)
for sender operation and direct links to the source files and artifacts.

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
