"""API smoke tests for web/server.py using embedded FastAPI/uvicorn over localhost."""

import json
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from web.bridge import DashboardBridge
from web.server import _edit_yaml_lines, _parse_subject_spec, start_embedded_server, stop_embedded_server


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

    def _wait_idle(self, timeout: float = 5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self._get("/api/health").get("running"):
                return
            time.sleep(0.1)

    def test_live_frame_and_demo_run_and_pause(self):
        self._wait_idle()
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
        self._wait_idle()

    def test_n06_telegram_alert_preserves_caller_stop_event(self):
        import threading
        from unittest.mock import patch
        from web.tunnel import send_telegram_start_alert

        already_stopped = threading.Event()
        already_stopped.set()
        with patch("web.tunnel._load_telegram_config", return_value=("tok", "")), \
             patch("web.tunnel._discover_telegram_chat_id", return_value=""):
            ok, thread = send_telegram_start_alert("hi", already_stopped)
        self.assertFalse(ok)
        self.assertIsNone(thread)
        self.assertTrue(already_stopped.is_set())

    def test_n08_bind_localhost_port_falls_back_on_busy_port(self):
        import socket
        from web.server import _bind_localhost_port

        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy_port = blocker.getsockname()[1]
        try:
            sock, actual_port = _bind_localhost_port(busy_port)
            try:
                self.assertGreater(actual_port, busy_port)
                self.assertLessEqual(actual_port, busy_port + 15)
            finally:
                sock.close()
        finally:
            blocker.close()

    def test_subject_spec_parsing_and_comment_preserving_yaml_save(self):
        courses, modmap = _parse_subject_spec(
            {"course_modules": {"csit120": [4, 5], "CSE433": "1,2,3,4,5"}}
        )
        self.assertEqual(courses, ["CSIT120", "CSE433"])
        self.assertEqual(modmap, {"CSIT120": [4, 5], "CSE433": [1, 2, 3, 4, 5]})

        courses, modmap = _parse_subject_spec({"courses": "CSIT120:4,5;CSE433:1,2,3,4,5"})
        self.assertEqual(courses, ["CSIT120", "CSE433"])
        self.assertEqual(modmap["CSIT120"], [4, 5])
        self.assertEqual(modmap["CSE433"], [1, 2, 3, 4, 5])

        courses, modmap = _parse_subject_spec({"course_code": "csit127", "modules": "2,3"})
        self.assertEqual(courses, ["CSIT127"])
        self.assertEqual(modmap, {"CSIT127": [2, 3]})

        courses, modmap = _parse_subject_spec({"courses": ["CSIT120", "CSE433"], "modules": "1,2"})
        self.assertEqual(modmap, {"CSIT120": [1, 2], "CSE433": [1, 2]})

        with tempfile.TemporaryDirectory() as td:
            yml = Path(td) / "settings.yaml"
            yml.write_text("# keep comment\nos:\n  ocr_read_timeout_seconds: 60.0\n", encoding="utf-8")
            _edit_yaml_lines(yml, {"os.ocr_read_timeout_seconds": 45.0})
            saved = yml.read_text(encoding="utf-8")
            self.assertIn("# keep comment", saved)
            self.assertIn("ocr_read_timeout_seconds: 45", saved)

    def test_multisubject_api_validation_and_demo_run(self):
        self._wait_idle()
        # Missing modules in explicit multi-subject request -> HTTP 400 naming missing subject
        bad_payload = json.dumps(
            {
                "engine": "demo",
                "courses": ["CSIT120", "CSE433"],
                "course_modules": {"CSIT120": [4, 5]},
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/api/run",
            data=bad_payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=4)
        self.assertEqual(ctx.exception.code, 400)
        err_body = ctx.exception.read().decode("utf-8")
        self.assertIn("No modules given for: CSE433", err_body)

        started = self._post(
            "/api/run",
            {
                "engine": "demo",
                "course_modules": {"CSIT120": [4, 5], "CSE433": [1, 2, 3, 4, 5]},
                "mode": 1,
            },
        )
        self.assertEqual(started["status"], "started")
        self.assertEqual(started["course"], "CSIT120+CSE433")
        self.assertEqual(started["courses"], ["CSIT120", "CSE433"])
        self.assertEqual(started["course_modules"]["CSIT120"], [4, 5])
        self.assertEqual(started["course_modules"]["CSE433"], [1, 2, 3, 4, 5])
        state = self._get("/api/state")
        self.assertTrue(any("Batch plan (2 subjects)" in str(item) for item in state["logs"]))
        self._post("/api/stop", {})
        self._wait_idle()

        # Table 5.2 legacy single-subject API check
        legacy = self._post(
            "/api/run",
            {"engine": "demo", "course_code": "csit127", "modules": "5", "mode": 1},
        )
        self.assertEqual(legacy["course"], "CSIT127")
        self.assertEqual(legacy["course_modules"], {"CSIT127": [5]})
        self._post("/api/stop", {})
        self._wait_idle()

    def test_permanent_named_tunnel_and_static_token_support(self):
        import io
        from unittest.mock import MagicMock, patch
        import web.tunnel as tunnel

        with patch.dict(
            "os.environ",
            {
                "QUIZ_DASHBOARD_TOKEN": "fixed_secret_tok_123",
                "QUIZ_CLOUDFLARE_TUNNEL_TOKEN": "cf_connector_tok_abc",
                "QUIZ_CLOUDFLARE_PUBLIC_URL": "quiz.example.com",
            },
            clear=False,
        ):
            b1 = DashboardBridge(enable_terminal=False)
            b2 = DashboardBridge(enable_terminal=False)
            self.assertEqual(b1._access_token, "fixed_secret_tok_123")
            self.assertEqual(b2._access_token, "fixed_secret_tok_123")

            fake_proc = MagicMock()
            fake_proc.poll.return_value = None
            fake_proc.stdout = io.StringIO(
                "2026-12-06T08:00:00Z INF Registered tunnel connection connIndex=0\n"
            )
            popen_calls = []

            def fake_popen(cmd, **kwargs):
                popen_calls.append((cmd, kwargs.get("env") or {}))
                return fake_proc

            with patch("web.tunnel._find_cloudflared_exe", return_value="cloudflared.exe"), \
                 patch("web.tunnel.subprocess.Popen", side_effect=fake_popen):
                _, _, perm_url = tunnel.launch_quick_tunnel(8765, b1._access_token, timeout=2.0)

            self.assertEqual(perm_url, "https://quiz.example.com/?token=fixed_secret_tok_123")
            self.assertEqual(popen_calls[0][0], ["cloudflared.exe", "tunnel", "--no-autoupdate", "run"])
            self.assertEqual(popen_calls[0][1].get("TUNNEL_TOKEN"), "cf_connector_tok_abc")

            # Secondary port falls back cleanly to Quick Tunnel instead of stealing 8765
            quick_proc = MagicMock()
            quick_proc.poll.return_value = None
            quick_proc.stdout = io.StringIO("https://fallback-quick.trycloudflare.com\n")
            with patch("web.tunnel._find_cloudflared_exe", return_value="cloudflared.exe"), \
                 patch("web.tunnel.subprocess.Popen", return_value=quick_proc) as mp:
                _, _, q_url = tunnel.launch_quick_tunnel(8766, b1._access_token, timeout=2.0)
            self.assertEqual(q_url, "https://fallback-quick.trycloudflare.com/?token=fixed_secret_tok_123")
            self.assertIn("--url", mp.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
