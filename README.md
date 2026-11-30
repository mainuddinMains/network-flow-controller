# Network Flow Controller

**Mini Internet Project — Track C: Congestion Control**
Saint Louis University · Computer Networks

| Name | Role |
|---|---|
| Mains Mainuddin | Algorithm design & integration |
| Henry Morgan | Network simulator |
| Adrian Wehlen | Telemetry & evaluation |

## Setup

Python 3.10 or newer is required. From the repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e .
```

## Reproducible Commands

**Run a Track C congestion-control experiment (AIMD, 5 flows, 30 simulated seconds, 10 Mbps link):**

```bash
python -m src.simulator \
  --flows 5 --duration 30 --bandwidth 10Mbps --algorithm aimd \
  --output results/run1
```

Switch `--algorithm aimd` to `--algorithm reno` for TCP Reno.
Results are written to `results/run1/run.csv` and `results/run1/run.json`.

**Enable an optional router outbound bottleneck**

Router configs may define a no-wait link bottleneck for one next hop:

```ini
[bottleneck]
next_hop = 4
capacity_packets_per_second = 100
```

The setting is disabled unless the `[bottleneck]` section is present. Packets
arriving while the selected link is busy are logged as `event=overload_drop`;
they are counted separately from random loss and queue-overflow drops.

**Run a fixed-rate host probe sender**

A host INI may contain an optional scriptable sender section:

```ini
[fixed_sender]
destination = 5
rate = 50
duration = 10
count = 500
output = fixed-rate.csv
```

The sender stops when the configured duration or packet count is reached,
whichever comes first. It exports one row per probe with a unique payload ID,
destination, Unix and monotonic send times, reply status, RTT in seconds, and
completion times. Timeouts and send failures are recorded as rows with an empty
RTT and an explicit status.
The same values can be supplied or overridden from the command line:

```bash
python -m src.simulator.host_cli --config "src/simulator/host configurations/hostA.ini" \
  --destination 5 --rate 50 --duration 10 --output results/fixed-rate.csv
```

An output path may instead be set as `fixed_sender.output` in the INI file.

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
are implemented.

## Architecture

| Package | Responsibility |
|---|---|
| `src/algorithm/` | Congestion controllers: AIMD, Reno, RFC 6298 RTT |
| `src/simulator/` | Discrete-event simulation: Link, TrafficGenerator, Scheduler, Router, Host |
| `src/telemetry/` | Metrics, Jain's fairness index, ExperimentLogger |
| `src/integration.py` | Orchestration wiring algorithm ↔ simulator ↔ telemetry |

[![Architecture diagram of mainuddinmains/network-flow-controller](https://repodocs.vercel.app/mainuddinmains/network-flow-controller/diagram.png)](https://repodocs.vercel.app/mainuddinmains/network-flow-controller?utm_source=readme&utm_medium=picture)

## Documentation

- [Algorithm design](docs/algorithm-design.md)
- [Integration contract](docs/integration-contract.md)
- [Progress report](docs/progress-report.md)
- [Mainuddin's individual statement](docs/individual-statement-mainuddin.md)

## License

See [LICENSE](LICENSE).
