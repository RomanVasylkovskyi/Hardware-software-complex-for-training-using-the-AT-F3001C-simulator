"""
AI Flight Warning and GPWS/Envelope Alert Generator.
Monitors:
- SINK RATE: Excessive vertical descent rate near terrain
- PULL UP: Critical terrain closure or excessive sink rate at low altitude
- GLIDESLOPE UNSTABLE: Deviation from nominal 3-degree descent profile
- TOO HIGH SPEED: Airspeed exceeding flap limits or approach targets
- BANK ANGLE: Excessive roll angle below gate or envelope boundary
- UNSTABILIZED - GO AROUND: approach not stabilized below the stabilization gate

STRICT ZERO-MOCK:
If any telemetry field is None or missing, marks evaluation as:
{"evaluated": false, "error": "MISSING_TELEMETRY: <field>"}.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, List, Optional

logger = logging.getLogger("flight_warnings")

# Vertical speed (ft/min) per knot of groundspeed on a 3 degree glide path:
# 1 kt = 6076.12 ft/h = 101.27 ft/min horizontally, times tan(3 deg) = 0.05241 -> 5.307.
GLIDE_PATH_FPM_PER_KT = math.tan(math.radians(3.0)) * 6076.12 / 60.0

# Cessna 172S flap limits (POH Section 2, airspeed limitations): VFE 110 KIAS with flaps 10 deg,
# 85 KIAS with flaps 10-30 deg. Wing flaps travel 0-30 deg (EASA TCDS IM.A.051, model 172S).
C172S_FLAP_MAX_DEG = 30.0
C172S_VFE_FLAPS_10_KT = 110.0
C172S_VFE_FLAPS_FULL_KT = 85.0
# X-Plane reports flap deployment as a 0..1 ratio of full travel; small tolerance for the 10 deg detent.
FLAP_DETENT_TOLERANCE_DEG = 0.5

GO_AROUND_WARNING = "UNSTABILIZED - GO AROUND"


class FlightWarningsGenerator:
    """
    Evaluates real telemetry against aviation flight safety envelope criteria.
    """

    def __init__(
        self,
        default_target_ias_kt: float = 65.0,
        vfe_first_stage_kt: float = C172S_VFE_FLAPS_10_KT,
        vfe_full_kt: float = C172S_VFE_FLAPS_FULL_KT,
        first_stage_flap_deg: float = 10.0,
        flap_max_deg: float = C172S_FLAP_MAX_DEG,
        go_around_min_agl_ft: float = 0.0,
    ) -> None:
        self.default_target_ias_kt = default_target_ias_kt
        self.vfe_first_stage_kt = vfe_first_stage_kt
        self.vfe_full_kt = vfe_full_kt
        self.first_stage_flap_deg = first_stage_flap_deg
        self.flap_max_deg = flap_max_deg
        # Below this height no go-around call is made (0 = down to touchdown). Configurable because
        # the flare (speed decaying below target - 5 kt) is evaluated as unstabilized by the monitor.
        self.go_around_min_agl_ft = go_around_min_agl_ft

    def flap_limit_kt(self, flap_ratio: float) -> Optional[float]:
        """VFE for the current flap deflection (None with flaps up). Deflection = ratio x full travel."""
        if flap_ratio <= 0.0:
            return None
        flap_deg = flap_ratio * self.flap_max_deg
        if flap_deg <= self.first_stage_flap_deg + FLAP_DETENT_TOLERANCE_DEG:
            return self.vfe_first_stage_kt
        return self.vfe_full_kt

    def evaluate_warnings(
        self,
        telemetry: Dict[str, Any],
        target_ias_kt: Optional[float] = None,
        is_airborne: Optional[bool] = None,
        on_approach: Optional[bool] = None,
        stability: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Evaluate active warnings for a single telemetry sample.

        :param stability: result of StabilizedApproachMonitor.evaluate_frame for this frame.
            When it reports an unstabilized approach below the stabilization gate, the
            UNSTABILIZED - GO AROUND warning is raised (FSF ALAR: go around if not stabilized
            at the gate).

        :param is_airborne: airborne state from FlightPhaseTracker. When omitted it is derived
            from height above ground (X-Plane's on_runway flag is "over the runway surface",
            not weight-on-wheels, so it is only a last resort).
        :param on_approach: approach phase from FlightPhaseTracker. Glideslope and approach-speed
            checks only apply on approach; when omitted, a descending aircraft below 1500 ft counts.
        """
        target_speed = target_ias_kt or telemetry.get("target_ias_kt") or self.default_target_ias_kt

        warnings_detail: Dict[str, Dict[str, Any]] = {}
        active_warnings: List[str] = []
        missing_fields: List[str] = []

        # Extract telemetry fields safely
        alt_agl = self._get_float(telemetry, "altitude_agl_ft", missing_fields)
        vsi = self._get_float(telemetry, "vertical_speed_fpm", missing_fields)
        ias = self._get_float(telemetry, "indicated_airspeed_kt", missing_fields)
        gs = self._get_float(telemetry, "groundspeed_kt", missing_fields)
        roll = self._get_float(telemetry, "roll_deg", missing_fields)
        flaps = self._get_float(telemetry, "flap_ratio", missing_fields)
        if is_airborne is None:
            if alt_agl is not None:
                is_airborne = alt_agl > 10.0
            else:
                on_runway = telemetry.get("on_runway")
                try:
                    is_airborne = on_runway is None or int(on_runway) == 0
                except (ValueError, TypeError):
                    is_airborne = True
        if on_approach is None:
            on_approach = bool(
                is_airborne and alt_agl is not None and alt_agl <= 1500.0 and vsi is not None and vsi < 0.0
            )

        # -------------------------------------------------------------
        # 1. SINK RATE Warning
        # -------------------------------------------------------------
        if alt_agl is None or vsi is None:
            missing_for_sink = []
            if alt_agl is None:
                missing_for_sink.append("altitude_agl_ft")
            if vsi is None:
                missing_for_sink.append("vertical_speed_fpm")
            warnings_detail["SINK RATE"] = {
                "active": False,
                "evaluated": False,
                "error": f"MISSING_TELEMETRY: {', '.join(missing_for_sink)}",
            }
        else:
            is_excessive = (
                (alt_agl <= 1000.0 and vsi < -1000.0 and is_airborne)
                or (alt_agl <= 2500.0 and vsi < -1500.0 and is_airborne)
            )
            warnings_detail["SINK RATE"] = {
                "active": is_excessive,
                "evaluated": True,
                "severity": "WARNING" if is_excessive else "NORMAL",
                "vertical_speed_fpm": vsi,
                "altitude_agl_ft": alt_agl,
            }
            if is_excessive:
                active_warnings.append("SINK RATE")

        # -------------------------------------------------------------
        # 2. PULL UP Warning
        # -------------------------------------------------------------
        if alt_agl is None or vsi is None:
            missing_for_pull = []
            if alt_agl is None:
                missing_for_pull.append("altitude_agl_ft")
            if vsi is None:
                missing_for_pull.append("vertical_speed_fpm")
            warnings_detail["PULL UP"] = {
                "active": False,
                "evaluated": False,
                "error": f"MISSING_TELEMETRY: {', '.join(missing_for_pull)}",
            }
        else:
            is_critical = (
                (alt_agl <= 1000.0 and vsi < -1800.0 and is_airborne)
                or (alt_agl <= 400.0 and vsi < -1200.0 and is_airborne)
            )
            warnings_detail["PULL UP"] = {
                "active": is_critical,
                "evaluated": True,
                "severity": "CRITICAL" if is_critical else "NORMAL",
                "vertical_speed_fpm": vsi,
                "altitude_agl_ft": alt_agl,
            }
            if is_critical:
                active_warnings.append("PULL UP")

        # -------------------------------------------------------------
        # 3. GLIDESLOPE UNSTABLE Warning
        # -------------------------------------------------------------
        if alt_agl is None or vsi is None or gs is None:
            missing_for_gs = []
            if alt_agl is None:
                missing_for_gs.append("altitude_agl_ft")
            if vsi is None:
                missing_for_gs.append("vertical_speed_fpm")
            if gs is None:
                missing_for_gs.append("groundspeed_kt")
            warnings_detail["GLIDESLOPE UNSTABLE"] = {
                "active": False,
                "evaluated": False,
                "error": f"MISSING_TELEMETRY: {', '.join(missing_for_gs)}",
            }
        else:
            if on_approach and alt_agl <= 1500.0 and is_airborne and gs >= 45.0:
                nominal_vsi = -GLIDE_PATH_FPM_PER_KT * gs
                deviation = abs(vsi - nominal_vsi)
                is_unstable = deviation > 350.0
                warnings_detail["GLIDESLOPE UNSTABLE"] = {
                    "active": is_unstable,
                    "evaluated": True,
                    "severity": "WARNING" if is_unstable else "NORMAL",
                    "actual_vsi_fpm": vsi,
                    "nominal_3deg_vsi_fpm": round(nominal_vsi, 1),
                    "deviation_fpm": round(deviation, 1),
                }
                if is_unstable:
                    active_warnings.append("GLIDESLOPE UNSTABLE")
            else:
                warnings_detail["GLIDESLOPE UNSTABLE"] = {
                    "active": False,
                    "evaluated": True,
                    "status": "NOT_ON_FINAL_APPROACH",
                }

        # -------------------------------------------------------------
        # 4. TOO HIGH SPEED Warning
        # -------------------------------------------------------------
        if ias is None:
            warnings_detail["TOO HIGH SPEED"] = {
                "active": False,
                "evaluated": False,
                "error": "MISSING_TELEMETRY: indicated_airspeed_kt",
            }
        else:
            flaps_val = flaps if flaps is not None else 0.0
            vfe_kt = self.flap_limit_kt(flaps_val)
            over_vfe = vfe_kt is not None and ias > vfe_kt

            over_approach = (
                on_approach
                and alt_agl is not None
                and alt_agl <= 1000.0
                and is_airborne
                and ias > (target_speed + 15.0)
            )

            is_too_fast = over_vfe or over_approach
            reason = "EXCEEDED_VFE_WITH_FLAPS" if over_vfe else (
                "EXCEEDED_APPROACH_SPEED_TARGET" if over_approach else "NORMAL"
            )

            warnings_detail["TOO HIGH SPEED"] = {
                "active": is_too_fast,
                "evaluated": True,
                "severity": "CAUTION" if is_too_fast else "NORMAL",
                "actual_ias_kt": ias,
                "target_ias_kt": target_speed,
                "vfe_kt": vfe_kt,
                "flap_deg": round(flaps_val * self.flap_max_deg, 1),
                "reason": reason,
            }
            if is_too_fast:
                active_warnings.append("TOO HIGH SPEED")

        # -------------------------------------------------------------
        # 5. BANK ANGLE Warning
        # -------------------------------------------------------------
        if roll is None:
            warnings_detail["BANK ANGLE"] = {
                "active": False,
                "evaluated": False,
                "error": "MISSING_TELEMETRY: roll_deg",
            }
        else:
            excessive_bank = is_airborne and (
                (alt_agl is not None and alt_agl <= 500.0 and abs(roll) > 7.0)
                or abs(roll) > 30.0
            )
            warnings_detail["BANK ANGLE"] = {
                "active": excessive_bank,
                "evaluated": True,
                "severity": "CAUTION" if excessive_bank else "NORMAL",
                "actual_roll_deg": roll,
                "max_allowed_deg": 7.0 if (alt_agl is not None and alt_agl <= 500.0) else 30.0,
            }
            if excessive_bank:
                active_warnings.append("BANK ANGLE")

        # -------------------------------------------------------------
        # 6. UNSTABILIZED - GO AROUND
        # -------------------------------------------------------------
        if stability is None:
            warnings_detail[GO_AROUND_WARNING] = {
                "active": False,
                "evaluated": False,
                "error": "STABILITY_NOT_PROVIDED",
            }
        elif stability.get("is_below_gate") is True and stability.get("is_stabilized") is None:
            # Below the gate but a criterion could not be checked: never guess a go-around.
            warnings_detail[GO_AROUND_WARNING] = {
                "active": False,
                "evaluated": False,
                "error": "STABILITY_UNKNOWN: " + ", ".join(stability.get("missing_telemetry") or []),
            }
        else:
            below_floor = alt_agl is not None and alt_agl < self.go_around_min_agl_ft
            go_around = bool(
                is_airborne
                and on_approach
                and not below_floor
                and stability.get("is_below_gate") is True
                and stability.get("is_stabilized") is False
            )
            warnings_detail[GO_AROUND_WARNING] = {
                "active": go_around,
                "evaluated": True,
                "severity": "WARNING" if go_around else "NORMAL",
                "gate_applied": stability.get("gate_applied"),
                "failed_rules": list(stability.get("failed_rules") or []),
                "min_agl_ft": self.go_around_min_agl_ft,
                "status": "BELOW_DECISION_FLOOR" if below_floor else None,
            }
            if go_around:
                active_warnings.append(GO_AROUND_WARNING)

        unique_missing = list(dict.fromkeys(missing_fields))

        return {
            "active_warnings": active_warnings,
            "has_warnings": len(active_warnings) > 0,
            "warning_count": len(active_warnings),
            "missing_telemetry": [f"MISSING_TELEMETRY: {m}" for m in unique_missing],
            "details": warnings_detail,
        }

    @staticmethod
    def _get_float(telemetry: Dict[str, Any], key: str, missing_list: List[str]) -> Optional[float]:
        val = telemetry.get(key)
        if val is None:
            missing_list.append(key)
            return None
        try:
            return float(val)
        except (ValueError, TypeError):
            missing_list.append(key)
            return None
