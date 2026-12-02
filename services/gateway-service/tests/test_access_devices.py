"""
Instructor page password (INSTRUCTOR_PASSWORD), connected-device list and student nicknames.
"""

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fastapi.testclient import TestClient

import auth
import main


class TestSessionCookie(unittest.TestCase):
    def test_valid_until_expiry_and_bound_to_password(self):
        cookie = auth.make_session("secret", 60, now=1000)
        self.assertTrue(auth.session_valid(cookie, "secret", now=1059))
        self.assertFalse(auth.session_valid(cookie, "secret", now=1061))
        self.assertFalse(auth.session_valid(cookie, "changed", now=1000))

    def test_tampered_or_malformed_cookie_rejected(self):
        expires, sig = auth.make_session("secret", 60, now=1000).split(".")
        self.assertFalse(auth.session_valid(f"{int(expires) + 999}.{sig}", "secret", now=1000))
        for bad in ("", "abc", "123.", ".sig", None):
            self.assertFalse(auth.session_valid(bad, "secret", now=1000))

    def test_safe_next_blocks_open_redirect(self):
        self.assertEqual(auth.safe_next("/?view=all#journal"), "/?view=all#journal")
        for bad in ("https://evil.example", "//evil.example", "/\\evil", "", None):
            self.assertEqual(auth.safe_next(bad), "/")


class TestInstructorAccess(unittest.TestCase):
    def setUp(self):
        self._saved = (main.settings.INSTRUCTOR_PASSWORD, main.settings.INSTRUCTOR_TOKEN)
        main.settings.INSTRUCTOR_PASSWORD = "secret"
        main.settings.INSTRUCTOR_TOKEN = ""
        self.client = TestClient(main.app)

    def tearDown(self):
        main.settings.INSTRUCTOR_PASSWORD, main.settings.INSTRUCTOR_TOKEN = self._saved

    def test_instructor_page_redirects_to_login(self):
        for path in ("/", "/index.html", "/?view=journal", "/?view=devices"):
            res = self.client.get(path, follow_redirects=False)
            self.assertEqual(res.status_code, 303, path)
            self.assertTrue(res.headers["location"].startswith("/login.html?next="), path)

    def test_tablet_student_and_charts_pages_stay_open(self):
        for path in ("/?view=pfd", "/index.html?view=copilot&device=T1", "/?view=all&embed=1", "/student", "/charts", "/login.html"):
            self.assertEqual(self.client.get(path, follow_redirects=False).status_code, 200, path)

    def test_login_grants_page_and_instructor_endpoints(self):
        self.assertEqual(self.client.get("/api/clients").status_code, 401)
        self.assertFalse(self.client.get("/api/auth/session").json()["instructor"])
        self.assertEqual(self.client.post("/api/auth/login", json={"password": "wrong"}).status_code, 401)

        res = self.client.post("/api/auth/login", json={"password": "secret"})
        self.assertEqual(res.status_code, 200)
        self.assertIn("httponly", res.headers["set-cookie"].lower())
        self.assertTrue(self.client.get("/api/auth/session").json()["instructor"])
        self.assertEqual(self.client.get("/", follow_redirects=False).status_code, 200)
        self.assertEqual(self.client.get("/api/clients").status_code, 200)

    def test_instructor_screens_are_marked_in_the_device_list(self):
        def roles():
            return sorted(c["instructor"] for c in self.client.get("/api/clients").json()["clients"])

        with self.client.websocket_connect("/ws/telemetry"):
            self.client.post("/api/auth/login", json={"password": "secret"})
            with self.client.websocket_connect("/ws/telemetry"):  # now with the session cookie
                deadline = time.time() + 2.0
                while roles() != [False, True] and time.time() < deadline:
                    time.sleep(0.02)
                self.assertEqual(roles(), [False, True])

    def test_token_still_authorizes_scripts(self):
        main.settings.INSTRUCTOR_TOKEN = "tok"
        self.assertEqual(self.client.get("/api/clients", headers={"X-Instructor-Token": "tok"}).status_code, 200)
        self.assertEqual(self.client.get("/api/clients", headers={"X-Instructor-Token": "bad"}).status_code, 401)

    def test_nothing_configured_keeps_development_open(self):
        main.settings.INSTRUCTOR_PASSWORD = ""
        self.assertEqual(self.client.get("/", follow_redirects=False).status_code, 200)
        self.assertEqual(self.client.get("/api/clients").status_code, 200)


class TestDeviceList(unittest.TestCase):
    def setUp(self):
        self._saved = (main.settings.INSTRUCTOR_PASSWORD, main.settings.INSTRUCTOR_TOKEN)
        main.settings.INSTRUCTOR_PASSWORD = ""
        main.settings.INSTRUCTOR_TOKEN = ""
        self.client = TestClient(main.app)

    def tearDown(self):
        main.settings.INSTRUCTOR_PASSWORD, main.settings.INSTRUCTOR_TOKEN = self._saved

    def _wait_for(self, predicate):
        deadline = time.time() + 2.0
        while time.time() < deadline:
            clients = self.client.get("/api/clients").json()["clients"]
            if predicate(clients):
                return clients
            time.sleep(0.02)
        self.fail(f"device list never matched: {clients}")

    def test_hello_registers_and_renames_a_screen(self):
        with self.client.websocket_connect("/ws/telemetry") as ws:
            ws.send_json({"type": "hello", "client_id": "c1", "machine_id": "m1", "view": "student", "nickname": "  Іван\u0007 "})
            clients = self._wait_for(lambda cs: any(c["client_id"] == "c1" for c in cs))
            me = next(c for c in clients if c["client_id"] == "c1")
            self.assertEqual((me["nickname"], me["view"], me["machine_id"]), ("Іван", "student", "m1"))

            ws.send_json({"type": "hello", "client_id": "c1", "view": "student", "nickname": "x" * 200})
            clients = self._wait_for(lambda cs: any(c["nickname"] == "x" * 64 for c in cs))

            # The latency report carries the same name as "device"; an empty one clears it.
            ws.send_json({"type": "latency_report", "client_id": "c1", "view": "charts", "device": "", "samples": []})
            self._wait_for(lambda cs: any(c["client_id"] == "c1" and c["view"] == "charts" and c["nickname"] == "" for c in cs))
        self._wait_for(lambda cs: not any(c["client_id"] == "c1" for c in cs))


if __name__ == "__main__":
    unittest.main()
