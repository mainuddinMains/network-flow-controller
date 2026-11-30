"""Pace host echo probes with an AIMD congestion controller.

The sender only uses information a real end host has: which of its own
probes were answered, which timed out, and the measured RTTs. It never
inspects router state or router logs.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from src.algorithm import AIMDController
from src.simulator.host import HEADER_SIZE, MAX_PACKET_SIZE_B, Host
from src.telemetry.netlog import format_event, get_device_logger

# Pacing limits in packets per second. The upper bound stops the rate from
# exploding on localhost, where RTTs are well under a millisecond.
DEFAULT_MIN_RATE_PPS = 1.0
DEFAULT_MAX_RATE_PPS = 1000.0

# Lower bound on the probe timeout, in seconds.
DEFAULT_MIN_TIMEOUT_S = 0.2


@dataclass(frozen=True)
class RateSample:
    """Sender state recorded after one feedback round."""

    elapsed: float
    rate_pps: float
    cwnd: float
    srtt: float
    loss: bool


class AIMDSender:
    """Send paced echo probes from a host and adapt the rate with AIMD.

    Once per smoothed RTT the sender collects the probes that finished since
    the previous round. A round with any timeout counts as one loss event and
    halves the window; a round with replies and no timeouts adds one packet.
    The pacing rate is ``cwnd / srtt`` packets per second.

    :param host: A started :class:`Host` that sends the probes.
    :param destination: Virtual address of the receiving host.
    :param payload: Probe payload; its size plus the header is the packet size.
    :param duration: Seconds to keep sending.
    :param initial_cwnd: Starting window in packets.
    :param initial_rtt: RTT estimate in seconds before the first sample.
    :param min_rate: Lowest pacing rate in packets per second.
    :param max_rate: Highest pacing rate in packets per second.
    :param min_timeout: Lowest probe timeout in seconds.
    """

    def __init__(
        self,
        host: Host,
        destination: int,
        payload: bytes = b"x" * 100,
        duration: float = 30.0,
        initial_cwnd: float = 1.0,
        initial_rtt: float = 0.05,
        min_rate: float = DEFAULT_MIN_RATE_PPS,
        max_rate: float = DEFAULT_MAX_RATE_PPS,
        min_timeout: float = DEFAULT_MIN_TIMEOUT_S,
    ) -> None:
        """Validate settings and create the controller."""
        if (
            not isinstance(destination, int)
            or isinstance(destination, bool)
            or not 0 <= destination <= 0xFFFF
        ):
            raise ValueError("destination must be an integer between 0 and 65535")
        if HEADER_SIZE + len(payload) > MAX_PACKET_SIZE_B:
            raise ValueError("payload is too large for one packet")
        if duration <= 0:
            raise ValueError("duration must be positive")
        if not 0 < min_rate <= max_rate:
            raise ValueError("rates must satisfy 0 < min_rate <= max_rate")
        if min_timeout <= 0:
            raise ValueError("min_timeout must be positive")

        self.host = host
        self.destination = destination
        self.payload = bytes(payload)
        self.duration = float(duration)
        self.min_rate = float(min_rate)
        self.max_rate = float(max_rate)
        self.min_timeout = float(min_timeout)
        self.controller = AIMDController(
            cwnd=initial_cwnd,
            initial_rtt=initial_rtt,
            mss=HEADER_SIZE + len(self.payload),
        )
        self.rate_log: list[RateSample] = []
        self.sent = 0
        self.send_errors = 0
        self._results_seen = len(host.probe_results())
        self._start = 0.0
        self._logger = get_device_logger(f"aimd-{host.virtual_address}")

    @property
    def rate_pps(self) -> float:
        """Return the current pacing rate in packets per second."""
        rate = self.controller.cwnd / self.controller.rtt_estimate
        return min(self.max_rate, max(self.min_rate, rate))

    @property
    def probe_timeout(self) -> float:
        """Return the timeout given to each new probe, in seconds."""
        return max(self.min_timeout, 4 * self.controller.rtt_estimate)

    def _log_event(self, event: str, _level: int = logging.INFO, **fields) -> None:
        self._logger.log(_level, format_event(event, **fields))

    def _collect_feedback(self) -> dict:
        """Summarize the probes that finished since the previous round."""
        results = self.host.probe_results()
        new = results[self._results_seen:]
        self._results_seen = len(results)
        rtts = [r.rtt for r in new if r.status == "success" and r.rtt]
        return {
            "loss": any(r.status == "timeout" for r in new),
            "rtt": sum(rtts) / len(rtts) if rtts else None,
            "bytes_acked": len(rtts) * self.controller.mss,
        }

    def _round(self, now: float) -> None:
        """Apply one round of feedback and record the new rate."""
        feedback = self._collect_feedback()
        old_rate = self.rate_pps
        self.controller.step(feedback)
        sample = RateSample(
            elapsed=now - self._start,
            rate_pps=self.rate_pps,
            cwnd=self.controller.cwnd,
            srtt=self.controller.rtt_estimate,
            loss=bool(feedback["loss"]),
        )
        self.rate_log.append(sample)
        if sample.rate_pps != old_rate:
            self._log_event(
                "rate",
                elapsed_s=f"{sample.elapsed:.3f}",
                rate_pps=f"{sample.rate_pps:.2f}",
                cwnd=f"{sample.cwnd:.2f}",
                srtt_ms=f"{sample.srtt * 1000:.2f}",
                loss=sample.loss,
            )

    def _send_one(self) -> None:
        try:
            self.host.send_probe(
                self.destination, self.payload, timeout=self.probe_timeout
            )
            self.sent += 1
        except (OSError, RuntimeError, ValueError) as error:
            self.send_errors += 1
            self._log_event(
                "error",
                _level=logging.WARNING,
                reason="probe_send_failed",
                error=repr(error),
            )

    def run(self) -> list[RateSample]:
        """Send paced probes for ``duration`` seconds and return the rate log.

        After sending stops, the sender waits for outstanding probes to be
        answered or to time out, then applies one final feedback round.
        """
        self._start = now = time.monotonic()
        end = self._start + self.duration
        next_send = self._start
        next_round = self._start + self.controller.rtt_estimate
        self._log_event(
            "start",
            destination=self.destination,
            packet_bytes=self.controller.mss,
            duration_s=self.duration,
        )

        while now < end:
            if now >= next_send:
                self._send_one()
                # Never schedule in the past, so a rate jump cannot cause a burst.
                next_send = max(next_send + 1.0 / self.rate_pps, now)
            if now >= next_round:
                self._round(now)
                next_round = now + self.controller.rtt_estimate
            wait = min(next_send, next_round, end) - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            now = time.monotonic()

        drain_deadline = time.monotonic() + self.probe_timeout + 0.5
        while self.host.outstanding_probe_ids() and time.monotonic() < drain_deadline:
            time.sleep(0.01)
        self._round(time.monotonic())

        self._log_event(
            "stop", sent=self.sent, send_errors=self.send_errors,
            rounds=len(self.rate_log),
        )
        return list(self.rate_log)
