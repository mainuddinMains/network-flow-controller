"""Pace numbered echo probes using interval-based AIMD rate control."""

import csv
import logging
import math
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from src.algorithm import RateAIMDController
from src.simulator.host import HEADER_SIZE, MAX_PACKET_SIZE_B, Host, ProbeResult
from src.telemetry.netlog import format_event, get_device_logger

DEFAULT_INITIAL_RATE_PPS = 20.0
DEFAULT_MIN_RATE_PPS = 5.0
DEFAULT_MAX_RATE_PPS = 150.0
DEFAULT_ADDITIVE_INCREASE_PPS = 10.0
DEFAULT_MULTIPLICATIVE_DECREASE_FACTOR = 0.85
DEFAULT_CONTROL_INTERVAL_S = 1.0
DEFAULT_MAX_SILENT_INTERVALS = 3
_AIMD_PAYLOAD_ID_SIZE = len("aimd-" + "0" * 12 + "-" + "0" * 16)


@dataclass(frozen=True)
class RateSample:
    """Sender rate and feedback observed at one control point."""

    elapsed_seconds: float
    rate_pps: float
    successful_replies: int
    timeouts: int
    pending_probes: int
    event: str


class AIMDSender:
    """Pace a Host's numbered probes and adapt rate using only probe feedback.

    The sender samples feedback at a fixed interval. It adds a fixed number of
    packets per second only when replies arrived without new timeouts, and
    multiplies the rate by its decrease factor once when one or more probes
    timed out. After three timeout-bearing intervals without successful
    feedback by default, it stops sending. Empty intervals do not reset this
    silence count. The receiver-drain period is the response timeout plus
    250 ms.

    :param host: Host used to send probes and collect replies.
    :param destination: Virtual address of the receiving host.
    :param duration: Maximum sending time in seconds.
    :param initial_rate_pps: Starting probe rate.
    :param min_rate_pps: Lowest allowed probe rate.
    :param max_rate_pps: Highest allowed probe rate.
    :param additive_increase_pps: Rate increase after a clean feedback interval.
    :param multiplicative_decrease_factor: Fraction of the current rate kept
        after a timeout-bearing interval; must be strictly between zero and one.
    :param control_interval_s: Seconds between feedback control points.
    :param probe_timeout_s: Per-probe response timeout; defaults to the Host's.
    :param max_silent_intervals: Timeout-bearing intervals without success
        before the sender stops.
    :param packet_size_bytes: Optional serialized datagram size, including
        the protocol header.
    """

    def __init__(
        self,
        host: Host,
        destination: int,
        duration: float,
        initial_rate_pps: float = DEFAULT_INITIAL_RATE_PPS,
        min_rate_pps: float = DEFAULT_MIN_RATE_PPS,
        max_rate_pps: float = DEFAULT_MAX_RATE_PPS,
        additive_increase_pps: float = DEFAULT_ADDITIVE_INCREASE_PPS,
        control_interval_s: float = DEFAULT_CONTROL_INTERVAL_S,
        probe_timeout_s: float | None = None,
        max_silent_intervals: int = DEFAULT_MAX_SILENT_INTERVALS,
        packet_size_bytes: int | None = None,
        multiplicative_decrease_factor: float = (
            DEFAULT_MULTIPLICATIVE_DECREASE_FACTOR
        ),
    ) -> None:
        """Validate settings and create the rate controller."""
        if (
            not isinstance(destination, int)
            or isinstance(destination, bool)
            or not 0 <= destination <= 0xFFFF
        ):
            raise ValueError("destination must be an integer between 0 and 65535")
        for name, value in (
            ("duration", duration),
            ("control_interval_s", control_interval_s),
        ):
            if (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(value)
                or value <= 0
            ):
                raise ValueError(f"{name} must be finite and positive")
        if (
            not isinstance(max_silent_intervals, int)
            or isinstance(max_silent_intervals, bool)
            or max_silent_intervals < 1
        ):
            raise ValueError("max_silent_intervals must be a positive integer")
        if packet_size_bytes is not None and (
            not isinstance(packet_size_bytes, int)
            or isinstance(packet_size_bytes, bool)
            or not HEADER_SIZE + _AIMD_PAYLOAD_ID_SIZE
            <= packet_size_bytes
            <= MAX_PACKET_SIZE_B
        ):
            raise ValueError(
                "packet_size_bytes must fit the probe header and ID and be "
                f"at most {MAX_PACKET_SIZE_B}"
            )

        timeout = host.probe_timeout if probe_timeout_s is None else probe_timeout_s
        if (
            not isinstance(timeout, (int, float))
            or isinstance(timeout, bool)
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ValueError("probe_timeout_s must be finite and positive")

        self.host = host
        self.destination = destination
        self.duration = float(duration)
        self.control_interval_s = float(control_interval_s)
        self.probe_timeout_s = float(timeout)
        self.max_silent_intervals = max_silent_intervals
        self.packet_size_bytes = packet_size_bytes
        self.controller = RateAIMDController(
            initial_rate_pps=initial_rate_pps,
            min_rate_pps=min_rate_pps,
            max_rate_pps=max_rate_pps,
            additive_increase_pps=additive_increase_pps,
            multiplicative_decrease_factor=multiplicative_decrease_factor,
        )
        self.rate_samples: list[RateSample] = []
        self.stopped_for_silence = False
        self._run_id = uuid.uuid4().hex[:12]
        self._sequence = 0
        self._results_seen = len(host.probe_results())
        self._pending_payloads: set[str] = set()
        self._probe_results: list[ProbeResult] = []
        self._consecutive_timeout_intervals = 0
        # Monotonic time of the latest rate decrease, and the number of
        # collected timeouts of probes sent at or after it.
        self._last_decrease_at = float("-inf")
        self._fresh_timeouts = 0
        self._has_run = False
        self._logger = get_device_logger(f"aimd-{host.virtual_address}")

    @property
    def rate_pps(self) -> float:
        """Return the current bounded sending rate in packets per second."""
        return self.controller.rate_pps

    def _log_event(self, event: str, _level: int = logging.INFO, **fields) -> None:
        """Write one structured sender event."""
        self._logger.log(_level, format_event(event, **fields))

    def _collect_feedback(self) -> tuple[int, int]:
        """Collect each newly completed probe from this sender exactly once.

        Returns all new successes and timeouts. Timeouts of probes sent at or
        after the latest rate decrease are also added to ``_fresh_timeouts``,
        the count that can trigger the next decrease.
        """
        results = self.host.probe_results()
        new_results = results[self._results_seen :]
        self._results_seen = len(results)
        successes = 0
        timeouts = 0
        for result in new_results:
            if result.payload not in self._pending_payloads:
                continue
            self._pending_payloads.remove(result.payload)
            self._probe_results.append(result)
            if result.status == "success":
                successes += 1
            elif result.status == "timeout":
                timeouts += 1
                if result.sent_at >= self._last_decrease_at:
                    self._fresh_timeouts += 1
        return successes, timeouts

    def _take_fresh_timeouts(self) -> int:
        """Return and reset the timeouts that may trigger a rate decrease."""
        fresh, self._fresh_timeouts = self._fresh_timeouts, 0
        return fresh

    def _record_rate(
        self,
        started_at: float,
        now: float,
        successful_replies: int,
        timeouts: int,
        event: str,
    ) -> None:
        """Append and log one rate sample."""
        sample = RateSample(
            elapsed_seconds=now - started_at,
            rate_pps=self.rate_pps,
            successful_replies=successful_replies,
            timeouts=timeouts,
            pending_probes=len(self._pending_payloads),
            event=event,
        )
        self.rate_samples.append(sample)
        self._log_event(
            "rate",
            elapsed_s=f"{sample.elapsed_seconds:.3f}",
            rate_pps=f"{sample.rate_pps:.2f}",
            successful_replies=sample.successful_replies,
            timeouts=sample.timeouts,
            pending_probes=sample.pending_probes,
            control_event=sample.event,
        )

    def _apply_interval(
        self,
        started_at: float,
        now: float,
        successful_replies: int,
        timeouts: int,
    ) -> None:
        """Apply one control interval and stop after sustained timeout feedback.

        Only fresh timeouts (probes sent since the latest decrease) halve the
        rate. Every timeout, fresh or not, counts towards the silence limit.
        """
        fresh_timeouts = self._take_fresh_timeouts()
        rate_before = self.rate_pps
        self.controller.update(successful_replies, fresh_timeouts)
        if fresh_timeouts:
            # Move the cutoff only when the rate actually fell. At the minimum
            # rate a timeout cannot lower it, so later timeouts from probes
            # sent at that same rate must still count and hold the rate.
            if self.rate_pps < rate_before:
                self._last_decrease_at = now
            event = "decrease"
        elif successful_replies:
            event = "increase"
        else:
            event = "hold"

        if successful_replies:
            self._consecutive_timeout_intervals = 0
        elif timeouts:
            self._consecutive_timeout_intervals += 1

        if self._consecutive_timeout_intervals >= self.max_silent_intervals:
            self.stopped_for_silence = True
            event = "stop_silent"
        self._record_rate(
            started_at,
            now,
            successful_replies,
            timeouts,
            event,
        )

    def _send_one(self) -> None:
        """Send one uniquely identified probe, recording local send failures."""
        payload_text = f"aimd-{self._run_id}-{self._sequence}"
        payload: str | bytes = payload_text
        if self.packet_size_bytes is not None:
            payload_text = f"aimd-{self._run_id}-{self._sequence:016x}"
            payload_bytes = payload_text.encode("ascii")
            payload = payload_bytes + b"x" * (
                self.packet_size_bytes - HEADER_SIZE - len(payload_bytes)
            )
            payload_text = payload.decode("ascii")
        self._sequence += 1
        sent_at = time.monotonic()
        sent_at_wall = time.time()
        try:
            self.host.send_probe(
                self.destination,
                payload,
                timeout=self.probe_timeout_s,
            )
        except (OSError, RuntimeError, ValueError) as error:
            completed_at = time.monotonic()
            self._probe_results.append(
                ProbeResult(
                    identifier=None,
                    destination=self.destination,
                    status="send_failed",
                    rtt=None,
                    completed_at=completed_at,
                    sent_at=sent_at,
                    sent_at_wall=sent_at_wall,
                    completed_at_wall=time.time(),
                    payload=payload_text,
                )
            )
            self._log_event(
                "error",
                _level=logging.WARNING,
                reason="probe_send_failed",
                error=repr(error),
            )
            return
        self._pending_payloads.add(payload_text)

    def _drain_responses(self) -> tuple[int, int]:
        """Wait for this run's outstanding probes to succeed or time out.

        Overdue probes are expired here directly, as the fixed-rate sender
        does, instead of waiting for the Host's listener thread. On a busy
        machine that thread can wake too late, which would otherwise leave
        probes pending past the drain deadline and abort the whole run.
        """
        successes = 0
        timeouts = 0
        deadline = time.monotonic() + self.probe_timeout_s + 0.25
        while self._pending_payloads and time.monotonic() < deadline:
            self.host._expire_probes()
            new_successes, new_timeouts = self._collect_feedback()
            successes += new_successes
            timeouts += new_timeouts
            if self._pending_payloads:
                time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))

        self.host._expire_probes()
        new_successes, new_timeouts = self._collect_feedback()
        successes += new_successes
        timeouts += new_timeouts
        if self._pending_payloads:
            raise RuntimeError("probe responses did not drain before the deadline")
        return successes, timeouts

    @staticmethod
    def _write_rate_csv(path: str | Path, samples: list[RateSample]) -> Path:
        """Write rate and interval feedback samples to CSV."""
        output = Path(path)
        output.parent.mkdir(parents=True, exist_ok=True)
        fieldnames = (
            "elapsed_seconds",
            "rate_pps",
            "successful_replies",
            "timeouts",
            "pending_probes",
            "event",
        )
        with output.open("w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(sample.__dict__ for sample in samples)
        return output

    def run(
        self,
        probe_output: str | Path | None = None,
        rate_output: str | Path | None = None,
    ) -> tuple[ProbeResult, ...]:
        """Pace probes for the configured duration and return their outcomes.

        The Host listener is started if necessary and remains owned by the
        caller. Optional paths write per-probe records and sender-rate samples.
        """
        if (
            probe_output is not None
            and rate_output is not None
            and Path(probe_output).resolve() == Path(rate_output).resolve()
        ):
            raise ValueError("probe_output and rate_output must be different files")
        if self._has_run:
            raise RuntimeError("an AIMDSender instance can only run once")
        self._has_run = True
        self.host.start()

        started_at = time.monotonic()
        ends_at = started_at + self.duration
        next_send = started_at
        next_control = started_at + self.control_interval_s
        self._record_rate(started_at, started_at, 0, 0, "start")
        self._log_event(
            "start",
            destination=self.destination,
            initial_rate_pps=self.rate_pps,
            additive_increase_pps=self.controller.additive_increase_pps,
            multiplicative_decrease_factor=(
                self.controller.multiplicative_decrease_factor
            ),
            duration_s=self.duration,
            control_interval_s=self.control_interval_s,
            probe_timeout_s=self.probe_timeout_s,
        )

        while time.monotonic() < ends_at and not self.stopped_for_silence:
            now = time.monotonic()
            if now >= next_control:
                successes, timeouts = self._collect_feedback()
                self._apply_interval(started_at, now, successes, timeouts)
                next_control += self.control_interval_s
                if next_control <= now:
                    next_control = now + self.control_interval_s

            now = time.monotonic()
            if now < ends_at and now >= next_send and not self.stopped_for_silence:
                self._send_one()
                next_send = time.monotonic() + 1.0 / self.rate_pps

            wait_until = min(ends_at, next_control, next_send)
            wait = wait_until - time.monotonic()
            if wait > 0:
                time.sleep(wait)

        successful_replies, timeouts = self._drain_responses()
        if successful_replies or timeouts:
            now = time.monotonic()
            fresh_timeouts = self._take_fresh_timeouts()
            self.controller.update(successful_replies, fresh_timeouts)
            if fresh_timeouts:
                event = "drain_decrease"
            elif successful_replies:
                event = "drain_increase"
            else:
                event = "drain_hold"
            self._record_rate(
                started_at,
                now,
                successful_replies,
                timeouts,
                event,
            )

        self._probe_results.sort(key=lambda result: result.sent_at)
        if probe_output is not None:
            self.host.write_fixed_rate_csv(
                probe_output,
                tuple(self._probe_results),
            )
        if rate_output is not None:
            self._write_rate_csv(rate_output, self.rate_samples)

        self._log_event(
            "stop",
            sent=len(self._probe_results),
            rounds=len(self.rate_samples) - 1,
            stopped_for_silence=self.stopped_for_silence,
        )
        return tuple(self._probe_results)
