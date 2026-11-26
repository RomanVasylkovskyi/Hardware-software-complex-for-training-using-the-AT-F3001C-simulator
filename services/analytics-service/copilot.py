"""
AI Copilot: rule-based training hints for the student.

The copilot does not add new flight criteria. It turns what the other modules already decided for
the current frame (flight phase, stabilized-approach rules, warnings, landing score) into short
corrective instructions in Ukrainian, ranked by priority:

    1 CRITICAL  immediate action (PULL UP, go-around, excessive sink rate)
    2 CORRECT   a stabilization criterion or an envelope limit is violated now
    3 ADVISE    preparation before the stabilization gate, landing debrief

Every hint quotes the measured value and the limit it is compared with, so the instructor can
check it against the instruments. A hint is produced only from evaluated data: a rule that could
not be evaluated (missing telemetry) never produces advice.

The copilot is stateful per stream (like FlightPhaseTracker): it remembers since when each hint
has been active, so screens can show its age and the journal can record its onset.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

PRIORITY_CRITICAL = 1
PRIORITY_CORRECT = 2
PRIORITY_ADVISE = 3

PRIORITY_NAMES = {PRIORITY_CRITICAL: "CRITICAL", PRIORITY_CORRECT: "CORRECT", PRIORITY_ADVISE: "ADVISE"}

# The touchdown window looks back this far before the landing roll is declared.
TOUCHDOWN_LOOKBACK_SEC = 2.0

# Advise about the coming gate this many feet before reaching it.
GATE_LOOKAHEAD_FT = 300.0

LANDING_COMPONENT_TEXT = {
    "vertical_speed": ("вертикальна швидкість у момент торкання", "touchdown_vsi_fpm", "фт/хв", 0),
    "vertical_g_force": ("перевантаження в момент торкання", "touchdown_g_load", "g", 2),
    "centerline_offset": ("відхилення від осі ЗПС", "centerline_offset_m", "м", 1),
    "roll_angle": ("крен у момент торкання", "roll_at_touchdown_deg", "°", 1),
}


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fmt(value: Optional[float], digits: int = 0) -> str:
    if value is None:
        return "—"
    # Ukrainian typography: decimal comma, true minus sign.
    text = f"{value:.{digits}f}"
    return text.replace("-", "−").replace(".", ",")


@dataclass
class Hint:
    id: str
    priority: int
    category: str
    text: str
    source: str
    detail: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self, since_sec: Optional[float], now_sec: Optional[float]) -> Dict[str, Any]:
        age = None if since_sec is None or now_sec is None else round(max(0.0, now_sec - since_sec), 1)
        return {
            "id": self.id,
            "priority": self.priority,
            "level": PRIORITY_NAMES[self.priority],
            "category": self.category,
            "text": self.text,
            "source": self.source,
            "since_sec": since_sec,
            "active_for_sec": age,
            "detail": self.detail,
        }


class TrainingCopilot:
    """Stateful per stream: create one instance per analytics WebSocket connection."""

    def __init__(self, flap_max_deg: float = 30.0, gate_lookahead_ft: float = GATE_LOOKAHEAD_FT) -> None:
        self.flap_max_deg = flap_max_deg
        self.gate_lookahead_ft = gate_lookahead_ft
        self._since: Dict[str, Optional[float]] = {}
        self._phase: Optional[str] = None
        self._phase_since: Optional[float] = None

    # ------------------------------------------------------------------ API

    def evaluate(
        self,
        frame: Dict[str, Any],
        phase_info: Dict[str, Any],
        stability: Dict[str, Any],
        warnings: Dict[str, Any],
        landing: Dict[str, Any],
        gate_preview: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        :param gate_preview: stabilized-approach result for this frame evaluated as if the aircraft
            were already at the gate height (used only for the "before the gate" advice).
        """
        now = _num(frame.get("time_sec"))
        phase = phase_info.get("phase")
        if phase != self._phase:
            self._phase, self._phase_since = phase, now
        hints: List[Hint] = []
        hints += self._warning_hints(warnings)
        hints += self._stability_hints(stability)
        hints += self._gate_preview_hints(frame, phase_info, stability, gate_preview)
        hints += self._landing_hints(phase_info, landing)

        # One hint per id; the most urgent wins when two sources describe the same problem
        # (e.g. the SINK RATE warning and the failed sink-rate criterion share the id "sink_rate").
        unique: Dict[str, Hint] = {}
        for h in hints:
            if h.id not in unique or h.priority < unique[h.id].priority:
                unique[h.id] = h
        ranked = sorted(unique.values(), key=lambda h: (h.priority, h.id))

        active_ids = {h.id for h in ranked}
        for hid in list(self._since):
            if hid not in active_ids:
                del self._since[hid]
        new_ids = []
        for h in ranked:
            if h.id not in self._since:
                self._since[h.id] = now
                new_ids.append(h.id)

        items = [h.as_dict(self._since.get(h.id), now) for h in ranked]
        return {
            "evaluated": True,
            "phase": phase_info.get("phase"),
            "primary": items[0] if items else None,
            "hints": items,
            "new_hint_ids": new_ids,
            "hint_count": len(items),
        }

    # ---------------------------------------------------------------- rules

    def _warning_hints(self, warnings: Dict[str, Any]) -> List[Hint]:
        active = set(warnings.get("active_warnings") or [])
        details = warnings.get("details") or {}
        out: List[Hint] = []

        def d(name: str) -> Dict[str, Any]:
            v = details.get(name)
            return v if isinstance(v, dict) else {}

        if "PULL UP" in active:
            info = d("PULL UP")
            out.append(Hint(
                "pull_up", PRIORITY_CRITICAL, "terrain",
                f"PULL UP: небезпечне зниження біля землі — негайно припиніть зниження. "
                f"Vy {_fmt(_num(info.get('vertical_speed_fpm')))} фт/хв на висоті {_fmt(_num(info.get('altitude_agl_ft')))} фт.",
                "warnings", info,
            ))
        if "UNSTABILIZED - GO AROUND" in active:
            info = d("UNSTABILIZED - GO AROUND")
            failed = ", ".join(self._rule_name(r) for r in info.get("failed_rules") or []) or "—"
            out.append(Hint(
                "go_around", PRIORITY_CRITICAL, "approach",
                f"Захід нестабілізований нижче воріт стабілізації: виконайте відхід на друге коло. "
                f"Порушено: {failed}.",
                "warnings", info,
            ))
        if "SINK RATE" in active:
            info = d("SINK RATE")
            out.append(Hint(
                "sink_rate", PRIORITY_CRITICAL, "vertical",
                f"Завелика вертикальна швидкість зниження: {_fmt(_num(info.get('vertical_speed_fpm')))} фт/хв "
                f"на висоті {_fmt(_num(info.get('altitude_agl_ft')))} фт — зменшіть зниження.",
                "warnings", info,
            ))
        if "TOO HIGH SPEED" in active:
            info = d("TOO HIGH SPEED")
            ias = _num(info.get("actual_ias_kt"))
            if info.get("reason") == "EXCEEDED_VFE_WITH_FLAPS":
                out.append(Hint(
                    "vfe", PRIORITY_CORRECT, "speed",
                    f"Перевищено VFE: IAS {_fmt(ias)} kt при закрилках {_fmt(_num(info.get('flap_deg')))}°, "
                    f"межа {_fmt(_num(info.get('vfe_kt')))} kt — зменшіть швидкість.",
                    "warnings", info,
                ))
            else:
                out.append(Hint(
                    "speed_high", PRIORITY_CORRECT, "speed",
                    f"Швидкість на заході завелика: IAS {_fmt(ias)} kt, цільова {_fmt(_num(info.get('target_ias_kt')))} kt — "
                    f"зменшіть швидкість.",
                    "warnings", info,
                ))
        if "GLIDESLOPE UNSTABLE" in active:
            info = d("GLIDESLOPE UNSTABLE")
            actual = _num(info.get("actual_vsi_fpm"))
            nominal = _num(info.get("nominal_3deg_vsi_fpm"))
            if actual is not None and nominal is not None:
                action = "зменшіть зниження" if actual < nominal else "збільшіть зниження"
                out.append(Hint(
                    "glide_path", PRIORITY_CORRECT, "vertical",
                    f"Відхилення від траєкторії 3°: Vy {_fmt(actual)} фт/хв, для поточної шляхової швидкості "
                    f"потрібно ≈ {_fmt(nominal)} фт/хв — {action}.",
                    "warnings", info,
                ))
        if "BANK ANGLE" in active:
            info = d("BANK ANGLE")
            out.append(Hint(
                "bank_angle", PRIORITY_CORRECT, "attitude",
                f"Завеликий крен: {_fmt(abs(_num(info.get('actual_roll_deg')) or 0.0), 1)}°, "
                f"допустимо до {_fmt(_num(info.get('max_allowed_deg')))}° — зменшіть крен.",
                "warnings", info,
            ))
        return out

    def _stability_hints(self, stability: Dict[str, Any]) -> List[Hint]:
        if stability.get("is_below_gate") is not True:
            return []
        rules = stability.get("rules") or {}
        out: List[Hint] = []
        for name in stability.get("failed_rules") or []:
            rule = rules.get(name)
            if not isinstance(rule, dict) or rule.get("evaluated") is not True:
                continue
            hint = self._rule_hint(name, rule, prefix="")
            if hint is not None:
                out.append(hint)
        return out

    def _gate_preview_hints(
        self,
        frame: Dict[str, Any],
        phase_info: Dict[str, Any],
        stability: Dict[str, Any],
        preview: Optional[Dict[str, Any]],
    ) -> List[Hint]:
        if not phase_info.get("on_approach") or stability.get("is_below_gate") is not False or not preview:
            return []
        alt = _num(frame.get("altitude_agl_ft"))
        gate = _num(preview.get("gate_altitude_ft"))
        if alt is None or gate is None or not (0.0 < alt - gate <= self.gate_lookahead_ft):
            return []
        rules = preview.get("rules") or {}
        out: List[Hint] = []
        for name in preview.get("failed_rules") or []:
            rule = rules.get(name)
            if not isinstance(rule, dict) or rule.get("evaluated") is not True:
                continue
            hint = self._rule_hint(name, rule, prefix=f"До воріт {_fmt(gate)} фт залишилось {_fmt(alt - gate)} фт. ")
            if hint is not None:
                out.append(Hint(f"gate_{hint.id}", PRIORITY_ADVISE, hint.category, hint.text, "gate_preview", hint.detail))
        return out

    def _landing_hints(self, phase_info: Dict[str, Any], landing: Dict[str, Any]) -> List[Hint]:
        if phase_info.get("phase") != "LANDING_ROLL" or landing.get("status") != "TOUCHDOWN_EVALUATED":
            return []
        # Debrief only the touchdown that started this landing roll, not an earlier one that the
        # analytics still reports while the new touchdown window is being collected.
        td_time = _num(landing.get("touchdown_time_sec"))
        if td_time is not None and self._phase_since is not None and td_time < self._phase_since - TOUCHDOWN_LOOKBACK_SEC:
            return []
        breakdown = landing.get("breakdown") or {}
        worst_key, worst_score = None, None
        for key in LANDING_COMPONENT_TEXT:
            part = breakdown.get(key)
            score = _num(part.get("score")) if isinstance(part, dict) and part.get("evaluated", True) else None
            if score is not None and (worst_score is None or score < worst_score):
                worst_key, worst_score = key, score
        text = f"Посадка оцінена в {_fmt(_num(landing.get('landing_score')), 1)} балів ({landing.get('rating') or '—'})."
        detail: Dict[str, Any] = {"touchdown_id": landing.get("touchdown_id"), "landing_score": landing.get("landing_score")}
        if worst_key is not None and worst_score is not None and worst_score < 100.0:
            label, field_name, unit, digits = LANDING_COMPONENT_TEXT[worst_key]
            value = _num(breakdown[worst_key].get(field_name))
            text += f" Найслабша складова — {label}: {_fmt(value, digits)} {unit} ({_fmt(worst_score)} з 100)."
            detail.update({"weakest_component": worst_key, "component_score": worst_score, "value": value})
        return [Hint(f"debrief_{landing.get('touchdown_id')}", PRIORITY_ADVISE, "debrief", text, "landing_score", detail)]

    # -------------------------------------------------------------- helpers

    @staticmethod
    def _rule_name(name: str) -> str:
        return {
            "sink_rate": "вертикальна швидкість",
            "airspeed": "швидкість",
            "flaps": "закрилки",
            "landing_gear": "шасі",
            "bank_angle": "крен",
            "ils_deviation": "відхилення від ILS",
        }.get(name, name)

    def _rule_hint(self, name: str, rule: Dict[str, Any], prefix: str) -> Optional[Hint]:
        builders: Dict[str, Callable[[Dict[str, Any]], Optional[str]]] = {
            "sink_rate": lambda r: (
                f"Зменшіть вертикальну швидкість зниження: {_fmt(_num(r.get('sink_rate_fpm')))} фт/хв, "
                f"допустимо до {_fmt(_num(r.get('max_allowed_fpm')))} фт/хв."
            ),
            "airspeed": self._airspeed_text,
            "flaps": lambda r: (
                f"Випустіть закрилки: зараз {_fmt((_num(r.get('actual_flap_ratio')) or 0.0) * self.flap_max_deg)}°, "
                f"потрібно щонайменше {_fmt((_num(r.get('required_min_flap_ratio')) or 0.0) * self.flap_max_deg)}°."
            ),
            "landing_gear": lambda r: "Шасі не в посадковому положенні.",
            "bank_angle": lambda r: (
                f"Зменшіть крен: {_fmt(abs(_num(r.get('actual_roll_deg')) or 0.0), 1)}°, "
                f"допустимо до {_fmt(_num(r.get('max_allowed_deg')))}°."
            ),
            "ils_deviation": self._ils_text,
        }
        builder = builders.get(name)
        if builder is None:
            return None
        text = builder(rule)
        if not text:
            return None
        category = {"sink_rate": "vertical", "airspeed": "speed", "flaps": "configuration",
                    "landing_gear": "configuration", "bank_angle": "attitude", "ils_deviation": "navigation"}[name]
        hint_id = {"airspeed": self._airspeed_id(rule)}.get(name, name)
        return Hint(hint_id, PRIORITY_CORRECT, category, prefix + text, "stabilized_approach", rule)

    @staticmethod
    def _airspeed_id(rule: Dict[str, Any]) -> str:
        ias, hi = _num(rule.get("actual_ias_kt")), _num(rule.get("max_allowed_kt"))
        return "speed_high" if ias is not None and hi is not None and ias > hi else "speed_low"

    @staticmethod
    def _airspeed_text(rule: Dict[str, Any]) -> Optional[str]:
        ias = _num(rule.get("actual_ias_kt"))
        lo, hi = _num(rule.get("min_allowed_kt")), _num(rule.get("max_allowed_kt"))
        target = _num(rule.get("target_ias_kt"))
        if ias is None or lo is None or hi is None:
            return None
        action = "Зменшіть" if ias > hi else "Збільшіть"
        return (f"{action} швидкість: IAS {_fmt(ias)} kt, цільова {_fmt(target)} kt "
                f"(допустимо {_fmt(lo)}–{_fmt(hi)} kt).")

    @staticmethod
    def _ils_text(rule: Dict[str, Any]) -> Optional[str]:
        parts = []
        loc, gs = _num(rule.get("localizer_dots")), _num(rule.get("glideslope_dots"))
        limit = _num(rule.get("max_allowed_dots"))
        if loc is not None and limit is not None and abs(loc) > limit:
            # X-Plane convention: positive horizontal deflection = fly right.
            parts.append(f"курсовий маяк {_fmt(abs(loc), 1)} точки — довертайте {'праворуч' if loc > 0 else 'ліворуч'}")
        if gs is not None and limit is not None and abs(gs) > limit:
            # Positive vertical deflection = fly up.
            parts.append(f"глісада {_fmt(abs(gs), 1)} точки — {'зменшіть зниження' if gs > 0 else 'збільшіть зниження'}")
        if not parts:
            return None
        return "Відхилення від ILS понад допустиме: " + "; ".join(parts) + "."
