#!/usr/bin/env python3
"""
Process flight journal sessions (data/journal/<session_id>/) into tables and plots for reports.

Usage:
    python tools/analyze_journal.py data/journal                 # every session in the folder
    python tools/analyze_journal.py data/journal/20261127T101500Z # one session
    python tools/analyze_journal.py data/journal --out reports    # write results elsewhere

For every session the script writes <out>/<session_id>/:
    summary.md               metadata, data rate, touchdowns, gate status, warnings, latency
    latency_by_screen.csv    end-to-end latency statistics per screen (ms)
    flight_profile.png       height AGL, IAS and vertical speed with flight phases and warnings
    latency_e2e.png          distribution of end-to-end latency per screen
    vision.csv / vision_vs_gps.png   (sessions with computer vision) camera vs GPS lateral offset
and <out>/sessions.csv with one row per session (for comparison tables).

Only values recorded in the journal are used; anything missing is reported as missing.
Plots need matplotlib (pip install matplotlib); without it the tables are still written.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

GATES_FT = (1000.0, 500.0)
REPO_ROOT = Path(__file__).resolve().parent.parent
MAX_VISION_MATCH_SEC = 0.2  # pair a camera frame with telemetry at most this far apart
TARGET_LATENCY_MS = (50.0, 70.0)  # ТЗ: end-to-end delay of the displays


def to_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def percentile(ordered: Sequence[float], p: float) -> float:
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * p
    lo = math.floor(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def describe(values: Iterable[float]) -> Optional[Dict[str, float]]:
    ordered = sorted(v for v in values if v is not None)
    if not ordered:
        return None
    return {
        "n": len(ordered),
        "mean": statistics.fmean(ordered),
        "sd": statistics.stdev(ordered) if len(ordered) > 1 else 0.0,
        "min": ordered[0],
        "p50": percentile(ordered, 0.50),
        "p95": percentile(ordered, 0.95),
        "p99": percentile(ordered, 0.99),
        "max": ordered[-1],
    }


def read_csv(path: Path) -> List[Dict[str, str]]:
    if not path.is_file():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def fmt(value: Optional[float], digits: int = 1) -> str:
    return "—" if value is None else f"{value:.{digits}f}"


class Session:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.id = path.name
        meta_path = path / "session.json"
        try:
            self.meta: Dict[str, Any] = json.loads(meta_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.meta = {}
            print(f"[{self.id}] session.json is missing", file=sys.stderr)
        except json.JSONDecodeError as e:
            self.meta = {}
            print(f"[{self.id}] session.json is unreadable: {e}", file=sys.stderr)
        self.telemetry = read_csv(path / "telemetry.csv")
        self.events = read_csv(path / "events.csv")
        self.latency = read_csv(path / "latency.csv")
        self.vision = read_csv(path / "vision.csv")

    # ------------------------------------------------------------- telemetry

    def series(self, column: str) -> List[Tuple[float, float]]:
        out = []
        for row in self.telemetry:
            t, v = to_float(row.get("time_sec")), to_float(row.get(column))
            if t is not None and v is not None:
                out.append((t, v))
        return out

    def data_rate_hz(self) -> Optional[float]:
        times = [t for t, _ in self.series("altitude_agl_ft")] or [
            to_float(r.get("time_sec")) for r in self.telemetry if to_float(r.get("time_sec")) is not None
        ]
        if len(times) < 2 or times[-1] <= times[0]:
            return None
        return (len(times) - 1) / (times[-1] - times[0])

    def touchdowns(self) -> List[Dict[str, Any]]:
        result = []
        for e in self.events:
            if e.get("event") != "TOUCHDOWN":
                continue
            try:
                detail = json.loads(e.get("detail") or "{}")
            except json.JSONDecodeError:
                detail = {}
            breakdown = detail.get("breakdown") or {}

            def measured(key: str, field: str) -> Optional[float]:
                part = breakdown.get(key)
                return to_float(part.get(field)) if isinstance(part, dict) else None

            result.append({
                "time_sec": to_float(e.get("time_sec")),
                "score": to_float(detail.get("landing_score")),
                "rating": detail.get("rating"),
                "vs_fpm": measured("vertical_speed", "touchdown_vsi_fpm"),
                "g": measured("vertical_g_force", "touchdown_g_load"),
                "centerline_m": measured("centerline_offset", "centerline_offset_m"),
                "roll_deg": measured("roll_angle", "roll_at_touchdown_deg"),
            })
        return result

    def gate_status(self) -> Dict[float, Optional[Dict[str, Any]]]:
        """Recorded approach status at the last descent through each gate before the last touchdown."""
        tds = self.touchdowns()
        last_td = tds[-1]["time_sec"] if tds else None
        found: Dict[float, Optional[Dict[str, Any]]] = {g: None for g in GATES_FT}
        prev_alt: Optional[float] = None
        for row in self.telemetry:
            t = to_float(row.get("time_sec"))
            alt = to_float(row.get("altitude_agl_ft"))
            if t is None or alt is None:
                continue
            if last_td is not None and t > last_td:
                break
            if prev_alt is not None:
                for gate in GATES_FT:
                    if prev_alt > gate >= alt:
                        found[gate] = {
                            "time_sec": t,
                            "status": row.get("approach_status") or "—",
                            "failed_rules": row.get("failed_rules") or "",
                            "ias_kt": to_float(row.get("indicated_airspeed_kt")),
                            "vs_fpm": to_float(row.get("vertical_speed_fpm")),
                        }
            prev_alt = alt
        return found

    def warning_onsets(self) -> Counter:
        return Counter(e.get("value") for e in self.events if e.get("event") == "WARNING_ON")

    def warning_times(self) -> Dict[str, List[float]]:
        out: Dict[str, List[float]] = defaultdict(list)
        for e in self.events:
            t = to_float(e.get("time_sec"))
            if e.get("event") == "WARNING_ON" and t is not None:
                out[e.get("value") or "?"].append(t)
        return out

    def phase_spans(self) -> List[Tuple[float, float, str]]:
        spans: List[Tuple[float, float, str]] = []
        current, start = None, None
        last_t = None
        for row in self.telemetry:
            t = to_float(row.get("time_sec"))
            if t is None:
                continue
            phase = row.get("flight_phase") or ""
            if phase != current:
                if current is not None and start is not None:
                    spans.append((start, t, current))
                current, start = phase, t
            last_t = t
        if current is not None and start is not None and last_t is not None:
            spans.append((start, last_t, current))
        return [s for s in spans if s[2]]

    # --------------------------------------------------------------- latency

    def latency_by_screen(self) -> Dict[str, Dict[str, Optional[Dict[str, float]]]]:
        groups: Dict[str, Dict[str, List[float]]] = defaultdict(lambda: defaultdict(list))
        for row in self.latency:
            name = f"{row.get('device') or row.get('client_id')} [{row.get('view')}]"
            for col in ("e2e_ms", "server_ms", "network_ms", "render_ms", "sync_uncertainty_ms"):
                v = to_float(row.get(col))
                if v is not None:
                    groups[name][col].append(v)
        return {name: {col: describe(vals) for col, vals in cols.items()} for name, cols in groups.items()}


# ------------------------------------------------------------------- vision

def load_runway(key: str) -> Optional[Dict[str, float]]:
    """Runway threshold and heading from services/analytics-service/runways.py."""
    sys.path.insert(0, str(REPO_ROOT / "services" / "analytics-service"))
    try:
        from runways import AIRPORT_RUNWAY_DB
    except ImportError as e:
        print(f"Runway database not available: {e}", file=sys.stderr)
        return None
    return AIRPORT_RUNWAY_DB.get(key)


def signed_cross_track_m(lat: float, lon: float, rwy: Dict[str, float]) -> float:
    """
    Cross-track distance from the runway centerline, positive = right of the runway direction.
    Same great-circle formula as LandingScoreEvaluator.calculate_gps_cross_track_m, sign kept.
    """
    r_earth = 6371000.0
    lat1, lon1 = math.radians(rwy["threshold_lat"]), math.radians(rwy["threshold_lon"])
    lat2, lon2 = math.radians(lat), math.radians(lon)
    dlat, dlon = lat2 - lat1, lon2 - lon1
    a = math.sin(dlat / 2.0) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2.0) ** 2
    d12 = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    brg = math.atan2(math.sin(dlon) * math.cos(lat2),
                     math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon))
    return math.asin(math.sin(d12) * math.sin(brg - math.radians(rwy["heading_deg"]))) * r_earth


def vision_pairs(session: "Session", rwy: Optional[Dict[str, float]]) -> List[Dict[str, float]]:
    """Camera results matched to the nearest telemetry frame (by UDP receive time)."""
    if not session.vision or rwy is None:
        return []
    tel = []
    for row in session.telemetry:
        src, lat, lon = to_float(row.get("source_unix")), to_float(row.get("latitude")), to_float(row.get("longitude"))
        if src is not None and lat is not None and lon is not None:
            tel.append((src, lat, lon, to_float(row.get("altitude_agl_ft")), to_float(row.get("time_sec"))))
    if not tel:
        return []
    tel.sort()
    times = [t[0] for t in tel]
    import bisect

    pairs = []
    for row in session.vision:
        cv_m, frame_t = to_float(row.get("lateral_offset_m")), to_float(row.get("frame_unix"))
        if cv_m is None or frame_t is None or row.get("detected") != "1":
            continue
        i = bisect.bisect_left(times, frame_t)
        best = min((j for j in (i - 1, i) if 0 <= j < len(tel)), key=lambda j: abs(times[j] - frame_t))
        if abs(times[best] - frame_t) > MAX_VISION_MATCH_SEC:
            continue
        _, lat, lon, agl, t_rel = tel[best]
        pairs.append({"time_sec": t_rel, "agl_ft": agl, "cv_m": cv_m, "gps_m": signed_cross_track_m(lat, lon, rwy)})
    return pairs


def vision_summary(session: "Session", rwy: Optional[Dict[str, float]]) -> Optional[Dict[str, Any]]:
    if not session.vision:
        return None
    detected = [r for r in session.vision if r.get("detected") == "1"]
    pairs = vision_pairs(session, rwy)
    errors = [p["cv_m"] - p["gps_m"] for p in pairs]
    return {
        "frames": len(session.vision),
        "detection_rate": len(detected) / len(session.vision),
        "inference_ms": describe(to_float(r.get("inference_ms")) for r in session.vision if to_float(r.get("inference_ms")) is not None),
        "pipeline_ms": describe(to_float(r.get("pipeline_ms")) for r in session.vision if to_float(r.get("pipeline_ms")) is not None),
        "frame_to_gateway_ms": describe(
            to_float(r.get("frame_to_gateway_ms")) for r in session.vision if to_float(r.get("frame_to_gateway_ms")) is not None),
        "pairs": len(pairs),
        "error_m": describe(errors),
        "abs_error_m": describe(abs(e) for e in errors),
    }


# ------------------------------------------------------------------- output

def write_latency_csv(session: Session, out_dir: Path) -> None:
    with open(out_dir / "latency_by_screen.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["screen", "n", "e2e_mean", "e2e_sd", "e2e_p50", "e2e_p95", "e2e_p99", "e2e_max",
                    "server_mean", "network_mean", "render_mean", "sync_uncertainty_max",
                    f"share_le_{TARGET_LATENCY_MS[0]:.0f}ms", f"share_le_{TARGET_LATENCY_MS[1]:.0f}ms"])
        raw = defaultdict(list)
        for row in session.latency:
            v = to_float(row.get("e2e_ms"))
            if v is not None:
                raw[f"{row.get('device') or row.get('client_id')} [{row.get('view')}]"].append(v)
        for name, stats in session.latency_by_screen().items():
            e2e = stats.get("e2e_ms")
            if not e2e:
                continue
            values = raw[name]

            def mean_of(col: str) -> str:
                s = stats.get(col)
                return "" if not s else f"{s['mean']:.2f}"

            sync = stats.get("sync_uncertainty_ms")
            w.writerow([
                name, e2e["n"], f"{e2e['mean']:.2f}", f"{e2e['sd']:.2f}", f"{e2e['p50']:.2f}",
                f"{e2e['p95']:.2f}", f"{e2e['p99']:.2f}", f"{e2e['max']:.2f}",
                mean_of("server_ms"), mean_of("network_ms"), mean_of("render_ms"),
                "" if not sync else f"{sync['max']:.2f}",
                f"{sum(v <= TARGET_LATENCY_MS[0] for v in values) / len(values):.4f}",
                f"{sum(v <= TARGET_LATENCY_MS[1] for v in values) / len(values):.4f}",
            ])


def write_summary_md(session: Session, out_dir: Path, rwy: Optional[Dict[str, float]] = None) -> None:
    m = session.meta
    lines = [
        f"# Сесія {session.id}",
        "",
        f"- Курсант: {m.get('student') or '—'}",
        f"- Вправа: {m.get('scenario') or '—'}",
        f"- Примітки: {m.get('notes') or '—'}",
        f"- Літак: {m.get('aircraft') or '—'}; аеродром {m.get('airport_icao') or '—'}, ЗПС {m.get('runway_ident') or '—'}",
        f"- Початок (UTC): {m.get('started_utc') or '—'}; тривалість: {fmt(to_float(m.get('duration_sec')), 0)} с",
        f"- Рядків телеметрії: {len(session.telemetry)}; середня частота запису: {fmt(session.data_rate_hz(), 1)} Гц",
        "",
        "## Торкання",
        "",
    ]
    tds = session.touchdowns()
    if tds:
        lines += ["| t, с | Оцінка | Категорія | Vy, фт/хв | n_y, g | Відхилення від осі, м | Крен, ° |",
                  "|---|---|---|---|---|---|---|"]
        for td in tds:
            lines.append(f"| {fmt(td['time_sec'])} | {fmt(td['score'])} | {td['rating'] or '—'} | {fmt(td['vs_fpm'], 0)} "
                         f"| {fmt(td['g'], 2)} | {fmt(td['centerline_m'])} | {fmt(td['roll_deg'])} |")
    else:
        lines.append("Торкань у записі немає.")

    lines += ["", "## Статус заходу на воротах стабілізації (останнє проходження до торкання)", ""]
    for gate, info in session.gate_status().items():
        if info is None:
            lines.append(f"- {gate:.0f} фт: літак не проходив ці ворота на зниженні")
        else:
            failed = f", порушено: {info['failed_rules']}" if info["failed_rules"] else ""
            lines.append(f"- {gate:.0f} фт: t = {fmt(info['time_sec'])} с, {info['status']}{failed} "
                         f"(IAS {fmt(info['ias_kt'], 0)} kt, Vy {fmt(info['vs_fpm'], 0)} фт/хв)")

    lines += ["", "## Попередження (кількість увімкнень)", ""]
    onsets = session.warning_onsets()
    lines += [f"- {name}: {count}" for name, count in onsets.most_common()] or ["Попереджень не було."]

    lines += ["", "## Затримка «UDP-пакет → кадр на екрані», мс", ""]
    lat = session.latency_by_screen()
    if lat:
        lines += ["| Екран | n | Середнє | СКВ | p50 | p95 | Макс | Сервер | Мережа | Відмальовування | ±синхр. |",
                  "|---|---|---|---|---|---|---|---|---|---|---|"]
        for name, stats in lat.items():
            e2e = stats.get("e2e_ms")
            if not e2e:
                continue

            def mean_of(col: str) -> str:
                s = stats.get(col)
                return "—" if not s else f"{s['mean']:.1f}"

            sync = stats.get("sync_uncertainty_ms")
            sync_text = "—" if not sync else f"{sync['max']:.1f}"
            lines.append(f"| {name} | {e2e['n']} | {e2e['mean']:.1f} | {e2e['sd']:.1f} | {e2e['p50']:.1f} | "
                         f"{e2e['p95']:.1f} | {e2e['max']:.1f} | {mean_of('server_ms')} | {mean_of('network_ms')} | "
                         f"{mean_of('render_ms')} | {sync_text} |")
    else:
        lines.append("Замірів затримки в сесії немає (жоден екран не був підключений під час запису).")

    vis = vision_summary(session, rwy)
    if vis is not None:
        lines += ["", "## Комп'ютерний зір (YOLO11)", ""]
        lines.append(f"- Кадрів: {vis['frames']}; ЗПС виявлено: {vis['detection_rate'] * 100:.1f} %")
        for key, label in (("inference_ms", "Інференс моделі"), ("pipeline_ms", "Кадр → результат"),
                           ("frame_to_gateway_ms", "Кадр → шлюз")):
            st = vis[key]
            if st:
                lines.append(f"- {label}, мс: середнє {st['mean']:.1f}, p95 {st['p95']:.1f}, макс {st['max']:.1f} (n = {st['n']})")
        if vis["pairs"]:
            err, aerr = vis["error_m"], vis["abs_error_m"]
            lines.append(f"- Бічне відхилення: камера − GPS, м: середнє {err['mean']:.2f}, СКВ {err['sd']:.2f}; "
                         f"|похибка| p50 {aerr['p50']:.2f}, p95 {aerr['p95']:.2f} (пар кадр/телеметрія: {vis['pairs']})")
        else:
            lines.append("- Порівняння з GPS неможливе: немає метричних оцінок (не задано ширину ЗПС) або даних ЗПС.")
    (out_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


PHASE_COLORS = {
    "GROUND": "#d9d9d9", "CLIMB": "#a1d99b", "CRUISE": "#deebf7",
    "APPROACH": "#fdd0a2", "LANDING_ROLL": "#fcbba1",
}


def plot_session(session: Session, out_dir: Path, plt: Any) -> None:
    agl, ias, vs = session.series("altitude_agl_ft"), session.series("indicated_airspeed_kt"), session.series("vertical_speed_fpm")
    if agl:
        fig, axes = plt.subplots(3, 1, figsize=(10, 7.5), sharex=True)
        for ax, data, label in zip(axes, (agl, ias, vs), ("Висота AGL, фт", "IAS, kt", "Vy, фт/хв")):
            for start, end, phase in session.phase_spans():
                ax.axvspan(start, end, color=PHASE_COLORS.get(phase, "#f0f0f0"), alpha=0.5, lw=0)
            if data:
                ax.plot([t for t, _ in data], [v for _, v in data], color="#1f4e79", lw=1.2)
            ax.set_ylabel(label)
            ax.grid(True, alpha=0.3)
        for gate in GATES_FT:
            axes[0].axhline(gate, color="#7f7f7f", lw=0.8, ls="--")
        for name, times in session.warning_times().items():
            for t in times:
                axes[0].axvline(t, color="#c00000", lw=0.6, alpha=0.6)
        for td in session.touchdowns():
            if td["time_sec"] is not None:
                for ax in axes:
                    ax.axvline(td["time_sec"], color="black", lw=1.0)
        axes[-1].set_xlabel("Час від початку запису, с")
        present = [p for p in PHASE_COLORS if any(span[2] == p for span in session.phase_spans())]
        handles = [plt.Rectangle((0, 0), 1, 1, color=PHASE_COLORS[p], alpha=0.5) for p in present]
        handles.append(plt.Line2D([0], [0], color="#c00000", lw=0.8))
        handles.append(plt.Line2D([0], [0], color="black", lw=1.0))
        axes[0].legend(handles, present + ["попередження", "торкання"], loc="upper right", fontsize=7, ncol=3)
        fig.tight_layout()
        fig.savefig(out_dir / "flight_profile.png", dpi=200)
        plt.close(fig)

    raw = defaultdict(list)
    for row in session.latency:
        v = to_float(row.get("e2e_ms"))
        if v is not None:
            raw[f"{row.get('device') or row.get('client_id')} [{row.get('view')}]"].append(v)
    if raw:
        names = list(raw.keys())
        fig, ax = plt.subplots(figsize=(max(6, 1.6 * len(names) + 3), 4.5))
        ax.boxplot([raw[n] for n in names], whis=(5, 95), showfliers=True, flierprops={"markersize": 2})
        ax.set_xticks(range(1, len(names) + 1))
        ax.set_xticklabels(names, rotation=15, ha="right")
        for limit in TARGET_LATENCY_MS:
            ax.axhline(limit, color="#c00000", lw=0.8, ls="--")
        ax.set_ylabel("Затримка UDP-пакет → кадр, мс")
        ax.grid(True, axis="y", alpha=0.3)
        fig.tight_layout()
        fig.savefig(out_dir / "latency_e2e.png", dpi=200)
        plt.close(fig)


def plot_vision(pairs: List[Dict[str, float]], out_dir: Path, plt: Any) -> None:
    if not pairs:
        return
    fig, ax = plt.subplots(figsize=(10, 4))
    ax.plot([p["time_sec"] for p in pairs], [p["gps_m"] for p in pairs], color="#1f4e79", lw=1.2, label="GPS (X-Plane)")
    ax.plot([p["time_sec"] for p in pairs], [p["cv_m"] for p in pairs], color="#c55a11", lw=0, marker=".", ms=3,
            label="Камера (YOLO11)")
    ax.axhline(0, color="black", lw=0.6)
    ax.set_xlabel("Час від початку запису, с")
    ax.set_ylabel("Відхилення від осі ЗПС, м (+ праворуч)")
    ax.grid(True, alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(out_dir / "vision_vs_gps.png", dpi=200)
    plt.close(fig)


def session_row(session: Session) -> Dict[str, Any]:
    tds = session.touchdowns()
    gates = session.gate_status()
    lat = session.latency_by_screen()
    all_e2e = [to_float(r.get("e2e_ms")) for r in session.latency]
    e2e = describe(v for v in all_e2e if v is not None)
    return {
        "session_id": session.id,
        "student": session.meta.get("student", ""),
        "scenario": session.meta.get("scenario", ""),
        "duration_sec": session.meta.get("duration_sec", ""),
        "telemetry_rows": len(session.telemetry),
        "data_rate_hz": "" if session.data_rate_hz() is None else round(session.data_rate_hz(), 2),
        "touchdowns": len(tds),
        "last_landing_score": "" if not tds or tds[-1]["score"] is None else tds[-1]["score"],
        "gate_1000_status": (gates[1000.0] or {}).get("status", ""),
        "gate_500_status": (gates[500.0] or {}).get("status", ""),
        "warning_onsets": "; ".join(f"{k}={v}" for k, v in session.warning_onsets().most_common()),
        "screens": len(lat),
        "e2e_n": "" if not e2e else e2e["n"],
        "e2e_mean_ms": "" if not e2e else round(e2e["mean"], 2),
        "e2e_p95_ms": "" if not e2e else round(e2e["p95"], 2),
        "e2e_max_ms": "" if not e2e else round(e2e["max"], 2),
    }


def find_sessions(paths: Sequence[Path]) -> List[Path]:
    found: List[Path] = []
    for p in paths:
        if (p / "telemetry.csv").is_file() or (p / "session.json").is_file():
            found.append(p)
        elif p.is_dir():
            found.extend(sorted(d for d in p.iterdir() if d.is_dir() and (d / "telemetry.csv").is_file()))
        else:
            print(f"Not a journal session or folder: {p}", file=sys.stderr)
    return found


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+", type=Path, help="journal folder or session folders")
    ap.add_argument("--out", type=Path, default=None, help="output folder (default: <journal>/_reports)")
    ap.add_argument("--runway", default=None, help="runway key for the camera-vs-GPS comparison, e.g. UKLL:13 "
                    "(default: from each session's airport and runway)")
    args = ap.parse_args()

    sessions = find_sessions(args.paths)
    if not sessions:
        print("No journal sessions found.", file=sys.stderr)
        return 1
    out_root = args.out or sessions[0].parent / "_reports"
    out_root.mkdir(parents=True, exist_ok=True)

    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        plt = None
        print("matplotlib is not installed: tables only (pip install matplotlib for plots).", file=sys.stderr)

    rows = []
    for path in sessions:
        session = Session(path)
        out_dir = out_root / session.id
        out_dir.mkdir(parents=True, exist_ok=True)
        key = args.runway or f"{session.meta.get('airport_icao', '')}:{session.meta.get('runway_ident', '')}"
        rwy = load_runway(key) if session.vision else None
        write_summary_md(session, out_dir, rwy)
        write_latency_csv(session, out_dir)
        pairs = vision_pairs(session, rwy)
        if pairs:
            with open(out_dir / "vision.csv", "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(pairs[0].keys()))
                w.writeheader()
                w.writerows(pairs)
        if plt is not None:
            plot_session(session, out_dir, plt)
            plot_vision(pairs, out_dir, plt)
        rows.append(session_row(session))
        print(f"{session.id}: {len(session.telemetry)} rows, {len(session.events)} events, "
              f"{len(session.latency)} latency samples -> {out_dir}")

    with open(out_root / "sessions.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"Summary of {len(rows)} session(s): {out_root / 'sessions.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
