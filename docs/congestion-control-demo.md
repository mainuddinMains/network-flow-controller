# Demonstrating Track C Congestion Control

This guide provides copy-paste commands for demonstrating the Track C
fixed-rate and AIMD senders. Run the commands from the repository root in
PowerShell. Python 3.10 or newer and the project dependencies must be
installed; if needed, run `python -m pip install -e .` first.

The comparison runner creates a fresh network for each run, uses the same
Host A–Router A–Router B–Router D–Host B path for both modes, disables
injected random loss, and records the Router B-to-D overload events separately
from sender timeouts.

## Strong stress demonstration

This profile makes the bottleneck service rate 50 packets/s. The fixed sender
offers 80 packets/s from the start, while AIMD starts at 10 packets/s and adds
10 packets/s after each clean one-second feedback interval. That gives AIMD
time to ramp up through the bottleneck rate, receive timeout feedback, reduce
its rate, and try gradual increases again.

The bottleneck rate follows from the serialized datagram size:

```text
400,000 bits/s / (1,000 bytes/packet * 8 bits/byte) = 50 packets/s
```

Run three repetitions of each mode for 30 seconds per run:

```powershell
python -m src.simulator.track_c_experiment `
  --output results\track-c-stress-demo `
  --duration 30 `
  --repetitions 3 `
  --packet-size 1000 `
  --bottleneck-bps 400000 `
  --fixed-rate 80 `
  --aimd-initial-rate 10 `
  --aimd-min-rate 5 `
  --aimd-max-rate 100 `
  --additive-increase 10 `
  --multiplicative-decrease-factor 0.85 `
  --control-interval 1 `
  --probe-timeout 1 `
  --max-silent-intervals 3
```

The six runs take at least three minutes in total, plus response-drain time.
The comparison CLI captures the interval and overload records and prints a
JSON report when the full comparison completes; it does not stream per-second
progress to the terminal. Use the commands below to display those recorded
events and open the plot afterward.

## Standard longer comparison

For a longer demonstration using the project's documented settings, run three
60-second repetitions per mode. A 1,000-byte datagram on the 800,000 bit/s
bottleneck has an ideal service rate of 100 packets/s. Fixed-rate starts at
120 packets/s; AIMD starts at 20 packets/s.

```powershell
python -m src.simulator.track_c_experiment `
  --output results\track-c-full-demo `
  --duration 60 `
  --repetitions 3 `
  --packet-size 1000 `
  --bottleneck-bps 800000 `
  --fixed-rate 120 `
  --aimd-initial-rate 20 `
  --aimd-min-rate 5 `
  --aimd-max-rate 150 `
  --additive-increase 10 `
  --multiplicative-decrease-factor 0.85 `
  --control-interval 1 `
  --probe-timeout 1 `
  --max-silent-intervals 3
```

This consists of six 60-second runs, so allow at least six minutes plus
response-drain time. Use a different `--output` directory for each run so
previous results are not overwritten.

## Reading the terminal report

At completion, the command prints JSON with paths to the generated files and a
`runs` array. The array has one entry for each mode and repetition. Each entry
reports fields including:

- `mode` and `repetition`: whether this was the fixed-rate or AIMD sender and
  which repetition it was.
- `sent_packets` and `successful_probes`: probes sent during the configured
  sending duration and probes that received matching echo replies.
- `packet_delivery_ratio`: successful probes divided by sent probes. A value
  closer to 1 means fewer probes were lost.
- `goodput_bytes_per_second`: unique echoed payload bytes per second. It
  excludes protocol-header bytes and the response-drain period.
- `overload_drop_count`: packets Router B dropped because its outbound
  transmitter was busy. This is measured by the router, independently of
  sender-side timeouts.

The stress profile should show overload drops for the fixed sender because its
offered rate is above the 50 packets/s service rate. AIMD should show a better
delivery ratio and fewer overload drops than fixed-rate in most runs, though
operating-system scheduling and packet timing can vary. Fixed-rate may still
deliver more useful bytes per second; the comparison illustrates the tradeoff
between goodput and loss rather than promising that AIMD wins every metric.

## Display the saved results in PowerShell

Show delivery and overload totals for each repetition:

```powershell
Import-Csv results\track-c-stress-demo\summary.csv |
  Select-Object mode, repetition, sent_packets, successful_probes,
    packet_delivery_ratio, goodput_bytes_per_second, overload_drop_count |
  Format-Table -AutoSize
```

Show AIMD control actions. `target_rate_pps` is the sender's configured rate
after the control action; `rate_pps` is the observed sending rate for that
time interval. `timeouts` and `successful_replies` show the feedback behind
the decision.

```powershell
Import-Csv results\track-c-stress-demo\rate-timeseries.csv |
  Where-Object {
    $_.mode -eq 'aimd' -and
    $_.event -in @('increase', 'decrease', 'stop_silent')
  } |
  Select-Object repetition, elapsed_seconds, target_rate_pps, rate_pps,
    successful_replies, timeouts, event |
  Format-Table -AutoSize
```

Look for this pattern in AIMD rows:

1. `event=increase` with successful replies and no timeouts; the target rate
   rises by the configured additive increase.
2. `event=decrease` with one or more timeouts; the target rate is cut in half.
3. Further `increase` events after successful feedback returns.

The recorded `elapsed_seconds` and feedback counts let viewers relate each
rate change to its control interval. `event=stop_silent` means the sender
reached its configured limit of timeout-bearing intervals without successful
feedback and safely stopped sending; it is not a router overload event.

Count the router's overload events by mode:

```powershell
Import-Csv results\track-c-stress-demo\overload-events.csv |
  Group-Object mode |
  Select-Object Name, Count |
  Format-Table -AutoSize
```

Open the combined rate and overload plot:

```powershell
Invoke-Item results\track-c-stress-demo\rate-overload.png
```

The plot places sender-rate measurements and cumulative overload events on
the same elapsed-time axis. A falling AIMD target after timeouts, followed by
gradual increases as replies return, is the visible control loop. The
overload-event CSV corroborates router drops; a timeout alone is only a
possible congestion signal.

## Interpreting variation

This is a one-flow, zero-waiting-buffer model, not a full TCP implementation.
Packets arriving during serialization are dropped rather than queued, and
sender pacing and operating-system scheduling affect the exact event times
and utilization. Read the rate events together with the separate overload
counts, delivery ratio, and goodput. Results can differ between repetitions;
an individual run need not show an identical rate trajectory.
