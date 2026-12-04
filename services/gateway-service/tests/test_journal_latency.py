"""
Tests for the flight journal (CSV sessions) and the end-to-end latency monitor.
"""

import csv
import io
import json
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

current_dir = Path(__file__).resolve().parent
sys.path.insert(0, str(current_dir.parent / "src"))

from aggregator import normalize_telemetry, packet_source_time
from flight_journal import TELEMETRY_HEADER, FlightJournal, JournalError
from latency_monitor import LatencyMonitor, describe


def telemetry_frame(packet_iso: str, agl: float = 450.0, ias: float = 70.0) -> dict:
    """Nested snapshot in telemetry-service's shape, normalized like the gateway does."""
    return normalize_telemetry({
        "timestamp": packet_iso,
        "status": {"connection": "CONNECTED", "last_packet_time": packet_iso},
        "speeds": {"indicated_airspeed_kt": ias, "groundspeed_kt": 68.0},
        "attitude": {"pitch_deg": -2.5, "roll_deg": 1.0, "heading_true_deg": 135.8},
        "position": {"latitude": 49.82, "longitude": 23.94, "altitude_agl_ft": agl, "on_runway": False},
        "dynamics": {"vertical_speed_fpm": -380.0, "g_load_normal": 1.01},
        "controls": {"flap_ratio": 1.0, "gear_ratio": 1.0, "elevator": -0.1},
        "engine": {"rpm": 1750.0, "throttle_ratio": 0.3},
        "flight_times": {"total_time_sec": 812.5},
    })


def analytics_result(phase="APPROACH", status="STABILIZED", warnings=(), landing=None) -> dict:
    return {
        "flight_phase": {"phase": phase, "is_airborne": True, "on_approach": phase == "APPROACH"},
        "stabilized_approach": {
            "status": status,
            "is_below_gate": True,
            "failed_rules": [] if status == "STABILIZED" else ["sink_rate"],
            "gate_applied": "VMC_500FT",
            "altitude_agl_ft": 450.0,
        },
        "warnings": {"active_warnings": list(warnings), "details": {}},
        "landing_score": landing or {"status": "NO_TOUCHDOWN_YET"},
    }


def read_csv(path: Path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


class TestPacketSourceTime(unittest.TestCase):
    def test_parses_utc_iso(self):
        frame = telemetry_frame("2026-11-27T10:00:00.250000+00:00")
        self.assertAlmostEqual(packet_source_time(frame), 1795773600.25, places=3)

    def test_missing_or_bad_value_is_none(self):
        self.assertIsNone(packet_source_time({}))
        self.assertIsNone(packet_source_time({"status": {"last_packet_time": None}}))
        self.assertIsNone(packet_source_time({"status": {"last_packet_time": "not a date"}}))


class TestFlightJournal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.journal = FlightJournal(self.root, max_rate_hz=0, aircraft="Default C172SP G1000",
                                     airport_icao="UKLL", runway_ident="13")

    def tearDown(self):
        self.journal.close()
        self.tmp.cleanup()

    def test_idle_journal_ignores_stream(self):
        self.journal.on_telemetry(telemetry_frame("2026-11-27T10:00:00+00:00"), 1.0, 2.0)
        self.journal.on_analytics(analytics_result(), 2.0)
        self.assertFalse(self.journal.status()["recording"])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_session_records_fresh_frames_and_analytics_state(self):
        status = self.journal.start(student="Курсант 1", scenario="Коло RWY 13")
        sid = status["session_id"]
        with self.assertRaises(JournalError):
            self.journal.start()

        t0 = time.time()
        self.journal.on_analytics(analytics_result(warnings=("SINK RATE",)), t0)
        frame = telemetry_frame("2026-11-27T10:00:00+00:00")
        self.journal.on_telemetry(frame, 100.0, t0 + 0.01)
        self.journal.on_telemetry(frame, 100.0, t0 + 0.02)  # heartbeat resend: skipped
        self.journal.on_telemetry(telemetry_frame("2026-11-27T10:00:00.05+00:00", agl=440.0), 100.05, t0 + 0.06)
        summary = self.journal.stop()

        rows = read_csv(self.root / sid / "telemetry.csv")
        self.assertEqual(len(rows), 2)
        self.assertEqual(list(rows[0].keys()), TELEMETRY_HEADER)
        self.assertEqual(rows[0]["indicated_airspeed_kt"], "70.0")
        self.assertEqual(rows[0]["elevator_stick"], "-0.1")
        self.assertEqual(rows[0]["engine_rpm"], "1750.0")
        self.assertEqual(rows[0]["on_runway"], "0")
        self.assertEqual(rows[0]["total_time"], "812.5")
        self.assertEqual(rows[0]["flight_phase"], "APPROACH")
        self.assertEqual(rows[0]["active_warnings"], "SINK RATE")
        self.assertEqual(rows[1]["altitude_agl_ft"], "440.0")
        self.assertEqual(rows[0]["oil_temp_c"], "")  # missing values stay empty, never invented

        self.assertEqual(summary["status"], "complete")
        self.assertEqual(summary["student"], "Курсант 1")
        self.assertEqual(summary["telemetry_rows"], 2)
        meta = json.loads((self.root / sid / "session.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["aircraft"], "Default C172SP G1000")
        self.assertFalse(self.journal.status()["recording"])

    def test_rate_limit(self):
        journal = FlightJournal(self.root, max_rate_hz=10)
        sid = journal.start()["session_id"]
        t0 = time.time()
        for i in range(10):  # 50 Hz for 0.2 s -> 2 rows at 10 Hz
            journal.on_telemetry(telemetry_frame("2026-11-27T10:00:00+00:00"), 100.0 + i * 0.02, t0 + i * 0.02)
        journal.stop()
        self.assertEqual(len(read_csv(self.root / sid / "telemetry.csv")), 2)

    def test_events(self):
        sid = self.journal.start()["session_id"]
        t = time.time()
        self.journal.on_analytics(analytics_result(phase="CLIMB", status="NOT_ON_APPROACH"), t)
        self.journal.on_analytics(analytics_result(phase="APPROACH", status="STABILIZED"), t + 1)
        self.journal.on_analytics(analytics_result(status="UNSTABILIZED", warnings=("SINK RATE",)), t + 2)
        self.journal.on_analytics(analytics_result(status="UNSTABILIZED", warnings=("SINK RATE",)), t + 2.1)
        self.journal.on_analytics(analytics_result(status="STABILIZED"), t + 3)
        landing = {"status": "TOUCHDOWN_EVALUATED", "touchdown_id": 1, "landing_score": 81.5,
                   "rating": "GOOD", "touchdown_time_sec": 950.2}
        self.journal.on_analytics(analytics_result(phase="LANDING_ROLL", landing=landing), t + 4)
        self.journal.on_analytics(analytics_result(phase="LANDING_ROLL", landing=landing), t + 4.1)
        hinted = analytics_result(status="UNSTABILIZED")
        hinted["copilot"] = {"primary": {"id": "go_around"}, "new_hint_ids": ["go_around"],
                             "hints": [{"id": "go_around", "level": "CRITICAL", "category": "approach",
                                        "text": "Виконайте відхід на друге коло."}]}
        self.journal.on_analytics(hinted, t + 5)
        summary = self.journal.stop()

        events = [(e["event"], e["value"]) for e in read_csv(self.root / sid / "events.csv")]
        self.assertEqual(events[0][0], "SESSION_START")
        self.assertIn(("PHASE", "CLIMB"), events)
        self.assertIn(("PHASE", "APPROACH"), events)
        self.assertIn(("APPROACH_STATUS", "UNSTABILIZED"), events)
        self.assertEqual(events.count(("WARNING_ON", "SINK RATE")), 1)
        self.assertEqual(events.count(("WARNING_OFF", "SINK RATE")), 1)
        self.assertEqual(events.count(("TOUCHDOWN", "81.5")), 1)
        self.assertEqual(events[-1][0], "SESSION_STOP")
        self.assertEqual(summary["warning_onsets"], {"SINK RATE": 1})
        self.assertIn(("COPILOT_HINT", "go_around"), events)
        self.assertEqual(summary["copilot_hint_onsets"], {"go_around": 1})
        self.assertEqual(summary["touchdowns"][0]["landing_score"], 81.5)

    def test_listing_download_and_path_safety(self):
        sid = self.journal.start(scenario="Тест")["session_id"]
        sessions = self.journal.list_sessions()
        self.assertEqual(sessions[0]["session_id"], sid)
        self.assertTrue(sessions[0]["recording"])
        self.journal.stop()

        self.assertTrue(self.journal.session_file(sid, "events.csv").is_file())
        for bad_id, bad_name in (("../etc", "events.csv"), (sid, "../../secret"), (sid, "other.csv")):
            with self.assertRaises(FileNotFoundError):
                self.journal.session_file(bad_id, bad_name)

        with zipfile.ZipFile(io.BytesIO(self.journal.session_archive(sid))) as zf:
            self.assertEqual(
                sorted(zf.namelist()),
                sorted(f"{sid}/{n}" for n in ("telemetry.csv", "events.csv", "latency.csv", "vision.csv", "session.json")),
            )
        with self.assertRaises(FileNotFoundError):
            self.journal.session_archive("20000101T000000Z")


class TestLatencyMonitor(unittest.TestCase):
    def report(self, samples, client_id="pc-1"):
        return {"type": "latency_report", "client_id": client_id, "device": "ПК інструктора", "view": "pfd",
                "rtt_ms": 4.0, "rtt_min_ms": 2.0, "hz_payload": 30.0, "hz_fresh": 29.5, "samples": samples}

    def test_components_and_summary(self):
        mon = LatencyMonitor()
        base = 1000.0
        samples = [[base + i, base + i + 0.008, base + i + 0.010, base + i + 0.022] for i in range(20)]
        self.assertEqual(mon.add_report(self.report(samples)), 20)
        client = mon.summary()["clients"][0]
        self.assertAlmostEqual(client["e2e_ms"]["mean"], 22.0, places=1)
        self.assertAlmostEqual(client["server_ms"]["p95"], 8.0, places=1)
        self.assertAlmostEqual(client["network_ms"]["max"], 2.0, places=1)
        self.assertAlmostEqual(client["render_ms"]["p50"], 12.0, places=1)
        self.assertEqual(client["sync_uncertainty_ms"], 1.0)

    def test_invalid_samples_are_rejected_not_counted(self):
        mon = LatencyMonitor()
        bad = [[1.0, 2.0], ["x", 1, 2, 3], [1000.0, 1000.01, 999.0, 1000.02], [1000.0, 1020.0, 1020.0, 1020.0]]
        self.assertEqual(mon.add_report(self.report(bad)), 0)
        self.assertEqual(mon.summary()["clients"][0]["rejected_samples"], 4)
        with self.assertRaises(ValueError):
            mon.add_report({"samples": []})
        with self.assertRaises(ValueError):
            mon.add_report(self.report([[1, 1, 1, 1]] * 601))

    def test_ingest_counts_each_frame_once(self):
        mon = LatencyMonitor()
        mon.record_ingest(10.0, 10.003)
        mon.record_ingest(10.0, 10.250)  # heartbeat resend of the same frame
        mon.record_ingest(10.02, 10.024)
        stats = mon.summary()["ingest_ms"]
        self.assertEqual(stats["n"], 2)
        self.assertAlmostEqual(stats["max"], 4.0, places=1)

    def test_describe_percentiles(self):
        stats = describe([float(v) for v in range(1, 101)])
        self.assertEqual(stats["n"], 100)
        self.assertAlmostEqual(stats["p50"], 50.5)
        self.assertAlmostEqual(stats["p95"], 95.05)
        self.assertIsNone(describe([]))

    def test_samples_reach_journal(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = FlightJournal(Path(tmp))
            mon = LatencyMonitor()
            mon.sample_listeners.append(journal.on_latency_samples)
            sid = journal.start()["session_id"]
            now = time.time()
            mon.add_report(self.report([[now + 0.1, now + 0.108, now + 0.110, now + 0.125]]))
            summary = journal.stop()
            rows = read_csv(Path(tmp) / sid / "latency.csv")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["e2e_ms"], "25.0")
            self.assertEqual(rows[0]["device"], "ПК інструктора")
            self.assertEqual(summary["latency_e2e_ms"]["ПК інструктора [pfd]"]["n"], 1)


class TestJournalApi(unittest.TestCase):
    def test_start_stop_list_download_over_http(self):
        from fastapi.testclient import TestClient
        import main

        with tempfile.TemporaryDirectory() as tmp:
            original_root, original_token = main.journal.root, main.settings.INSTRUCTOR_TOKEN
            main.journal.root = Path(tmp)
            main.settings.INSTRUCTOR_TOKEN = "s3cret"
            try:
                # No lifespan: the endpoints under test do not need the upstream stream tasks.
                self._exercise(TestClient(main.app), time)

            finally:
                main.journal.close()
                main.journal.root = original_root
                main.settings.INSTRUCTOR_TOKEN = original_token

    def _exercise(self, client, time):
        self.assertEqual(client.post("/api/journal/start").status_code, 401)
        auth = {"X-Instructor-Token": "s3cret"}
        res = client.post("/api/journal/start", json={"student": "К-1", "scenario": "Коло"}, headers=auth)
        self.assertEqual(res.status_code, 200, res.text)
        sid = res.json()["session_id"]
        self.assertEqual(client.post("/api/journal/start", headers=auth).status_code, 409)
        self.assertTrue(client.get("/api/journal/status").json()["recording"])

        self.assertEqual(client.post("/api/journal/stop", headers=auth).status_code, 200)
        self.assertEqual(client.post("/api/journal/stop", headers=auth).status_code, 409)

        listed = client.get("/api/journal/sessions").json()["sessions"]
        self.assertEqual(listed[0]["session_id"], sid)
        self.assertEqual(listed[0]["scenario"], "Коло")

        csv_res = client.get(f"/api/journal/sessions/{sid}/files/events.csv")
        self.assertEqual(csv_res.status_code, 200)
        self.assertIn("SESSION_START", csv_res.text)
        self.assertEqual(client.get(f"/api/journal/sessions/{sid}/files/x.csv").status_code, 404)
        zip_res = client.get(f"/api/journal/sessions/{sid}/archive")
        self.assertEqual(zip_res.headers["content-type"], "application/zip")

        self.assertEqual(client.delete(f"/api/journal/sessions/{sid}").status_code, 401)
        self.assertEqual(client.delete("/api/journal/sessions/not-a-session", headers=auth).status_code, 404)
        self.assertEqual(client.delete(f"/api/journal/sessions/{sid}", headers=auth).status_code, 200)
        listed = [x["session_id"] for x in client.get("/api/journal/sessions").json()["sessions"]]
        self.assertNotIn(sid, listed)

        self.assertIn("clients", client.get("/api/latency").json())
        self.assertEqual(client.post("/api/latency/reset").status_code, 401)
        self.assertEqual(client.post("/api/latency/reset", headers=auth).status_code, 200)

        import main
        self.assertIn("source_time", main.aggregator.get_unified_payload())
        def send_report() -> None:
            # Only ping/pong is awaited: broadcast frames depend on live upstream services.
            with client.websocket_connect("/ws/telemetry") as ws:
                now = time.time()
                ws.send_json({"type": "latency_report", "client_id": "tab-1", "device": "Планшет 1",
                              "view": "pfd", "rtt_ms": 6.0, "rtt_min_ms": 4.0,
                              "samples": [[now, now + 0.005, now + 0.009, now + 0.020]]})
                ws.send_json({"type": "ping", "t": 1.0})
                while ws.receive_json().get("type") != "pong":
                    pass

        # Latency is measured only while the journal records.
        send_report()
        self.assertEqual(client.get("/api/latency").json()["clients"], [])
        active = client.post("/api/journal/start", headers=auth)
        self.assertEqual(active.status_code, 200)
        # The session being recorded cannot be deleted.
        self.assertEqual(client.delete(f"/api/journal/sessions/{active.json()['session_id']}", headers=auth).status_code, 409)
        send_report()
        self.assertEqual(client.post("/api/journal/stop", headers=auth).status_code, 200)
        clients = client.get("/api/latency").json()["clients"]
        self.assertEqual(clients[0]["device"], "Планшет 1")
        self.assertAlmostEqual(clients[0]["e2e_ms"]["mean"], 20.0, places=1)


if __name__ == "__main__":
    unittest.main()


class TestVisionIngest(unittest.TestCase):
    RESULT = {
        "frame_time": 0.0, "detected": True, "confidence": 0.91, "bbox_norm": [0.3, 0.5, 0.7, 1.0],
        "geometry": {"rows_used": 120, "reference_row": 719, "centerline_x_px": 600.0, "axis_x_px": 640.0,
                     "width_px": 300.0, "centerline_offset_norm": -0.0625, "centerline_tilt_deg": 2.0,
                     "lateral_offset_m": 4.8, "image_width": 1280, "image_height": 720},
        "inference_ms": 14.2, "pipeline_ms": 21.0, "model": "runway-yolo11n-seg.pt", "source": "screen",
        "axis_x_norm": 0.0, "runway_width_m": 36.0,
    }

    def test_disabled_by_default_and_no_field_in_stream(self):
        from fastapi.testclient import TestClient
        import main
        client = TestClient(main.app)
        self.assertFalse(main.settings.VISION_ENABLED)
        self.assertNotIn("vision", main.aggregator.get_unified_payload())
        self.assertEqual(client.post("/api/vision/result", json=dict(self.RESULT, frame_time=time.time())).status_code, 409)

    def test_enabled_ingest_staleness_and_journal(self):
        from fastapi.testclient import TestClient
        import main
        original = (main.settings.VISION_ENABLED, main.settings.VISION_STALE_SEC, main.journal.root)
        with tempfile.TemporaryDirectory() as tmp:
            main.settings.VISION_ENABLED = True
            main.journal.root = Path(tmp)
            try:
                client = TestClient(main.app)
                payload = main.aggregator.get_unified_payload()
                self.assertIn("vision", payload)
                sid = main.journal.start()["session_id"]
                res = client.post("/api/vision/result", json=dict(self.RESULT, frame_time=time.time()))
                self.assertEqual(res.status_code, 200, res.text)
                self.assertEqual(client.post("/api/vision/result", json=dict(self.RESULT, confidence=1.7)).status_code, 422)
                payload = main.aggregator.get_unified_payload()
                self.assertEqual(payload["service_status"]["vision"], "ONLINE")
                self.assertEqual(payload["vision"]["geometry"]["lateral_offset_m"], 4.8)
                main.settings.VISION_STALE_SEC = 0.0
                time.sleep(0.01)
                stale = main.aggregator.get_unified_payload()
                self.assertIsNone(stale["vision"])  # an old result is never shown as current
                summary = main.journal.stop()
                self.assertEqual(summary["vision_rows"], 1)
                rows = read_csv(Path(tmp) / sid / "vision.csv")
                self.assertEqual(rows[0]["lateral_offset_m"], "4.8")
                self.assertEqual(rows[0]["detected"], "1")
            finally:
                main.journal.close()
                main.settings.VISION_ENABLED, main.settings.VISION_STALE_SEC, main.journal.root = original
                main.aggregator.latest_vision = None
