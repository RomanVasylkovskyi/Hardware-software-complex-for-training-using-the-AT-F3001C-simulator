"""
Flight journal: records a training session to CSV files on the server.

One session = one folder <JOURNAL_DIR>/<session_id>/ with
    telemetry.csv  one row per fresh telemetry frame (columns follow data/telemetry_essential.csv,
                   so the file can be replayed by telemetry-service and re-evaluated by
                   analytics-service), plus the analytics state at that moment
    events.csv     flight phase changes, warning on/off, approach status changes, touchdowns
    latency.csv    end-to-end latency samples reported by the connected screens
    session.json   metadata (student, scenario, aircraft, airport) and the session summary

The journal is driven by the aggregator (telemetry and analytics listeners) and by the latency
monitor; it never blocks the stream: rows go to buffered files that are flushed once a second.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
import shutil
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, TextIO, Tuple

try:
    from .latency_monitor import ClientLatencyState, LatencySample, describe
except ImportError:
    from latency_monitor import ClientLatencyState, LatencySample, describe

logger = logging.getLogger("gateway.journal")

JOURNAL_VERSION = 1
SESSION_FILES = ("telemetry.csv", "events.csv", "latency.csv", "vision.csv", "session.json")
SESSION_ID_RE = re.compile(r"^\d{8}T\d{6}Z(?:-\d+)?$")
FLUSH_INTERVAL_SEC = 1.0

# (CSV column, key in the gateway's normalized telemetry). Column names match the recordings in
# data/ so a journal can be replayed and re-analysed with the existing tools.
TELEMETRY_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("total_time", "total_time_sec"),
    ("latitude", "latitude"),
    ("longitude", "longitude"),
    ("altitude_msl_ft", "altitude_msl_ft"),
    ("altitude_agl_ft", "altitude_agl_ft"),
    ("altitude_ind_ft", "altitude_ind_ft"),
    ("barometer_setting_inhg", "barometer_setting_inhg"),
    ("indicated_airspeed_kt", "indicated_airspeed_kt"),
    ("true_airspeed_kt", "true_airspeed_kt"),
    ("groundspeed_kt", "groundspeed_kt"),
    ("vertical_speed_fpm", "vertical_speed_fpm"),
    ("pitch_deg", "pitch_deg"),
    ("roll_deg", "roll_deg"),
    ("heading_true_deg", "heading_true_deg"),
    ("heading_mag_deg", "heading_mag_deg"),
    ("aoa_alpha_deg", "aoa_alpha_deg"),
    ("sideslip_beta_deg", "sideslip_beta_deg"),
    ("on_runway", "on_runway"),
    ("g_load_normal", "g_load_normal"),
    ("g_load_axial", "g_load_axial"),
    ("g_load_side", "g_load_side"),
    ("flap_ratio", "flap_ratio"),
    ("gear_ratio", "gear_ratio"),
    ("elevator_stick", "elevator"),
    ("aileron_stick", "aileron"),
    ("rudder_stick", "rudder"),
    ("throttle_ratio", "throttle_ratio"),
    ("engine_rpm", "engine_rpm"),
    ("fuel_flow_gph", "fuel_flow_gph"),
    ("egt_c", "egt_c"),
    ("oil_press_psi", "oil_press_psi"),
    ("oil_temp_c", "oil_temp_c"),
    ("fuel_qty_gal", "fuel_qty_gal"),
    ("nav1_loc_dots", "nav1_loc_dots"),
    ("nav1_gs_dots", "nav1_gs_dots"),
)
ANALYTICS_COLUMNS = ("flight_phase", "approach_status", "below_gate", "failed_rules", "active_warnings", "copilot_hint")
TELEMETRY_HEADER = (
    ["time_sec"] + [c for c, _ in TELEMETRY_COLUMNS] + list(ANALYTICS_COLUMNS) + ["source_unix", "gateway_unix"]
)
EVENTS_HEADER = ["unix_time", "time_sec", "event", "value", "detail"]
VISION_HEADER = [
    "frame_unix", "gateway_unix", "detected", "confidence", "centerline_offset_norm", "centerline_tilt_deg",
    "lateral_offset_m", "width_px", "inference_ms", "pipeline_ms", "frame_to_gateway_ms", "model",
]
LATENCY_HEADER = [
    "source_unix", "client_id", "device", "view",
    "server_ms", "network_ms", "render_ms", "e2e_ms", "rtt_ms", "sync_uncertainty_ms",
]


class JournalError(RuntimeError):
    """A journal operation that cannot be performed in the current state."""


def _csv_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, float):
        return round(value, 6)
    return value


def _clean_text(value: Any, limit: int = 200) -> str:
    if value is None:
        return ""
    return "".join(ch for ch in str(value) if ch.isprintable()).strip()[:limit]


@dataclass
class _ActiveSession:
    session_id: str
    path: Path
    started_unix: float
    meta: Dict[str, Any]
    telemetry_file: TextIO
    events_file: TextIO
    latency_file: TextIO
    vision_file: TextIO
    telemetry_writer: Any
    events_writer: Any
    latency_writer: Any
    vision_writer: Any
    telemetry_rows: int = 0
    vision_rows: int = 0
    event_rows: int = 0
    latency_rows: int = 0
    last_source_time: Optional[float] = None
    last_row_unix: float = 0.0
    last_flush: float = 0.0
    phase: Optional[str] = None
    approach_status: Optional[str] = None
    below_gate: Optional[bool] = None
    failed_rules: Tuple[str, ...] = ()
    warnings: Tuple[str, ...] = ()
    copilot_primary: str = ""
    hint_counts: Dict[str, int] = field(default_factory=dict)
    touchdowns: List[Dict[str, Any]] = field(default_factory=list)
    seen_touchdowns: set = field(default_factory=set)
    warning_counts: Dict[str, int] = field(default_factory=dict)
    latency_e2e: Dict[str, List[float]] = field(default_factory=dict)


class FlightJournal:
    def __init__(
        self,
        root: Path,
        max_rate_hz: float = 50.0,
        aircraft: str = "",
        airport_icao: str = "",
        runway_ident: str = "",
    ) -> None:
        self.root = Path(root)
        self.min_interval = 1.0 / max_rate_hz if max_rate_hz > 0 else 0.0
        self.aircraft = aircraft
        self.airport_icao = airport_icao
        self.runway_ident = runway_ident
        self._session: Optional[_ActiveSession] = None

    # ------------------------------------------------------------------ state

    @property
    def is_recording(self) -> bool:
        return self._session is not None

    def status(self) -> Dict[str, Any]:
        s = self._session
        if s is None:
            return {"recording": False}
        return {
            "recording": True,
            "session_id": s.session_id,
            "started_unix": s.started_unix,
            "elapsed_sec": round(time.time() - s.started_unix, 1),
            "telemetry_rows": s.telemetry_rows,
            "event_rows": s.event_rows,
            "latency_rows": s.latency_rows,
            "vision_rows": s.vision_rows,
            "meta": s.meta,
        }

    # ------------------------------------------------------------ start / stop

    def start(self, student: str = "", scenario: str = "", notes: str = "") -> Dict[str, Any]:
        if self._session is not None:
            raise JournalError(f"Journal is already recording session {self._session.session_id}")

        self.root.mkdir(parents=True, exist_ok=True)
        now = time.time()
        base_id = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        session_id, path = base_id, self.root / base_id
        suffix = 1
        while path.exists():
            suffix += 1
            session_id = f"{base_id}-{suffix}"
            path = self.root / session_id
        path.mkdir(parents=True)

        meta = {
            "student": _clean_text(student, 120),
            "scenario": _clean_text(scenario, 120),
            "notes": _clean_text(notes, 1000),
            "aircraft": self.aircraft,
            "airport_icao": self.airport_icao,
            "runway_ident": self.runway_ident,
        }

        files: List[TextIO] = []
        try:
            for name in ("telemetry.csv", "events.csv", "latency.csv", "vision.csv"):
                files.append(open(path / name, "w", newline="", encoding="utf-8"))
        except OSError:
            for f in files:
                f.close()
            raise
        telemetry_file, events_file, latency_file, vision_file = files

        session = _ActiveSession(
            session_id=session_id,
            path=path,
            started_unix=now,
            meta=meta,
            telemetry_file=telemetry_file,
            events_file=events_file,
            latency_file=latency_file,
            vision_file=vision_file,
            telemetry_writer=csv.writer(telemetry_file),
            events_writer=csv.writer(events_file),
            latency_writer=csv.writer(latency_file),
            vision_writer=csv.writer(vision_file),
            last_flush=now,
        )
        session.telemetry_writer.writerow(TELEMETRY_HEADER)
        session.events_writer.writerow(EVENTS_HEADER)
        session.latency_writer.writerow(LATENCY_HEADER)
        session.vision_writer.writerow(VISION_HEADER)
        self._session = session
        self._event(session, now, "SESSION_START", "", meta)
        self._write_session_json(session, stopped_unix=None)
        self._flush(session)
        logger.info("Flight journal started: %s", path)
        return self.status()

    def stop(self) -> Dict[str, Any]:
        s = self._session
        if s is None:
            raise JournalError("Journal is not recording")
        now = time.time()
        self._event(s, now, "SESSION_STOP", "", {"telemetry_rows": s.telemetry_rows})
        summary = self._write_session_json(s, stopped_unix=now)
        for f in (s.telemetry_file, s.events_file, s.latency_file, s.vision_file):
            f.close()
        self._session = None
        logger.info("Flight journal stopped: %s (%d telemetry rows)", s.path, s.telemetry_rows)
        return summary

    def close(self) -> None:
        """Stop an active session on shutdown so its files are complete."""
        if self._session is not None:
            self.stop()

    # -------------------------------------------------------------- listeners

    def on_telemetry(self, telemetry: Dict[str, Any], source_time: Optional[float], gateway_rx: float) -> None:
        s = self._session
        if s is None:
            return
        # Only fresh frames: telemetry-service resends its last snapshot as a heartbeat.
        if source_time is not None and source_time == s.last_source_time:
            return
        if self.min_interval and (gateway_rx - s.last_row_unix) < self.min_interval:
            return
        s.last_source_time = source_time
        s.last_row_unix = gateway_rx

        row: List[Any] = [round(gateway_rx - s.started_unix, 3)]
        row.extend(_csv_value(telemetry.get(key)) for _, key in TELEMETRY_COLUMNS)
        row.extend([
            s.phase or "",
            s.approach_status or "",
            _csv_value(s.below_gate),
            "|".join(s.failed_rules),
            "|".join(s.warnings),
            s.copilot_primary,
            _csv_value(source_time),
            round(gateway_rx, 6),
        ])
        s.telemetry_writer.writerow(row)
        s.telemetry_rows += 1
        self._maybe_flush(s, gateway_rx)

    def on_analytics(self, result: Dict[str, Any], gateway_rx: float) -> None:
        s = self._session
        if s is None or not isinstance(result, dict):
            return

        phase_info = result.get("flight_phase") or {}
        phase = phase_info.get("phase") if isinstance(phase_info, dict) else None
        if phase and phase != s.phase:
            self._event(s, gateway_rx, "PHASE", phase, {"previous": s.phase})
            s.phase = phase

        stab = result.get("stabilized_approach") or {}
        if isinstance(stab, dict):
            status = stab.get("status")
            failed = tuple(stab.get("failed_rules") or ())
            below = stab.get("is_below_gate")
            if status and (status != s.approach_status or failed != s.failed_rules):
                self._event(s, gateway_rx, "APPROACH_STATUS", status, {
                    "failed_rules": list(failed),
                    "gate_applied": stab.get("gate_applied"),
                    "is_below_gate": below,
                    "altitude_agl_ft": stab.get("altitude_agl_ft"),
                })
            s.approach_status = status
            s.failed_rules = failed
            s.below_gate = below if isinstance(below, bool) else None

        warnings_block = result.get("warnings") or {}
        active = warnings_block.get("active_warnings") if isinstance(warnings_block, dict) else None
        current = tuple(w for w in (active or []) if isinstance(w, str))
        for w in current:
            if w not in s.warnings:
                s.warning_counts[w] = s.warning_counts.get(w, 0) + 1
                self._event(s, gateway_rx, "WARNING_ON", w, self._warning_detail(warnings_block, w))
        for w in s.warnings:
            if w not in current:
                self._event(s, gateway_rx, "WARNING_OFF", w, None)
        s.warnings = current

        copilot = result.get("copilot")
        if isinstance(copilot, dict):
            primary = copilot.get("primary")
            s.copilot_primary = primary.get("id", "") if isinstance(primary, dict) else ""
            hints = {h.get("id"): h for h in copilot.get("hints") or [] if isinstance(h, dict)}
            for hint_id in copilot.get("new_hint_ids") or []:
                hint = hints.get(hint_id) or {}
                s.hint_counts[hint_id] = s.hint_counts.get(hint_id, 0) + 1
                self._event(s, gateway_rx, "COPILOT_HINT", hint_id, {
                    "level": hint.get("level"), "category": hint.get("category"), "text": hint.get("text"),
                })

        landing = result.get("landing_score") or {}
        if isinstance(landing, dict) and landing.get("status") == "TOUCHDOWN_EVALUATED":
            td_id = landing.get("touchdown_id")
            if td_id not in s.seen_touchdowns:
                s.seen_touchdowns.add(td_id)
                s.touchdowns.append(landing)
                self._event(s, gateway_rx, "TOUCHDOWN", landing.get("landing_score"), landing)

        self._maybe_flush(s, gateway_rx)

    def on_latency_samples(self, client: ClientLatencyState, samples: Sequence[LatencySample]) -> None:
        s = self._session
        if s is None:
            return
        sync = None if client.rtt_min_ms is None else round(client.rtt_min_ms / 2.0, 2)
        series = s.latency_e2e.setdefault(f"{client.device or client.client_id} [{client.view}]", [])
        for sample in samples:
            if sample.source_time < s.started_unix:
                continue
            s.latency_writer.writerow([
                round(sample.source_time, 6), client.client_id, client.device, client.view,
                round(sample.server_ms, 2), round(sample.network_ms, 2), round(sample.render_ms, 2),
                round(sample.e2e_ms, 2), _csv_value(client.rtt_ms), _csv_value(sync),
            ])
            series.append(sample.e2e_ms)
            s.latency_rows += 1
        self._maybe_flush(s, time.time())

    def on_vision(self, result: Dict[str, Any]) -> None:
        s = self._session
        if s is None:
            return
        geometry = result.get("geometry") or {}
        frame_t, gw_t = result.get("frame_time"), result.get("gateway_time")
        s.vision_writer.writerow([
            _csv_value(frame_t), _csv_value(gw_t), _csv_value(result.get("detected")),
            _csv_value(result.get("confidence")), _csv_value(geometry.get("centerline_offset_norm")),
            _csv_value(geometry.get("centerline_tilt_deg")), _csv_value(geometry.get("lateral_offset_m")),
            _csv_value(geometry.get("width_px")), _csv_value(result.get("inference_ms")),
            _csv_value(result.get("pipeline_ms")),
            "" if frame_t is None or gw_t is None else round((gw_t - frame_t) * 1000.0, 2),
            result.get("model", ""),
        ])
        s.vision_rows += 1
        self._maybe_flush(s, time.time())

    # -------------------------------------------------------------- sessions

    def list_sessions(self) -> List[Dict[str, Any]]:
        if not self.root.is_dir():
            return []
        sessions = []
        for path in sorted(self.root.iterdir(), reverse=True):
            if not path.is_dir() or not SESSION_ID_RE.match(path.name):
                continue
            info: Dict[str, Any] = {"session_id": path.name}
            meta_path = path / "session.json"
            try:
                info.update(json.loads(meta_path.read_text(encoding="utf-8")))
            except FileNotFoundError:
                info["error"] = "session.json missing"
            except (OSError, json.JSONDecodeError) as e:
                info["error"] = f"session.json unreadable: {e}"
            info["files"] = {
                name: (path / name).stat().st_size for name in SESSION_FILES if (path / name).is_file()
            }
            info["recording"] = self._session is not None and self._session.session_id == path.name
            sessions.append(info)
        return sessions

    def session_file(self, session_id: str, file_name: str) -> Path:
        """Resolve a session file; only known names inside known session folders are served."""
        if not SESSION_ID_RE.match(session_id or ""):
            raise FileNotFoundError("Unknown session")
        if file_name not in SESSION_FILES:
            raise FileNotFoundError("Unknown journal file")
        if self._session is not None and self._session.session_id == session_id:
            self._flush(self._session)
        path = self.root / session_id / file_name
        if not path.is_file():
            raise FileNotFoundError(f"{file_name} not found in session {session_id}")
        return path

    def delete_session(self, session_id: str) -> None:
        """Remove a finished session folder; the session being recorded cannot be deleted."""
        if not SESSION_ID_RE.match(session_id or ""):
            raise FileNotFoundError("Unknown session")
        if self._session is not None and self._session.session_id == session_id:
            raise JournalError("Stop the recording before deleting this session")
        path = self.root / session_id
        if not path.is_dir():
            raise FileNotFoundError("Unknown session")
        shutil.rmtree(path)
        logger.info("Flight journal session deleted: %s", path)

    def session_archive(self, session_id: str) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            found = False
            for name in SESSION_FILES:
                try:
                    path = self.session_file(session_id, name)
                except FileNotFoundError:
                    continue
                zf.write(path, arcname=f"{session_id}/{name}")
                found = True
        if not found:
            raise FileNotFoundError("Unknown session")
        return buffer.getvalue()

    # -------------------------------------------------------------- internals

    @staticmethod
    def _warning_detail(warnings_block: Dict[str, Any], name: str) -> Optional[Dict[str, Any]]:
        details = warnings_block.get("details")
        if isinstance(details, dict) and isinstance(details.get(name), dict):
            return details[name]
        return None

    def _event(self, s: _ActiveSession, unix_time: float, event: str, value: Any, detail: Any) -> None:
        s.events_writer.writerow([
            round(unix_time, 6),
            round(unix_time - s.started_unix, 3),
            event,
            _csv_value(value),
            "" if detail is None else json.dumps(detail, ensure_ascii=False, separators=(",", ":"), default=str),
        ])
        s.event_rows += 1

    def _maybe_flush(self, s: _ActiveSession, now: float) -> None:
        if now - s.last_flush >= FLUSH_INTERVAL_SEC:
            self._flush(s)

    @staticmethod
    def _flush(s: _ActiveSession) -> None:
        for f in (s.telemetry_file, s.events_file, s.latency_file, s.vision_file):
            f.flush()
        s.last_flush = time.time()

    def _write_session_json(self, s: _ActiveSession, stopped_unix: Optional[float]) -> Dict[str, Any]:
        def iso(ts: Optional[float]) -> Optional[str]:
            return None if ts is None else datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()

        summary = {
            "journal_version": JOURNAL_VERSION,
            "session_id": s.session_id,
            "status": "recording" if stopped_unix is None else "complete",
            "started_utc": iso(s.started_unix),
            "stopped_utc": iso(stopped_unix),
            "duration_sec": None if stopped_unix is None else round(stopped_unix - s.started_unix, 1),
            **s.meta,
            "telemetry_rows": s.telemetry_rows,
            "event_rows": s.event_rows,
            "latency_rows": s.latency_rows,
            "vision_rows": s.vision_rows,
            "warning_onsets": dict(s.warning_counts),
            "copilot_hint_onsets": dict(s.hint_counts),
            "touchdowns": [
                {
                    "touchdown_id": td.get("touchdown_id"),
                    "landing_score": td.get("landing_score"),
                    "rating": td.get("rating"),
                    "touchdown_time_sec": td.get("touchdown_time_sec"),
                }
                for td in s.touchdowns
            ],
            "latency_e2e_ms": {name: describe(values) for name, values in s.latency_e2e.items()},
        }
        tmp = s.path / "session.json.tmp"
        tmp.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(s.path / "session.json")
        return summary
