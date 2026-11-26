"""
Tests for the rule-based training copilot.
"""

import csv
import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from ai_warnings import FlightWarningsGenerator
from copilot import PRIORITY_ADVISE, PRIORITY_CORRECT, PRIORITY_CRITICAL, TrainingCopilot
from flight_phase import FlightPhaseTracker, normalize_frame
from stabilized_approach import StabilizedApproachMonitor

DATA_CSV = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "data", "telemetry_essential.csv"))

APPROACH = {"phase": "APPROACH", "is_airborne": True, "on_approach": True}


def frame(**overrides):
    base = {
        "time_sec": 100.0,
        "altitude_agl_ft": 400.0,
        "vertical_speed_fpm": -500.0,
        "indicated_airspeed_kt": 66.0,
        "groundspeed_kt": 64.0,
        "flap_ratio": 1.0,
        "gear_ratio": 1.0,
        "roll_deg": 1.0,
    }
    base.update(overrides)
    return base


class TestCopilot(unittest.TestCase):
    def setUp(self):
        self.monitor = StabilizedApproachMonitor()
        self.warnings = FlightWarningsGenerator()
        self.copilot = TrainingCopilot()

    def run_frame(self, f, phase=APPROACH, landing=None, vmc=True):
        stability = self.monitor.evaluate_frame(f, is_vmc=vmc)
        warn = self.warnings.evaluate_warnings(f, is_airborne=phase["is_airborne"],
                                               on_approach=phase["on_approach"], stability=stability)
        preview = None
        if stability.get("is_below_gate") is False:
            preview = self.monitor.evaluate_frame({**f, "altitude_agl_ft": 500.0 if vmc else 1000.0}, is_vmc=vmc)
        return self.copilot.evaluate(f, phase, stability, warn, landing or {}, preview)

    def ids(self, result):
        return [h["id"] for h in result["hints"]]

    def test_stabilized_approach_gives_no_hints(self):
        result = self.run_frame(frame())
        self.assertEqual(result["hints"], [])
        self.assertIsNone(result["primary"])

    def test_unstabilized_below_gate_go_around_first(self):
        result = self.run_frame(frame(indicated_airspeed_kt=85.0, flap_ratio=0.0))
        self.assertEqual(result["primary"]["id"], "go_around")
        self.assertEqual(result["primary"]["priority"], PRIORITY_CRITICAL)
        self.assertIn("speed_high", self.ids(result))
        self.assertIn("flaps", self.ids(result))
        flaps = next(h for h in result["hints"] if h["id"] == "flaps")
        self.assertIn("зараз 0°", flaps["text"])
        self.assertIn("15°", flaps["text"])  # min flap ratio 0.5 of 30 deg travel
        speed = next(h for h in result["hints"] if h["id"] == "speed_high")
        self.assertIn("85", speed["text"])
        self.assertEqual(speed["priority"], PRIORITY_CORRECT)

    def test_sink_rate_warning_and_rule_merge_into_one_critical_hint(self):
        result = self.run_frame(frame(vertical_speed_fpm=-1300.0))
        self.assertEqual(self.ids(result).count("sink_rate"), 1)
        sink = next(h for h in result["hints"] if h["id"] == "sink_rate")
        self.assertEqual(sink["priority"], PRIORITY_CRITICAL)
        self.assertIn("−1300", sink["text"])

    def test_low_speed_is_its_own_hint(self):
        result = self.run_frame(frame(indicated_airspeed_kt=55.0))
        self.assertIn("speed_low", self.ids(result))
        self.assertIn("Збільшіть", next(h for h in result["hints"] if h["id"] == "speed_low")["text"])

    def test_gate_preview_advice_before_the_gate(self):
        result = self.run_frame(frame(altitude_agl_ft=700.0, flap_ratio=10.0 / 30.0))
        hint = next(h for h in result["hints"] if h["id"] == "gate_flaps")
        self.assertEqual(hint["priority"], PRIORITY_ADVISE)
        self.assertIn("До воріт 500 фт залишилось 200 фт", hint["text"])
        # Further than the lookahead: no advice yet
        self.assertEqual(self.run_frame(frame(altitude_agl_ft=900.0, flap_ratio=0.0))["hints"], [])

    def test_missing_data_never_produces_advice(self):
        result = self.run_frame(frame(indicated_airspeed_kt=None, flap_ratio=None))
        self.assertNotIn("speed_high", self.ids(result))
        self.assertNotIn("flaps", self.ids(result))
        self.assertNotIn("go_around", self.ids(result))

    def test_since_tracks_continuous_activity(self):
        cruise = {"phase": "CRUISE", "is_airborne": True, "on_approach": False}
        steep = dict(altitude_agl_ft=3000.0, vertical_speed_fpm=0.0, flap_ratio=0.0, roll_deg=35.0)
        first = self.run_frame(frame(time_sec=10.0, **steep), phase=cruise)
        self.assertEqual(first["new_hint_ids"], ["bank_angle"])
        later = self.run_frame(frame(time_sec=12.5, **steep), phase=cruise)
        bank = next(h for h in later["hints"] if h["id"] == "bank_angle")
        self.assertEqual(later["new_hint_ids"], [])
        self.assertEqual(bank["since_sec"], 10.0)
        self.assertEqual(bank["active_for_sec"], 2.5)
        self.run_frame(frame(time_sec=13.0, **dict(steep, roll_deg=5.0)), phase=cruise)
        again = self.run_frame(frame(time_sec=14.0, **steep), phase=cruise)
        self.assertEqual(again["new_hint_ids"], ["bank_angle"])

    def test_landing_debrief_names_weakest_component(self):
        landing = {
            "status": "TOUCHDOWN_EVALUATED", "touchdown_id": 2, "landing_score": 51.3, "rating": "HARD LANDING",
            "touchdown_time_sec": 99.5,
            "breakdown": {
                "vertical_speed": {"evaluated": True, "score": 70.0, "touchdown_vsi_fpm": -277.0},
                "vertical_g_force": {"evaluated": True, "score": 4.0, "touchdown_g_load": 2.44},
                "centerline_offset": {"evaluated": True, "score": 60.0, "centerline_offset_m": 7.0},
                "roll_angle": {"evaluated": True, "score": 95.0, "roll_at_touchdown_deg": 0.8},
            },
        }
        roll = {"phase": "LANDING_ROLL", "is_airborne": False, "on_approach": False}
        result = self.run_frame(frame(altitude_agl_ft=0.0, vertical_speed_fpm=0.0, time_sec=100.0), phase=roll, landing=landing)
        debrief = result["primary"]
        self.assertEqual(debrief["id"], "debrief_2")
        self.assertIn("51,3", debrief["text"])
        self.assertIn("перевантаження", debrief["text"])
        self.assertIn("2,44 g", debrief["text"])

    def test_recorded_ukll_flight(self):
        """Real recording: unstabilized fast approach without flaps, then two touchdowns."""
        import server

        with open(DATA_CSV, encoding="utf-8") as f:
            rows = [normalize_frame(r) for r in csv.DictReader(f)]
        tracker, copilot = FlightPhaseTracker(), TrainingCopilot()
        onsets = {}
        for row in rows:
            state = tracker.update(row)
            result = server.evaluate_with_phase(row, state, is_vmc=True, copilot=copilot)
            for hid in result["copilot"]["new_hint_ids"]:
                onsets[hid] = onsets.get(hid, 0) + 1
        self.assertGreaterEqual(onsets.get("go_around", 0), 1)
        self.assertGreaterEqual(onsets.get("flaps", 0), 1)
        self.assertEqual(onsets.get("debrief_1"), 1)
        self.assertEqual(onsets.get("debrief_2"), 1)


if __name__ == "__main__":
    unittest.main()


class TestIlsAndGoAroundFloor(unittest.TestCase):
    def test_ils_rule_not_applicable_on_visual_approach(self):
        res = StabilizedApproachMonitor().evaluate_frame(frame(), is_vmc=True)
        self.assertEqual(res["rules"]["ils_deviation"]["status"], "NOT_APPLICABLE_VISUAL_APPROACH")
        self.assertTrue(res["is_stabilized"])

    def test_ils_rule_needs_deflections(self):
        monitor = StabilizedApproachMonitor(approach_type="ILS")
        res = monitor.evaluate_frame(frame(), is_vmc=True)
        self.assertIsNone(res["is_stabilized"])  # cannot be judged without NAV1 data
        self.assertIn("MISSING_TELEMETRY: nav1_loc_dots", res["missing_telemetry"])

    def test_ils_deviation_beyond_one_dot(self):
        monitor = StabilizedApproachMonitor(approach_type="ILS")
        ok = monitor.evaluate_frame(frame(nav1_loc_dots=0.4, nav1_gs_dots=-0.9), is_vmc=True)
        self.assertTrue(ok["is_stabilized"])
        bad = monitor.evaluate_frame(frame(nav1_loc_dots=1.6, nav1_gs_dots=-1.3), is_vmc=True)
        self.assertEqual(bad["failed_rules"], ["ils_deviation"])

        copilot = TrainingCopilot()
        hints = copilot.evaluate(frame(), APPROACH, bad, {"active_warnings": []}, {})
        text = next(h["text"] for h in hints["hints"] if h["id"] == "ils_deviation")
        self.assertIn("курсовий маяк 1,6 точки — довертайте праворуч", text)
        self.assertIn("глісада 1,3 точки — збільшіть зниження", text)

    def test_go_around_floor(self):
        unstable = {"is_below_gate": True, "is_stabilized": False, "failed_rules": ["airspeed"]}
        low = frame(altitude_agl_ft=30.0)
        default = FlightWarningsGenerator().evaluate_warnings(low, is_airborne=True, on_approach=True, stability=unstable)
        self.assertIn("UNSTABILIZED - GO AROUND", default["active_warnings"])
        floored = FlightWarningsGenerator(go_around_min_agl_ft=50.0).evaluate_warnings(
            low, is_airborne=True, on_approach=True, stability=unstable)
        self.assertNotIn("UNSTABILIZED - GO AROUND", floored["active_warnings"])
        self.assertEqual(floored["details"]["UNSTABILIZED - GO AROUND"]["status"], "BELOW_DECISION_FLOOR")
