"""API smoke tests for web/server.py using embedded FastAPI/uvicorn over localhost."""

import json
import sys
import time
import unittest
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from web.bridge import DashboardBridge
from web.server import start_embedded_server, stop_embedded_server


class TestApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bridge = DashboardBridge(enable_terminal=False)
        cls.handle, cls.base_url, _ = start_embedded_server(cls.bridge, port=0)

    @classmethod
    def tearDownClass(cls):
        stop_embedded_server(cls.handle)

    def _get(self, path: str) -> dict:
        with urllib.request.urlopen(f"{self.base_url}{path}", timeout=4) as resp:
            self.assertEqual(resp.status, 200)
            return json.loads(resp.read().decode("utf-8"))

    def _post(self, path: str, payload: dict) -> dict:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=4) as resp:
            self.assertEqual(resp.status, 200)
            return json.loads(resp.read().decode("utf-8"))

    def test_health(self):
        data = self._get("/api/health")
        self.assertTrue(data["ok"])

    def test_state_shape(self):
        data = self._get("/api/state")
        for key in ("run_state", "status", "logs", "queue", "platform", "analytics"):
            self.assertIn(key, data)

    def test_settings_round_trip(self):
        data = self._get("/api/settings")
        for key in (
            "quiz.min_pass_grade",
            "quiz.dashboard_url",
            "os.chrome_window_wait_seconds",
            "os.ocr_read_timeout_seconds",
        ):
            self.assertIn(key, data["settings"])

    def test_tunnel_opt_in_toggle(self):
        res = self._post("/api/tunnel", {"enable": False})
        self.assertTrue(res["ok"])
        self.assertFalse(res["enabled"])
        self.assertIsNone(res["tunnel_url"])

    def test_live_frame_and_demo_run_and_pause(self):
        self.bridge.set_live_frame(b"FAKEJPEGDATA", label="smoke", force=True)
        with urllib.request.urlopen(f"{self.base_url}/api/live-frame", timeout=4) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.read(), b"FAKEJPEGDATA")

        started = self._post("/api/run", {"engine": "demo", "course_code": "TEST", "modules": "1", "mode": 1})
        self.assertEqual(started["status"], "started")

        paused = self._post("/api/pause", {"paused": True})
        self.assertTrue(paused["paused"])
        self._post("/api/pause", {"paused": False})
        self._post("/api/stop", {})
        time.sleep(0.2)


if __name__ == "__main__":
    unittest.main()
