"""
Real binary parser for X-Plane 11 UDP packets.

Protocol details:
- Standard port: 49000
- Packet header: b'DATA\x00' (5 bytes)
- Payload: N records of 36 bytes each (total packet length: 5 + N * 36)
- Record structure:
    - 4 bytes int32 (channel ID, little-endian)
    - 32 bytes 8 x float32 (values, little-endian)
- Unassigned / empty channel indices send -999.0:
    - Parsed strictly as None (never 0.0 or synthetic defaults).
- Tracks per-channel timestamps, packet arrival rates, dropped packets, and data staleness.
"""

from collections import deque
from datetime import datetime, timezone
import math
import struct
import time
from typing import Dict, List, Optional, Tuple

try:
    from .models import (
        Attitude,
        Autopilot,
        ChannelQuality,
        ConnectionStatus,
        Controls,
        Dynamics,
        Engine,
        FlightTimes,
        NavRadio,
        Position,
        SimulatorStatus,
        Speeds,
        TelemetrySnapshot,
    )
except ImportError:
    from models import (
        Attitude,
        Autopilot,
        ChannelQuality,
        ConnectionStatus,
        Controls,
        Dynamics,
        Engine,
        FlightTimes,
        NavRadio,
        Position,
        SimulatorStatus,
        Speeds,
        TelemetrySnapshot,
    )


# X-Plane 11 UDP binary constants
XPLANE_DATA_HEADER = b"DATA\x00"
RECORD_BYTE_SIZE = 36  # 4 bytes int32 + 8 * 4 bytes float32
XPLANE_NULL_VALUE = -999.0
NULL_FLOAT_TOLERANCE = 1e-2


# Deflections beyond this are not instrument readings (full scale is 2.5 dots).
MAX_NAV_DEFLECTION_DOTS = 5.0


def parse_row_field(spec: Optional[str]) -> Optional[Tuple[int, int]]:
    """
    Parse a "row:index" spec (X-Plane Data Output row number, value index 0..7) or return None
    for an empty spec. Raises ValueError for a malformed one, so a typo in the configuration is
    reported at startup instead of silently reading the wrong value.
    """
    if spec is None or not str(spec).strip():
        return None
    try:
        row_text, index_text = str(spec).split(":")
        row, index = int(row_text), int(index_text)
    except ValueError as e:
        raise ValueError(f"Expected 'row:index', got {spec!r}") from e
    if row < 0 or not 0 <= index <= 7:
        raise ValueError(f"Row must be >= 0 and index 0..7, got {spec!r}")
    return row, index


def is_xplane_null(value: float) -> bool:
    """
    Check if an X-Plane float value represents an unassigned/empty sentinel (-999.0)
    or invalid float (NaN / Inf).
    """
    if math.isnan(value) or math.isinf(value):
        return True
    return abs(value - XPLANE_NULL_VALUE) < NULL_FLOAT_TOLERANCE


def parse_xplane_datagram(data: bytes) -> Tuple[Optional[Dict[int, List[Optional[float]]]], Optional[str]]:
    """
    Parse a raw X-Plane 11 UDP datagram into channel records.
    Returns (channel_data_dict, error_string).
    """
    if len(data) < 5:
        return None, f"Datagram too short ({len(data)} bytes, min required is 5 bytes)"

    if not data.startswith(b"DATA"):
        return None, f"Invalid packet header: {data[:5]!r}, expected to start with b'DATA'"

    payload = data[5:]
    if len(payload) % RECORD_BYTE_SIZE != 0:
        return None, (
            f"Corrupted payload size: {len(payload)} bytes is not a multiple of {RECORD_BYTE_SIZE} "
            f"(extra {len(payload) % RECORD_BYTE_SIZE} bytes)"
        )

    num_records = len(payload) // RECORD_BYTE_SIZE
    channels: Dict[int, List[Optional[float]]] = {}

    for i in range(num_records):
        offset = i * RECORD_BYTE_SIZE
        record_bytes = payload[offset : offset + RECORD_BYTE_SIZE]

        # Unpack: int32 channel, followed by 8 float32 values
        try:
            channel_id, *raw_floats = struct.unpack("<i8f", record_bytes)
        except struct.error as e:
            return None, f"Struct unpack error at record {i}: {e}"

        parsed_values: List[Optional[float]] = []
        for val in raw_floats:
            if is_xplane_null(val):
                parsed_values.append(None)
            else:
                # Store cleaned float rounded to 5 decimal places for numerical stability
                parsed_values.append(round(float(val), 5))

        channels[channel_id] = parsed_values

    return channels, None


class TelemetryParser:
    """
    Stateful telemetry parser that aggregates incoming X-Plane packets,
    tracks per-channel freshness, packet rates, dropped packets,
    and constructs strict TelemetrySnapshot objects.
    """

    def __init__(
        self,
        stale_timeout_sec: float = 1.0,
        offline_timeout_sec: float = 3.0,
        expected_interval_sec: float = 0.05,
    ):
        self.stale_timeout_sec = stale_timeout_sec
        self.offline_timeout_sec = offline_timeout_sec
        self.expected_interval_sec = expected_interval_sec

        # Raw channel state
        self._raw_channels: Dict[int, List[Optional[float]]] = {}
        self._channel_last_seen: Dict[int, float] = {}

        # Packet reception statistics
        self._packets_received = 0
        self._packets_corrupted = 0
        self._packets_dropped = 0
        self._last_packet_monotonic: Optional[float] = None
        self._last_packet_wallclock: Optional[datetime] = None
        self._recent_packet_times: deque = deque(maxlen=100)

        # Active errors log
        self._active_errors: List[str] = []

        # Replay mode tracking
        self.replay_mode = False
        self.replay_progress_pct: Optional[float] = None
        self.airport_icao: str = "UKLL"

        # NAV1 deflection source: (row, value index) in the X-Plane Data Output, or None.
        # The row numbering is taken from the simulator's Data Output screen, not assumed here.
        self.nav1_loc_field: Optional[Tuple[int, int]] = None
        self.nav1_gs_field: Optional[Tuple[int, int]] = None

    def reset(self) -> None:
        """Reset parser state."""
        self._raw_channels.clear()
        self._channel_last_seen.clear()
        self._packets_received = 0
        self._packets_corrupted = 0
        self._packets_dropped = 0
        self._last_packet_monotonic = None
        self._last_packet_wallclock = None
        self._recent_packet_times.clear()
        self._active_errors.clear()
        self.replay_progress_pct = None

    def process_packet(
        self, data: bytes, receive_monotonic: Optional[float] = None
    ) -> Tuple[Optional[TelemetrySnapshot], Optional[str]]:
        """
        Ingest a raw binary UDP packet from X-Plane.
        Returns (snapshot, error_message).
        """
        now = receive_monotonic if receive_monotonic is not None else time.monotonic()
        now_dt = datetime.now(timezone.utc)

        channels, err = parse_xplane_datagram(data)
        if err:
            self._packets_corrupted += 1
            if err not in self._active_errors:
                self._active_errors.append(err)
                # Keep active errors list bounded
                if len(self._active_errors) > 10:
                    self._active_errors.pop(0)
            return None, err

        # Successful packet receipt
        self._packets_received += 1
        self._recent_packet_times.append(now)

        # Detect packet gaps / drops
        if self._last_packet_monotonic is not None:
            gap = now - self._last_packet_monotonic
            # If gap > 2.5x expected interval and gap < offline threshold, estimate dropped packets
            if gap > (self.expected_interval_sec * 2.5) and gap < self.offline_timeout_sec:
                dropped_in_gap = max(1, int(round(gap / self.expected_interval_sec)) - 1)
                self._packets_dropped += dropped_in_gap

        self._last_packet_monotonic = now
        self._last_packet_wallclock = now_dt

        # Update per-channel data and timestamps
        assert channels is not None
        for ch_id, values in channels.items():
            self._raw_channels[ch_id] = values
            self._channel_last_seen[ch_id] = now

        # Clear resolved connection errors
        self._active_errors = [e for e in self._active_errors if not e.startswith("Simulator connection")]

        snapshot = self._build_snapshot(now=now, now_dt=now_dt)
        return snapshot, None

    def check_staleness(
        self, now_monotonic: Optional[float] = None
    ) -> TelemetrySnapshot:
        """
        Evaluate channel staleness and connection status against the current time.
        Called periodically by server watchdog.
        """
        now = now_monotonic if now_monotonic is not None else time.monotonic()
        now_dt = datetime.now(timezone.utc)
        return self._build_snapshot(now=now, now_dt=now_dt)

    def _calculate_packet_rate(self, now: float) -> float:
        """Calculate incoming packet rate in Hz over recent packet window."""
        # Purge packet timestamps older than 2.0s
        while self._recent_packet_times and (now - self._recent_packet_times[0]) > 2.0:
            self._recent_packet_times.popleft()

        if len(self._recent_packet_times) < 2:
            return 0.0

        time_span = self._recent_packet_times[-1] - self._recent_packet_times[0]
        if time_span <= 0:
            return 0.0

        return round((len(self._recent_packet_times) - 1) / time_span, 1)

    def _determine_channel_quality(self, channel_id: int, now: float) -> ChannelQuality:
        """Evaluate quality for a specific X-Plane channel."""
        if channel_id not in self._channel_last_seen:
            return ChannelQuality.NO_SIGNAL

        age = now - self._channel_last_seen[channel_id]
        if age > self.stale_timeout_sec:
            return ChannelQuality.STALE

        values = self._raw_channels.get(channel_id, [])
        if not values or all(v is None for v in values):
            return ChannelQuality.NO_DATA

        return ChannelQuality.GOOD

    def _build_snapshot(self, now: float, now_dt: datetime) -> TelemetrySnapshot:
        """Construct the complete TelemetrySnapshot from current parser state."""
        packet_rate = self._calculate_packet_rate(now)

        # Connection status determination
        time_since_last_packet: Optional[float] = None
        if self._last_packet_monotonic is not None:
            time_since_last_packet = round(now - self._last_packet_monotonic, 3)

        errors_copy = list(self._active_errors)

        if self._last_packet_monotonic is None:
            conn_status = ConnectionStatus.REPLAY if self.replay_mode else ConnectionStatus.OFFLINE
            if not self.replay_mode:
                msg = "No telemetry received from simulator (offline)"
                if msg not in errors_copy:
                    errors_copy.append(msg)
        elif time_since_last_packet is not None and time_since_last_packet > self.offline_timeout_sec:
            conn_status = ConnectionStatus.OFFLINE
            msg = "Simulator connection lost"
            if msg not in errors_copy:
                errors_copy.append(msg)
        elif time_since_last_packet is not None and time_since_last_packet > self.stale_timeout_sec:
            conn_status = ConnectionStatus.STALE
        else:
            conn_status = ConnectionStatus.REPLAY if self.replay_mode else ConnectionStatus.CONNECTED

        # Packet loss calculation
        total_expected = self._packets_received + self._packets_dropped
        loss_rate = (
            round(self._packets_dropped / total_expected, 4)
            if total_expected > 0
            else 0.0
        )

        # Freshness map for all channels ever seen
        channel_freshness: Dict[int, ChannelQuality] = {}
        for ch_id in self._raw_channels.keys():
            channel_freshness[ch_id] = self._determine_channel_quality(ch_id, now)

        status = SimulatorStatus(
            connection=conn_status,
            packet_rate_hz=packet_rate,
            packets_received=self._packets_received,
            packets_dropped=self._packets_dropped,
            packets_corrupted=self._packets_corrupted,
            packet_loss_rate=loss_rate,
            last_packet_time=self._last_packet_wallclock,
            time_since_last_packet_sec=time_since_last_packet,
            channel_freshness=channel_freshness,
            replay_mode=self.replay_mode,
            replay_progress_pct=self.replay_progress_pct,
            errors=errors_copy,
        )

        # ----------------- Channel 3: Speeds -----------------
        ch3_quality = self._determine_channel_quality(3, now)
        ch3 = self._raw_channels.get(3, [None] * 8)
        ias_kt = ch3[0] if len(ch3) > 0 else None
        if ias_kt is not None and ias_kt < 0.0:
            ias_kt = 0.0
        eas_kt = ch3[1] if len(ch3) > 1 else None
        if eas_kt is not None and eas_kt < 0.0:
            eas_kt = 0.0
        tas_kt = ch3[2] if len(ch3) > 2 else None
        if tas_kt is not None and tas_kt < 0.0:
            tas_kt = 0.0
        gs_kt = ch3[3] if len(ch3) > 3 else None
        if gs_kt is not None and gs_kt < 0.0:
            gs_kt = 0.0
        # X-Plane 11 row 3: kias, keas, ktas, ktgs, (blank), mph, mphas, mphgs
        ias_mph = ch3[5] if len(ch3) > 5 else None
        if ias_mph is not None and ias_mph < 0.0:
            ias_mph = 0.0
        tas_mph = ch3[6] if len(ch3) > 6 else None
        if tas_mph is not None and tas_mph < 0.0:
            tas_mph = 0.0
        gs_mph = ch3[7] if len(ch3) > 7 else None
        if gs_mph is not None and gs_mph < 0.0:
            gs_mph = 0.0

        speeds = Speeds(
            indicated_airspeed_kt=ias_kt,
            equivalent_airspeed_kt=eas_kt,
            true_airspeed_kt=tas_kt,
            groundspeed_kt=gs_kt,
            indicated_airspeed_mph=ias_mph,
            true_airspeed_mph=tas_mph,
            groundspeed_mph=gs_mph,
            quality=ch3_quality,
            last_update=now_dt if ch3_quality == ChannelQuality.GOOD else None,
        )

        # ----------------- Channel 17: Attitude -----------------
        ch17_quality = self._determine_channel_quality(17, now)
        ch17 = self._raw_channels.get(17, [None] * 8)
        attitude = Attitude(
            pitch_deg=ch17[0] if len(ch17) > 0 else None,
            roll_deg=ch17[1] if len(ch17) > 1 else None,
            heading_true_deg=ch17[2] if len(ch17) > 2 else None,
            heading_mag_deg=ch17[3] if len(ch17) > 3 else None,
            quality=ch17_quality,
            last_update=now_dt if ch17_quality == ChannelQuality.GOOD else None,
        )

        # ----------------- Channel 20 & 7: Position & Barometer -----------------
        ch20_quality = self._determine_channel_quality(20, now)
        ch20 = self._raw_channels.get(20, [None] * 8)
        on_runway_val: Optional[bool] = None
        if len(ch20) > 4 and ch20[4] is not None:
            on_runway_val = bool(round(ch20[4]))

        # Altimeter Barometric Pressure Setting (X-Plane Channel 7 index 0: baro-pilot inHg)
        ch7 = self._raw_channels.get(7, [None] * 8)
        ch6 = self._raw_channels.get(6, [None] * 8)
        ch5 = self._raw_channels.get(5, [None] * 8)
        baro_inhg_val: Optional[float] = None
        if len(ch7) > 0 and ch7[0] is not None and 20.0 <= ch7[0] <= 35.0:
            baro_inhg_val = round(float(ch7[0]), 2)
        elif len(ch6) > 0 and ch6[0] is not None and 20.0 <= ch6[0] <= 35.0:
            baro_inhg_val = round(float(ch6[0]), 2)
        elif len(ch5) > 0 and ch5[0] is not None and 20.0 <= ch5[0] <= 35.0:
            baro_inhg_val = round(float(ch5[0]), 2)

        baro_hpa_val: Optional[float] = None
        if baro_inhg_val is not None:
            baro_hpa_val = round(baro_inhg_val * 33.86389, 1)

        position = Position(
            latitude=ch20[0] if len(ch20) > 0 else None,
            longitude=ch20[1] if len(ch20) > 1 else None,
            altitude_msl_ft=ch20[2] if len(ch20) > 2 else None,
            altitude_agl_ft=ch20[3] if len(ch20) > 3 else None,
            on_runway=on_runway_val,
            altitude_ind_ft=ch20[5] if len(ch20) > 5 else None,
            barometer_setting_inhg=baro_inhg_val,
            barometer_setting_hpa=baro_hpa_val,
            quality=ch20_quality,
            last_update=now_dt if ch20_quality == ChannelQuality.GOOD else None,
        )

        # ----------------- Channels 4 & 18: Dynamics -----------------
        ch4_quality = self._determine_channel_quality(4, now)
        ch18_quality = self._determine_channel_quality(18, now)
        ch4 = self._raw_channels.get(4, [None] * 8)
        ch18 = self._raw_channels.get(18, [None] * 8)

        # Subsystem quality: GOOD if either channel 4 or 18 is GOOD
        if ch4_quality == ChannelQuality.GOOD or ch18_quality == ChannelQuality.GOOD:
            dyn_quality = ChannelQuality.GOOD
        elif ch4_quality == ChannelQuality.STALE or ch18_quality == ChannelQuality.STALE:
            dyn_quality = ChannelQuality.STALE
        elif ch4_quality == ChannelQuality.NO_DATA and ch18_quality == ChannelQuality.NO_DATA:
            dyn_quality = ChannelQuality.NO_DATA
        else:
            dyn_quality = ChannelQuality.NO_SIGNAL

        # X-Plane 11 row 4: mach, (blank), vvi fpm, (blank), g normal, g axial, g side, (blank)
        vsi_val = ch4[2] if len(ch4) > 2 else None
        g_nrml_val = ch4[4] if len(ch4) > 4 else None
        g_axil_val = ch4[5] if len(ch4) > 5 else None
        g_side_val = ch4[6] if len(ch4) > 6 else None

        dynamics = Dynamics(
            mach_number=ch4[0] if len(ch4) > 0 else None,
            vertical_speed_fpm=vsi_val,
            g_load_normal=g_nrml_val,
            g_load_axial=g_axil_val,
            g_load_side=g_side_val,
            aoa_alpha_deg=ch18[0] if len(ch18) > 0 else None,
            sideslip_beta_deg=ch18[1] if len(ch18) > 1 else None,
            hpath_deg=ch18[2] if len(ch18) > 2 else None,
            vpath_deg=ch18[3] if len(ch18) > 3 else None,
            quality=dyn_quality,
            last_update=now_dt if dyn_quality == ChannelQuality.GOOD else None,
        )

        # ----------------- Channels 8, 13 & 14: Controls -----------------
        ch8_quality = self._determine_channel_quality(8, now)
        ch13_quality = self._determine_channel_quality(13, now)
        ch14_quality = self._determine_channel_quality(14, now)
        ch8 = self._raw_channels.get(8, [None] * 8)
        ch13 = self._raw_channels.get(13, [None] * 8)
        ch14 = self._raw_channels.get(14, [None] * 8)

        if any(q == ChannelQuality.GOOD for q in (ch8_quality, ch13_quality, ch14_quality)):
            ctrl_quality = ChannelQuality.GOOD
        elif any(q == ChannelQuality.STALE for q in (ch8_quality, ch13_quality, ch14_quality)):
            ctrl_quality = ChannelQuality.STALE
        else:
            ctrl_quality = ChannelQuality.NO_SIGNAL

        controls = Controls(
            elevator=ch8[0] if len(ch8) > 0 else None,
            aileron=ch8[1] if len(ch8) > 1 else None,
            rudder=ch8[2] if len(ch8) > 2 else None,
            elevator_trim=ch13[0] if len(ch13) > 0 else None,
            aileron_trim=ch13[1] if len(ch13) > 1 else None,
            rudder_trim=ch13[2] if len(ch13) > 2 else None,
            flap_ratio=(ch13[4] if len(ch13) > 4 and ch13[4] is not None else (ch13[3] if len(ch13) > 3 else None)),
            slat_ratio=ch13[5] if len(ch13) > 5 else None,
            speedbrake_ratio=ch13[6] if len(ch13) > 6 else None,
            gear_ratio=ch14[0] if len(ch14) > 0 else None,
            quality=ctrl_quality,
            last_update=now_dt if ctrl_quality == ChannelQuality.GOOD else None,
        )

        # ----------------- Engine (X-Plane 11 rows 25, 26, 37, 45, 47, 49, 50, 62) -----------------
        # Units as X-Plane 11 transmits them (verified against a recorded Data.txt):
        # 45 FF gal/h, 47 EGT deg F, 49 oil pressure psi, 50 oil temperature deg F, 62 fuel per tank gal.
        engine_channels = (25, 26, 37, 45, 47, 49, 50, 62)
        eng_qualities = [self._determine_channel_quality(ch, now) for ch in engine_channels]
        if any(q == ChannelQuality.GOOD for q in eng_qualities):
            eng_quality = ChannelQuality.GOOD
        elif any(q == ChannelQuality.STALE for q in eng_qualities):
            eng_quality = ChannelQuality.STALE
        else:
            eng_quality = ChannelQuality.NO_SIGNAL

        def first(channel: int, index: int = 0) -> Optional[float]:
            values = self._raw_channels.get(channel, [])
            return values[index] if len(values) > index else None

        def f_to_c(value: Optional[float]) -> Optional[float]:
            return None if value is None else round((value - 32.0) * 5.0 / 9.0, 1)

        ch25 = self._raw_channels.get(25, [None] * 8)
        ch26 = self._raw_channels.get(26, [None] * 8)
        ch37 = self._raw_channels.get(37, [None] * 8)

        oil_press_val = first(49)
        oil_temp_val = f_to_c(first(50))
        egt_val = f_to_c(first(47))
        fuel_flow_val = first(45)

        tank1, tank2 = first(62, 0), first(62, 1)
        if tank1 is None and tank2 is None:
            fuel_qty_val: Optional[float] = None
        else:
            fuel_qty_val = round((tank1 or 0.0) + (tank2 or 0.0), 2)

        engine = Engine(
            throttle_ratio=ch25[0] if len(ch25) > 0 else None,
            engine_power_ratio=ch26[0] if len(ch26) > 0 else None,
            rpm=ch37[0] if len(ch37) > 0 else None,
            oil_temp_degc=oil_temp_val,
            oil_pressure_psi=oil_press_val,
            egt_degc=egt_val,
            fuel_flow_gph=fuel_flow_val,
            fuel_quantity_gal=fuel_qty_val,
            quality=eng_quality,
            last_update=now_dt if eng_quality == ChannelQuality.GOOD else None,
        )

        # ----------------- Channel 0 & Clock: FlightTimes -----------------
        # X-Plane 11 row 0: f-act, f-sim, ...; row 1: real, totl, missn, timer, ...
        ch0 = self._raw_channels.get(0, [None] * 8)
        ch1 = self._raw_channels.get(1, [None] * 8)
        ch0_quality = self._determine_channel_quality(0, now)
        ch1_quality = self._determine_channel_quality(1, now)
        ft_quality = ChannelQuality.GOOD if ChannelQuality.GOOD in (ch0_quality, ch1_quality) else (
            ChannelQuality.STALE if ChannelQuality.STALE in (ch0_quality, ch1_quality) else ChannelQuality.NO_SIGNAL
        )
        flight_times = FlightTimes(
            frame_rate_fps=ch0[0] if len(ch0) > 0 else None,
            total_time_sec=ch1[1] if len(ch1) > 1 else None,
            quality=ft_quality,
            last_update=now_dt if ft_quality == ChannelQuality.GOOD else None,
        )

        # ----------------- Autopilot / Flight Director / GPS (rows 97, 102, 103, 108, 117, 118) -----------------
        # Only rows whose meaning is known are read. Row 21 (local X/Y/Z position in metres) and
        # row 119 were previously used as fallbacks and produced plausible-looking but wrong values.
        ap_channels = (108, 117, 118)
        ap_qualities = [self._determine_channel_quality(ch, now) for ch in ap_channels]
        if any(q == ChannelQuality.GOOD for q in ap_qualities):
            ap_quality = ChannelQuality.GOOD
        elif any(q == ChannelQuality.STALE for q in ap_qualities):
            ap_quality = ChannelQuality.STALE
        else:
            ap_quality = ChannelQuality.NO_SIGNAL

        ch97 = self._raw_channels.get(97, [None] * 8)
        ch102 = self._raw_channels.get(102, [None] * 8)
        ch103 = self._raw_channels.get(103, [None] * 8)
        ch108 = self._raw_channels.get(108, [None] * 8)
        ch117 = self._raw_channels.get(117, [None] * 8)
        ch118 = self._raw_channels.get(118, [None] * 8)

        def at(values: List[Optional[float]], index: int) -> Optional[float]:
            return values[index] if len(values) > index else None

        # Row 108: (?), _fdir,_mode (0 off, 1 FD, 2 FD+AP), _fdir,_ptch, _fdir,_roll
        fd_mode_raw = at(ch108, 1)
        fd_p = at(ch108, 2)
        if fd_p is not None and abs(fd_p) > 90.0:
            fd_p = None
        fd_r = at(ch108, 3)
        if fd_r is not None and abs(fd_r) > 180.0:
            fd_r = None

        ap_engaged_val: Optional[bool] = None if fd_mode_raw is None else fd_mode_raw >= 1.5
        fd_active_val: Optional[bool] = None if fd_mode_raw is None else fd_mode_raw >= 0.5

        # Row 117: (?), _mode,hding (1 HDG, 2 NAV), _mode,__alt (0 off, >0 vertical mode active)
        hdg_val = at(ch117, 1)
        hdg_mode_val: Optional[bool] = None if hdg_val is None else abs(hdg_val - 1.0) < 0.1
        nav_mode_val: Optional[bool] = None if hdg_val is None else abs(hdg_val - 2.0) < 0.1
        alt_val = at(ch117, 2)
        alt_mode_val: Optional[bool] = None if alt_val is None else alt_val > 0.0
        app_mode_val: Optional[bool] = None  # no verified X-Plane 11 row for approach mode

        # Row 118: __set,hding, (?), __set,__vvi, _dial,__alt, ..., __use,__alt
        tgt_hdg = at(ch118, 0)
        tgt_vvi = at(ch118, 2)
        tgt_alt = at(ch118, 3)
        if tgt_alt is None or tgt_alt <= 0:
            used_alt = at(ch118, 5)
            tgt_alt = used_alt if used_alt is not None and used_alt > 0 else None
        tgt_spd = None  # no verified X-Plane 11 row for the selected airspeed

        tgt_crs = at(ch102, 2)
        if tgt_crs is None:
            tgt_crs = at(ch97, 2)

        # Row 103 (GPS): index 2 distance NM, index 3 magnetic bearing
        nav_dist_raw = at(ch103, 2)
        nav_dist = round(nav_dist_raw, 1) if nav_dist_raw is not None and nav_dist_raw > 0 else None
        nav_brg_raw = at(ch103, 3)
        nav_brg = round(nav_brg_raw, 0) if nav_brg_raw is not None else None
        nav_ident = (getattr(self, "airport_icao", None) or None) if nav_dist is not None else None

        autopilot = Autopilot(
            ap_engaged=ap_engaged_val,
            fd_active=fd_active_val,
            heading_mode=hdg_mode_val,
            altitude_mode=alt_mode_val,
            nav_mode=nav_mode_val,
            approach_mode=app_mode_val,
            target_altitude_ft=tgt_alt,
            target_heading_deg=tgt_hdg,
            target_course_deg=tgt_crs,
            target_speed_kt=tgt_spd,
            target_vvi_fpm=tgt_vvi,
            fd_pitch_deg=fd_p,
            fd_roll_deg=fd_r,
            nav_id=nav_ident,
            nav_distance_nm=nav_dist,
            nav_bearing_deg=nav_brg,
            quality=ap_quality,
            last_update=now_dt if ap_quality == ChannelQuality.GOOD else None,
        )

        nav = self._build_nav(now, now_dt)

        # Return snapshot
        return TelemetrySnapshot(
            timestamp=now_dt,
            status=status,
            speeds=speeds,
            attitude=attitude,
            position=position,
            dynamics=dynamics,
            controls=controls,
            engine=engine,
            flight_times=flight_times,
            autopilot=autopilot,
            nav=nav,
            raw_channels=dict(self._raw_channels),
        )

    def _build_nav(self, now: float, now_dt: datetime) -> NavRadio:
        fields = {"nav1_loc_dots": self.nav1_loc_field, "nav1_gs_dots": self.nav1_gs_field}
        values: Dict[str, Optional[float]] = {}
        qualities = []
        for name, spec in fields.items():
            values[name] = None
            if spec is None:
                continue
            row, index = spec
            qualities.append(self._determine_channel_quality(row, now))
            raw = self._raw_channels.get(row, [])
            value = raw[index] if len(raw) > index else None
            if value is not None and abs(value) <= MAX_NAV_DEFLECTION_DOTS:
                values[name] = round(value, 3)
        if any(q == ChannelQuality.GOOD for q in qualities):
            quality = ChannelQuality.GOOD
        elif any(q == ChannelQuality.STALE for q in qualities):
            quality = ChannelQuality.STALE
        else:
            quality = ChannelQuality.NO_SIGNAL
        if quality != ChannelQuality.GOOD:
            values = {k: None for k in values}
        return NavRadio(**values, quality=quality, last_update=now_dt if quality == ChannelQuality.GOOD else None)
