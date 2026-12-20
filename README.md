# Network Flow Controller

A Python network simulator for testing congestion control algorithms (AIMD and TCP Reno). It runs flows that share a bottleneck link and measures throughput, RTT, loss rate and fairness.

**Mini Internet Project**\
Saint Louis University · Computer Networks

| Name | Role |
|---|---|
| Mains Mainuddin | Algorithm design & integration |
| Henry Morgan | Network simulator |
| Adrian Wehlen | Telemetry & evaluation |


## Setup

Python 3.10 or newer is required. From the repository root:

PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

Linux or macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
```

Use `python -m pip install -e .` if you do not need the development tools
(`pytest` and `ruff`).

## Reproducible Commands

**Run the discrete-event multi-flow simulation (AIMD, 5 flows, 30 simulated seconds, 10 Mbps link):**

```bash
python -m src.simulator \
  --flows 5 --duration 30 --bandwidth 10Mbps --algorithm aimd \
  --output results/run1
```

Switch `--algorithm aimd` to `--algorithm reno` for the educational Reno-style
window controller. It models Reno-like behavior; it is not a full TCP Reno
implementation.
Results are written to `results/run1/run.csv` and `results/run1/run.json`.
This is the discrete-event model; use the host/router comparison below for
the Track C fixed-rate-versus-AIMD experiment.

The multiline command examples use Bash-style `\` continuations. In
PowerShell, enter those commands on one line or replace each trailing `\`
with a backtick.

**Enable an optional router outbound bottleneck**

Router configs may define a no-wait link bottleneck for one next hop:

```ini
[bottleneck]
next_hop = 4
capacity_bits_per_second = 800000
```

The setting is disabled unless the `[bottleneck]` section is present. The
capacity is the outbound link rate in bits per second. An accepted datagram
occupies the link for `datagram_bytes * 8 / capacity_bits_per_second` seconds;
its configured propagation delay starts after serialization completes.
Packets arriving while serialization is in progress are logged as
`event=overload_drop` and discarded without waiting in a queue. The older
`capacity_packets_per_second` setting remains supported for compatibility.
Overload drops are counted separately from random loss and queue-overflow
drops.

**Run a fixed-rate host probe sender**

A host INI may contain an optional scriptable sender section:

```ini
[fixed_sender]
destination = 5
rate = 50
duration = 10
count = 500
packet_size_bytes = 1000
output = fixed-rate.csv
```

The sender stops when the configured duration or packet count is reached,
whichever comes first. It exports one row per probe with a unique payload ID,
destination, Unix and monotonic send times, reply status, RTT in seconds, and
completion times. Timeouts and send failures are recorded as rows with an empty
RTT and an explicit status. `packet_size_bytes` optionally sets the exact
serialized datagram size, including the protocol header; payloads are padded
while retaining unique probe IDs.
The same values can be supplied or overridden from the command line:

```bash
python -m src.simulator.host_cli --config "src/simulator/host configurations/hostA.ini" \
  --destination 5 --rate 50 --duration 10 --packet-size 1000 \
  --output results/fixed-rate.csv
```

An output path may instead be set as `fixed_sender.output` in the INI file.

**Run an adaptive AIMD host probe sender**

Use `--mode aimd` to adjust the sending rate from probe replies and timeouts.
The default policy starts at 20 packets/s, increases by 10 packets/s after a
clean one-second interval, multiplies the rate by 0.85 after an interval with
timeouts, and clamps the rate to 5–150 packets/s. This less aggressive
multiplicative decrease, together with the faster additive recovery, improved
throughput in the documented comparison while retaining a substantial
delivery-ratio advantage over fixed-rate sending. The factor can be overridden
with `--multiplicative-decrease-factor` and in the host INI.
It stops sending after three timeout-bearing control intervals without
successful feedback; empty intervals do not reset this silence count. Probe
outcomes and rate samples are saved to separate CSV files. The response-drain
period is the configured probe timeout plus 250 ms (1.25 seconds with the
default one-second timeout).

```bash
python -m src.simulator.host_cli \
  --config "src/simulator/host configurations/hostA.ini" \
  --mode aimd --destination 5 --duration 60 --rate 20 \
  --packet-size 1000 \
  --output results/aimd-probes.csv \
  --rate-output results/aimd-rate.csv
```

The same settings can be placed in an `[aimd_sender]` section in the host INI.
CLI values override config values:

```ini
[aimd_sender]
destination = 5
duration = 60
initial_rate = 20
packet_size_bytes = 1000
min_rate = 5
max_rate = 150
multiplicative_decrease_factor = 0.85
additive_increase = 10
control_interval = 1
probe_timeout = 1
max_silent_intervals = 3
output = results/aimd-probes.csv
rate_output = results/aimd-rate.csv
```

**Run the repeated Track C comparison**

For the sender logic, AIMD feedback rules, metric definitions, and completed
results, see [the detailed congestion-control explanation](docs/congestion-control-explanation.md).

Run the fixed-rate and AIMD modes separately on the configured Host A–router–
Host B path. The default experiment uses 1,000-byte datagrams, an 800 kbps
Router B-to-D bottleneck, a 120 packets/s fixed sender, and an AIMD sender
starting at 20 packets/s. It runs each mode three times for 60 seconds with
injected random loss disabled. The comparison runner verifies these topology
conditions before starting and drains probe responses after each sending run.

```bash
python -m src.simulator.track_c_experiment --output results/track-c
```

The default AIMD settings are a 10 packets/s additive increase and a 0.85
multiplicative decrease factor; both can be changed with CLI options. The
output contains per-run probe CSVs, a summary with delivery ratio,
unique-payload goodput, and overload-drop counts, a combined rate/overload
time-series, and a plot. The time series includes observed packet rates and
configured target rates. Goodput is measured over the configured sending
duration; the response-drain period is excluded. Compare throughput against
loss rather than expecting AIMD to outperform fixed-rate sending on every
metric: the fixed sender may deliver more data while also causing more drops.
The no-waiting-buffer bottleneck and scheduled sender pacing are simplifications
that can reduce link utilization.

**Run all tests:**

```bash
pytest tests/ -q
```

**Lint:**

```bash
ruff check src/ tests/
```

## Algorithm

```python
from src.algorithm import AIMDController, RenoController

controller = AIMDController(cwnd=10, initial_rtt=0.04, mss=1500)
rate = controller.step({
    "rtt": 0.04, "loss": False, "ecn": False, "bytes_acked": 15000,
    "packets_sent": 10, "packets_dropped": 0,
})
# cwnd is now 11 packets; rate is bytes/second.
```

`CongestionController` is an abstract base class. Both `AIMDController` and
`RenoController` (with slow start, fast recovery, and RFC 6298 RTT estimation)
are implemented as educational congestion-control models, not full TCP
implementations.

## Architecture

| Package | Responsibility |
|---|---|
| `src/algorithm/` | Congestion controllers: AIMD, Reno, RFC 6298 RTT |
| `src/simulator/` | Discrete-event simulation: Link, TrafficGenerator, Scheduler, Router, Host |
| `src/telemetry/` | Metrics, Jain's fairness index, ExperimentLogger |
| `src/integration.py` | Orchestration wiring algorithm ↔ simulator ↔ telemetry |

<img width="5767" height="6522" alt="diagram" src="https://github.com/user-attachments/assets/3e0f0264-9de8-4dc6-a27f-5ecbd8bb19ab" />

## Demo command

Run from the repository root (the folder that contains `src/` and `README.md`).
Activate the virtual environment using the platform-specific command in
[Setup](#setup), then run:

```text
python -m src.simulator.network_demo
```

## Detailed output: run each device in its own terminal

To watch every device's log separately, open **six terminals**. In each one,
go to the repository root and activate the virtual environment using the
platform-specific command in [Setup](#setup).

Then start one device per terminal, routers first:

**Router A**

```bash
python -c "from pathlib import Path; from src.simulator.router_builder import build_router_from_ini; r=build_router_from_ini(Path('src/simulator/router configurations/routerA.ini')); r.operation_loop()"
```

**Router B**

```bash
python -c "from pathlib import Path; from src.simulator.router_builder import build_router_from_ini; r=build_router_from_ini(Path('src/simulator/router configurations/routerB.ini')); r.operation_loop()"
```

**Router C**

```bash
python -c "from pathlib import Path; from src.simulator.router_builder import build_router_from_ini; r=build_router_from_ini(Path('src/simulator/router configurations/routerC.ini')); r.operation_loop()"
```

**Router D**

```bash
python -c "from pathlib import Path; from src.simulator.router_builder import build_router_from_ini; r=build_router_from_ini(Path('src/simulator/router configurations/routerD.ini')); r.operation_loop()"
```

**Host A**

```bash
python -c "from pathlib import Path; from src.simulator.host_builder import build_host_from_ini; h=build_host_from_ini(Path('src/simulator/host configurations/hostA.ini')); h.run()"
```

**Host B**

```bash
python -c "from pathlib import Path; from src.simulator.host_builder import build_host_from_ini; h=build_host_from_ini(Path('src/simulator/host configurations/hostB.ini')); h.run()"
```

Each host shows a `>` prompt. These are **not shell commands**; type them at
the host prompt. The format is `echo <destination address> <message>`:

At Host A's prompt, send a probe to Host B (address 5):

```text
echo 5 hello-from-A
```

At Host B's prompt, send a probe to Host A (address 0):

```text
echo 0 hello-from-B
```

Type `quit` at a host prompt to stop that host, and press Ctrl-C to stop a
router. All six devices use fixed UDP ports 60000–60005, so stop them before
running the tests or the Track C experiment.

## Documentation

- [Track C design, measurements, and results](docs/congestion-control-explanation.md)
- [Track C congestion-control demo](docs/congestion-control-demo.md)
- [Evaluation results](docs/evaluation.md)
- [Algorithm design](docs/algorithm-design.md)
- [Integration contract](docs/integration-contract.md)
- [Progress report](docs/progress-report.md)

## License

See [LICENSE](LICENSE).
