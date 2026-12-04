"""
End-to-end latency monitor.

The chain measured for every fresh telemetry frame:

    UDP datagram received by telemetry-service   source_time   (server clock)
    unified payload sent by the gateway          gateway_time  (server clock)
    WebSocket message received by the client     client_rx     (client clock -> server clock)
    next animation frame on the client           client_paint  (client clock -> server clock)

telemetry-service and the gateway run as containers on the same host, so source_time and
gateway_time share one clock. A client converts its own times to the server clock with the
offset it estimates from ping/pong (the sample with the lowest round trip is used), so each
client-side component carries an uncertainty of at most half that round trip, which the client
reports and the summary keeps.

X-Plane does not timestamp its DATA datagrams, so the transit from X-Plane to the server's
network stack is outside the measured chain (on one PC or a wired LAN it is well below 1 ms).
"""

from __future__ import annotations

import logging
import math
import statistics
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence

logger = logging.getLogger("gateway.latency")

# A sample outside this range is a clock-sync glitch or a stale frame, not a latency.
MIN_COMPONENT_SEC = -0.05
MAX_COMPONENT_SEC = 10.0
MAX_SAMPLES_PER_REPORT = 600
MAX_CLIENTS = 64
WINDOW_SAMPLES = 5000


@dataclass(frozen=True)
class LatencySample:
    """One fresh telemetry frame as seen by one client. Times in seconds, server clock."""

    source_time: float
    gateway_time: float
    client_rx: float
    client_paint: float

    @property
    def server_ms(self) -> float:
        return (self.gateway_time - self.source_time) * 1000.0

    @property
    def network_ms(self) -> float:
        return (self.client_rx - self.gateway_time) * 1000.0

    @property
    def render_ms(self) -> float:
        return (self.client_paint - self.client_rx) * 1000.0

    @property
    def e2e_ms(self) -> float:
        return (self.client_paint - self.source_time) * 1000.0


@dataclass
class ClientLatencyState:
    client_id: str
    view: str
    device: str
    user_agent: str
    samples: Deque[LatencySample] = field(default_factory=lambda: deque(maxlen=WINDOW_SAMPLES))
    rejected: int = 0
    reports: int = 0
    rtt_ms: Optional[float] = None
    rtt_min_ms: Optional[float] = None
    hz_payload: Optional[float] = None
    hz_fresh: Optional[float] = None
    last_report: float = 0.0


SampleListener = Callable[[ClientLatencyState, Sequence[LatencySample]], None]


def describe(values: Sequence[float]) -> Optional[Dict[str, float]]:
    """n, mean, min, p50, p95, p99, max of a series (ms), or None when it is empty."""
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)

    def pct(p: float) -> float:
        # Linear interpolation between closest ranks (same as numpy's default).
        if n == 1:
            return ordered[0]
        pos = (n - 1) * p
        lo = math.floor(pos)
        hi = min(lo + 1, n - 1)
        return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)

    return {
        "n": n,
        "mean": round(statistics.fmean(ordered), 2),
        "min": round(ordered[0], 2),
        "p50": round(pct(0.50), 2),
        "p95": round(pct(0.95), 2),
        "p99": round(pct(0.99), 2),
        "max": round(ordered[-1], 2),
    }


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def clean_text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value if ch.isprintable())[:limit]


class LatencyMonitor:
    def __init__(self) -> None:
        self.clients: Dict[str, ClientLatencyState] = {}
        # Telemetry-service -> gateway hop, measured on every fresh frame (same clock).
        self.ingest_ms: Deque[float] = deque(maxlen=WINDOW_SAMPLES)
        self.sample_listeners: List[SampleListener] = []
        self.started_at = time.time()
        self._last_ingest_source: Optional[float] = None
        # The gateway turns this on only while the flight journal records (see main.py).
        self.enabled = True

    def reset(self) -> None:
        self.clients.clear()
        self.ingest_ms.clear()
        self.started_at = time.time()
        self._last_ingest_source = None

    def record_ingest(self, source_time: float, gateway_rx_time: float) -> None:
        if not self.enabled:
            return
        # telemetry-service resends its last snapshot as a heartbeat: count each frame once.
        if source_time == self._last_ingest_source:
            return
        self._last_ingest_source = source_time
        delta = gateway_rx_time - source_time
        if MIN_COMPONENT_SEC <= delta <= MAX_COMPONENT_SEC:
            self.ingest_ms.append(delta * 1000.0)

    def add_report(self, report: Dict[str, Any]) -> int:
        """
        Accept a client's latency report. Returns the number of samples kept.
        Raises ValueError for a malformed report. Ignored (returns 0) while the monitor is disabled.
        """
        if not self.enabled:
            return 0
        client_id = clean_text(report.get("client_id"), 64)
        if not client_id:
            raise ValueError("latency_report without client_id")
        raw_samples = report.get("samples")
        if not isinstance(raw_samples, list):
            raise ValueError("latency_report samples must be a list")
        if len(raw_samples) > MAX_SAMPLES_PER_REPORT:
            raise ValueError(f"latency_report has more than {MAX_SAMPLES_PER_REPORT} samples")

        state = self.clients.get(client_id)
        if state is None:
            if len(self.clients) >= MAX_CLIENTS:
                oldest = min(self.clients.values(), key=lambda s: s.last_report)
                del self.clients[oldest.client_id]
            state = ClientLatencyState(
                client_id=client_id,
                view=clean_text(report.get("view"), 32) or "unknown",
                device=clean_text(report.get("device"), 64),
                user_agent=clean_text(report.get("user_agent"), 200),
            )
            self.clients[client_id] = state

        state.reports += 1
        state.last_report = time.time()
        state.view = clean_text(report.get("view"), 32) or state.view
        state.device = clean_text(report.get("device"), 64)  # the screen may be renamed at any time
        state.rtt_ms = _finite(report.get("rtt_ms"))
        state.rtt_min_ms = _finite(report.get("rtt_min_ms"))
        state.hz_payload = _finite(report.get("hz_payload"))
        state.hz_fresh = _finite(report.get("hz_fresh"))

        accepted: List[LatencySample] = []
        for raw in raw_samples:
            sample = self._parse_sample(raw)
            if sample is None:
                state.rejected += 1
                continue
            accepted.append(sample)
        state.samples.extend(accepted)

        if accepted:
            for listener in list(self.sample_listeners):
                try:
                    listener(state, accepted)
                except Exception:
                    logger.exception("Latency sample listener failed")
        return len(accepted)

    @staticmethod
    def _parse_sample(raw: Any) -> Optional[LatencySample]:
        if not isinstance(raw, (list, tuple)) or len(raw) != 4:
            return None
        values = [_finite(v) for v in raw]
        if any(v is None for v in values):
            return None
        sample = LatencySample(*values)  # type: ignore[arg-type]
        for component in (sample.server_ms, sample.network_ms, sample.render_ms):
            if not (MIN_COMPONENT_SEC * 1000.0 <= component <= MAX_COMPONENT_SEC * 1000.0):
                return None
        return sample

    def client_summary(self, state: ClientLatencyState) -> Dict[str, Any]:
        samples = list(state.samples)
        return {
            "client_id": state.client_id,
            "view": state.view,
            "device": state.device,
            "user_agent": state.user_agent,
            "reports": state.reports,
            "rejected_samples": state.rejected,
            "seconds_since_report": round(time.time() - state.last_report, 1),
            "rtt_ms": state.rtt_ms,
            "sync_uncertainty_ms": None if state.rtt_min_ms is None else round(state.rtt_min_ms / 2.0, 2),
            "hz_payload": state.hz_payload,
            "hz_fresh": state.hz_fresh,
            "e2e_ms": describe([s.e2e_ms for s in samples]),
            "server_ms": describe([s.server_ms for s in samples]),
            "network_ms": describe([s.network_ms for s in samples]),
            "render_ms": describe([s.render_ms for s in samples]),
        }

    def summary(self) -> Dict[str, Any]:
        return {
            "since_unix": self.started_at,
            "ingest_ms": describe(list(self.ingest_ms)),
            "clients": [self.client_summary(s) for s in self.clients.values()],
        }
