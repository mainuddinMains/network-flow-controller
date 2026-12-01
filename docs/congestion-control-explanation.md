# How Track C Congestion Control Works

For copy-paste commands to demonstrate and stress-test the senders, see
[the Track C demo guide](congestion-control-demo.md).

## Elevator pitch

The sender starts by sending a modest number of numbered probes per second.
Echo replies mean the path is coping, so it cautiously speeds up. Missing
replies mean congestion may be occurring, so it cuts its rate sharply. Router B
backs this signal with a real no-buffer link: it serializes one packet at a
time and logs any packet that arrives before the current transmission finishes.
In the repeated comparison, AIMD delivered about 99% of probes with few
overload drops, while the faster fixed-rate sender delivered more payload
bytes per second but lost many more probes.

## What is implemented

This project has two different kinds of AIMD controller:

- The existing `AIMDController` adjusts a congestion window for the
  discrete-event simulator.
- Track C uses `RateAIMDController` with `AIMDSender`. It adjusts a host's
  sending rate in **packets per second** while sending real numbered probes
  through the configured router topology.

The Track C sender is a small educational feedback loop, not a full TCP
implementation. It does not retransmit lost probes or implement receiver flow
control, competing flows, or a congestion window.

## End-to-end path

The comparison sends probes from Host A to Host B (virtual address 5) through
the static route:

```text
Host A -> Router A -> Router B -> Router D -> Host B
```

Router B's outbound link to Router D is the only capacity-limited link in the
experiment. The return path carries echo replies and has no configured
bottleneck. Injected random loss is disabled, so the main source of loss is
traffic arriving while the Router B-to-D transmitter is busy.

The runner uses 1,000-byte serialized datagrams. This size includes the
protocol header. The fixed-rate and AIMD senders pad their unique probe payload
IDs to the same exact datagram size, so each packet occupies the link for the
same time regardless of mode.

## The zero-buffer bottleneck

Router B is configured for a fixed rate of 800,000 bits per second. For a
1,000-byte datagram, the serialization time is:

```text
1,000 bytes * 8 bits/byte / 800,000 bits/second = 0.010 seconds
```

This corresponds to an ideal service rate of 100 packets per second. The
router keeps a `busy_until` time for the outbound link. When a packet arrives:

1. If the link is idle, the router reserves it for the packet's serialization
   time.
2. The packet is scheduled for forwarding after serialization plus the
   configured propagation delay.
3. If another packet arrives before serialization completes, the router
   drops it immediately and logs `event=overload_drop`.

There is no waiting queue on this link. Serialization is scheduled
asynchronously, so the router's receive loop does not sleep while a packet is
in transmission. Propagation delay begins after serialization and does not
keep the transmitter busy. Overload drops have their own counter and event
type; they are distinct from random-loss and other router drops.

## How the sender gets feedback

Each probe has a unique payload ID and uses the existing numbered
probe/echo-reply protocol. The Host records the probe's identifier, payload,
send time, and response deadline. When an echo arrives, the Host matches it to
the pending probe and records a successful result and RTT. If the deadline
expires first, the Host records a timeout.

`AIMDSender` reads only these Host probe results. It does not inspect Router
B's busy state or drop counter. It consumes each new result once and ignores
results that do not belong to its own outstanding payload IDs. A timeout is a
**possible** congestion signal, not proof of an overload drop; the separate
Router B event log is used to corroborate it in the experiment.

The controller's decisions are made once per control interval, using a
monotonic clock:

| Feedback during the interval | Rate action |
|---|---|
| At least one successful reply and no timeouts | Add 5 packets/s |
| One or more timeouts | Halve the rate once |
| No completed result | Hold the current rate |

If an interval contains both successes and timeouts, the timeout takes
precedence and the rate is halved. The rate is clamped between 5 and 150
packets/s. The defaults are a starting rate of 20 packets/s and a one-second
control interval. The sender paces individual probes at the current rate; it
does not send a one-second batch.

To handle a receiver that stops responding, the sender tracks timeout-bearing
intervals with no successful feedback. A successful reply resets this silence
count. An interval with no newly completed result holds the rate but does not
reset the count. After three timeout-bearing intervals without successful
feedback, the sender stops issuing probes. At the end of a run it waits for
outstanding probes for the response timeout plus 250 ms. With the default
one-second timeout, the response-drain period is 1.25 seconds. The drain lets
the sender record final successes and timeouts, but is excluded from delivery
ratio and goodput calculations.

## Fixed-rate comparison

The experiment runs the modes separately on fresh topologies:

- **Fixed-rate:** target 120 packets/s, above the bottleneck's ideal 100
  packets/s service rate.
- **AIMD:** start at 20 packets/s, below service rate, then adjust from echo
  feedback.
- **Both:** 1,000-byte datagrams, same path and propagation delays, 800 kbps
  bottleneck, 60-second sending interval, and three repetitions.

The fixed sender also avoids catch-up bursts: if a send is delayed, it waits
for the next pacing interval rather than immediately sending missed slots.
Because real thread scheduling is imperfect, the experiment records both the
configured target and the observed send rate. In the completed run, the fixed
sender's observed mean was 108.74 packets/s, while AIMD's was 51.69 packets/s.

## Metrics and observed outcome

- **Packet delivery ratio (PDR):** unique successfully echoed probes divided
  by probes sent during the 60-second sending interval. Local send failures
  are excluded from the denominator.
- **Goodput:** bytes in unique successfully echoed payloads divided by 60
  seconds. The protocol header and response drain are excluded. Because these
  are fixed-size probes, the payload includes the unique ID and padding; this
  is probe-payload goodput, not application-file throughput.
- **Overload drops:** count from Router B's distinct `overload_drop` events.
- **Rate over time:** the comparison CSV records both target rate and observed
  sends per one-second interval. The plot overlays observed sender rates with
  cumulative overload-drop events on a common elapsed-time axis.

The measured means across the three repetitions were:

| Mode | Mean PDR | Mean payload goodput | Mean overload drops per run |
|---|---:|---:|---:|
| Fixed-rate | 58.32% | 62.85 kB/s | 2,719 |
| AIMD | 99.24% | 50.83 kB/s | 24 |

This run illustrates the tradeoff: the fixed sender delivered more payload
bytes per second, but had a much lower delivery ratio and many more overload
drops. AIMD backed off when timeout feedback arrived and resumed gradual
increases after successful feedback returned. One AIMD repetition had more
overload drops than the others, showing that pacing and feedback timing affect
this zero-buffer model.

During the first five seconds of AIMD run 1, before the first overload event,
successful echo RTTs ranged from 177 to 211 ms (median 198 ms). The default
one-second timeout therefore exceeded the largest observed unloaded RTT by
more than a factor of four.

## Supporting files and artifacts

### Implementation and configuration

- [Rate-based controller](../src/algorithm/controller.py)
- [AIMD probe sender](../src/simulator/aimd_sender.py)
- [Host probe matching, timers, and fixed-rate pacing](../src/simulator/host.py)
- [Router serialization and overload logging](../src/simulator/router.py)
- [Repeated comparison runner](../src/simulator/track_c_experiment.py)
- [PDR, goodput, and rate/overload plotting](../src/telemetry/track_c.py)
- [Host A settings](<../src/simulator/host configurations/hostA.ini>)
- [Host B settings](<../src/simulator/host configurations/hostB.ini>)
- [Router B bottleneck settings](<../src/simulator/router configurations/routerB.ini>)
- [Track C evaluation and detailed measured results](evaluation.md)
- [Track C gap analysis](../TRACK_C_GAP_ANALYSIS.txt)

### Completed run

The full run used for the table is stored locally in
`results/track-c-final-20261130/`. The `results/` directory is ignored by Git.

- [Summary CSV](../results/track-c-final-20261130/summary.csv)
- [Summary JSON and settings](../results/track-c-final-20261130/summary.json)
- [Observed/target rate time series](../results/track-c-final-20261130/rate-timeseries.csv)
- [Router overload event log (CSV)](../results/track-c-final-20261130/overload-events.csv)
- [Rate and overload plot](../results/track-c-final-20261130/rate-overload.png)
- [Fixed run 1 probe outcomes](../results/track-c-final-20261130/fixed/run-1/probes.csv)
- [AIMD run 2 probe outcomes](../results/track-c-final-20261130/aimd/run-2/probes.csv)
- [AIMD run 2 control samples](../results/track-c-final-20261130/aimd/run-2/rate.csv)

The comparison runner does not retain a separate raw `.log` file. Router
overload records are captured from the structured `event=overload_drop`
logging events and persisted in `overload-events.csv`, including mode,
repetition, elapsed time, and event type.

To run a new default comparison:

```bash
python -m src.simulator.track_c_experiment --output results/track-c
```

The model is deliberately smaller than TCP: one flow, one fixed bottleneck,
and no retransmission, receiver flow control, dynamic capacity, queue
occupancy measurement, or application-data transfer. OS scheduling and the
no-waiting-buffer link can also affect measured utilization.
