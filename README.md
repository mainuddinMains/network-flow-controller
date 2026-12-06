# Network Flow Controller

**Mini Internet Project — Track C: Congestion Control**
Saint Louis University · Computer Networks

| Name | Role |
|---|---|
| Mains Mainuddin | Algorithm design & integration |
| Henry Morgan | Network simulator |
| Adrian Wehlen | Telemetry & evaluation |

## What this project is

We built a small "mini internet" that runs entirely on one computer: two hosts
and four routers, each listening on its own UDP port on `127.0.0.1`. One link
(Router B → Router D) is a **bottleneck** that can carry only about 100 packets
per second and has no waiting room: a packet that arrives while the link is
busy is dropped.

Host A sends numbered probe packets to Host B, which echoes them back. We
compare two ways of choosing how fast Host A sends:

- **Fixed-rate sender:** always sends 120 packets/s, faster than the
  bottleneck can carry.
- **AIMD sender (Additive Increase, Multiplicative Decrease):** starts slowly,
  speeds up by 5 packets/s each second while replies come back, and halves its
  rate when probes time out, the same basic idea TCP uses.

```text
                 ┌── Router B (2) ──▶── Router D (4) ──┐      ← request path
Host A (0) ── Router A (1)            bottleneck       Host B (5)
                 └── Router C (3) ──◀──────────────────┘      ← reply path
```

The numbers in brackets are each device's **virtual address**. Device *N*
listens on UDP port `60000 + N`. Requests travel A → B → D; replies come back
D → C → A.

## Setup

Python 3.10 or newer is required. Run every command in this README from the
**repository root** (the folder that contains `src/` and this README).

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"            # use "pip install -e ." to skip pytest/ruff
```

## Quick demo (one command)

Starts all six devices, sends one message each way, and prints every hop:

```bash
python -m src.simulator.network_demo
```

You should see output like this:

```text
[packet 0 message] Host A sends to Host B
    Host A -> Router A
    Router A -> Router B   (link delay 10 ms, ttl 63)
    Router B -> Router D   (link delay 30 ms, ttl 62)
    Router D -> Host B   (link delay 15 ms, ttl 61)
    Host B received it: "Hello from Host A"
```

Options: `--count 5` sends more exchanges, `--message "hi"` and `--reply "hey"`
change the text, and `--raw` prints the full event log instead.

## Run the Track C experiment

This is the main experiment. It runs the fixed-rate sender and the AIMD sender
three times each, for 60 seconds per run, on a fresh network every time. It
takes about **7 minutes**.

```bash
python -m src.simulator.track_c_experiment --output results/track-c
```

Results are written to `results/track-c/`:

| File | What it contains |
|---|---|
| `summary.csv`, `summary.json` | Delivery ratio, goodput, and overload drops for every run |
| `rate-overload.png` | Plot of each sender's rate over time, with overload drops marked |
| `rate-timeseries.csv` | Target and observed send rate for every second |
| `overload-events.csv` | Time of every packet the bottleneck dropped |
| `fixed/run-N/`, `aimd/run-N/` | Per-probe outcomes (and AIMD rate decisions) for each run |

Tips for clean numbers: close heavy apps (Docker, screen recorders), keep the
laptop plugged in, and stop any devices you started by hand, since they hold
the same ports. Use `--duration 10` for a quick trial run.

### What we found

Mean of three 60-second runs (4 December):

| Sender | Delivery ratio | Goodput | Packets dropped at the bottleneck (per run) |
|---|---:|---:|---:|
| Fixed-rate, 120 packets/s | 72.6% | 66.6 kB/s | 1,526 |
| AIMD | **99.0%** | 45.2 kB/s | **21** |

The fixed sender pushes more data through but loses about a quarter of its
packets and floods the bottleneck. AIMD delivers almost everything and barely
overloads the link, at the cost of lower goodput. Full results, per-run tables,
and the reasoning behind them are in [docs/evaluation.md](docs/evaluation.md)
and [docs/congestion-control-explanation.md](docs/congestion-control-explanation.md).

## Run the senders yourself

The experiment above builds the network for you. To run a sender on its own,
first start the routers and Host B (see the next section), then run Host A with
`host_cli`.

**Fixed-rate sender** (50 packets/s for 10 seconds):

```bash
python -m src.simulator.host_cli --config "src/simulator/host configurations/hostA.ini" \
  --destination 5 --rate 50 --duration 10 --packet-size 1000 \
  --output results/fixed-rate.csv
```

**AIMD sender** (`--rate` is the starting rate):

```bash
python -m src.simulator.host_cli --config "src/simulator/host configurations/hostA.ini" \
  --mode aimd --destination 5 --duration 60 --rate 20 --packet-size 1000 \
  --output results/aimd-probes.csv --rate-output results/aimd-rate.csv
```

Both write one CSV row per probe (send time, reply or timeout, RTT). The AIMD
sender also writes its rate decisions to the `--rate-output` file.

<details>
<summary>Putting sender settings in the INI file instead</summary>

The same settings can go in `hostA.ini`; command-line values override them.

```ini
[fixed_sender]
destination = 5
rate = 50
duration = 10
count = 500                 ; stop after 500 probes or 10 s, whichever is first
packet_size_bytes = 1000
output = results/fixed-rate.csv

[aimd_sender]
destination = 5
duration = 60
initial_rate = 20
min_rate = 5
max_rate = 150
additive_increase = 5       ; packets/s added after each clean interval
control_interval = 1        ; seconds between rate decisions
probe_timeout = 1
max_silent_intervals = 3    ; stop if the receiver goes silent this long
packet_size_bytes = 1000
output = results/aimd-probes.csv
rate_output = results/aimd-rate.csv
```

</details>

<details>
<summary>How the AIMD rule works, in more detail</summary>

Once per second, the AIMD sender looks at the probes that finished since the
last check:

- Replies and no new timeouts → add 5 packets/s (up to 150).
- Any new timeout → halve the rate (down to 5).
- Nothing finished → keep the rate.

A timeout only counts as **new** if its probe was sent after the latest rate
cut. Without this rule, one overload often caused two cuts in a row, because a
probe is only declared lost after a one-second timeout. If the receiver stops
answering for three intervals in a row, the sender stops. At the end of a run
it waits one timeout plus 250 ms for the last replies.

</details>

<details>
<summary>Adding a bottleneck to a router</summary>

The experiment sets the Router B → Router D bottleneck automatically. To add
one by hand, put this in a router's INI file:

```ini
[bottleneck]
next_hop = 4
capacity_bits_per_second = 800000
```

With 1,000-byte packets, 800,000 bit/s is 100 packets/s. Each packet occupies
the link for `bytes × 8 / capacity` seconds; anything that arrives meanwhile is
dropped and logged as `event=overload_drop`, separately from random loss.

</details>

## Watch each device in its own terminal

To see every device's log separately, open **six terminals**. In each one, go
to the repository root and activate the virtual environment:

```bash
source .venv/bin/activate
```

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
the host prompt. The format is `echo <destination address> <message>`.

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
running the tests, the demo, or the Track C experiment.

## Tests and lint

```bash
pytest tests/ -q          # full test suite, a few minutes
ruff check src/ tests/    # style and lint checks
```

The tests start real devices on ports 60000–60005, so stop any running devices
first. On a heavily loaded machine, the Track C experiment test can
occasionally fail for timing reasons.

## Project structure

| Folder | What it contains |
|---|---|
| `src/algorithm/` | Congestion controllers: `RateAIMDController` (used by the AIMD sender), window-based `AIMDController` and `RenoController`, RFC 6298 RTT estimation |
| `src/simulator/` | The mini internet: routers, hosts, the fixed-rate and AIMD senders, the Track C experiment runner, the demo, and the older simulated model |
| `src/telemetry/` | Logging, metrics, fairness, CSV/JSON export, and plots |
| `src/simulator/router configurations/`, `src/simulator/host configurations/` | INI files for each device |
| `tests/` | Automated tests |
| `docs/` | Design notes, evaluation, and detailed explanations |

The rate controller the AIMD sender uses can also be called directly:

```python
from src.algorithm import RateAIMDController

controller = RateAIMDController(initial_rate_pps=20)
controller.update(successful_replies=12, timeouts=0)   # -> 25.0 packets/s
controller.update(successful_replies=8, timeouts=1)    # -> 12.5 packets/s
```

<img width="900" alt="Architecture diagram" src="https://github.com/user-attachments/assets/3e0f0264-9de8-4dc6-a27f-5ecbd8bb19ab" />

<details>
<summary>Older simulated model (not the UDP network)</summary>

Before the UDP mini internet was finished, we built a purely simulated,
time-stepped model of several flows sharing one link. It does not send real
packets. It is kept for comparison with Reno:

```bash
python -m src.simulator \
  --flows 5 --duration 30 --bandwidth 10Mbps --algorithm aimd \
  --output results/run1
```

Use `--algorithm reno` for TCP Reno, and add `--plots` for graphs. Results go
to `results/run1/run.csv` and `run.json`.

</details>

## Documentation

- [Evaluation and measured results](docs/evaluation.md)
- [Congestion control explained: sender logic, metrics, results](docs/congestion-control-explanation.md)
- [Track C demo guide](docs/congestion-control-demo.md)
- [Algorithm design](docs/algorithm-design.md)
- [Integration contract](docs/integration-contract.md)
- [Progress report](docs/progress-report.md)

## License

See [LICENSE](LICENSE).
