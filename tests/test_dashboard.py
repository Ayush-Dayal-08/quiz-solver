"""Cross-platform tests for the unified DashboardBridge."""

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from web.bridge import DashboardBridge


class TestBridge(unittest.TestCase):
    def test_state_and_pause(self):
        bridge = DashboardBridge()
        bridge.begin_run("CSIT120", "Sequential")
        bridge.set_status("SOLVING", "▶")
        bridge.set_quiz("1.1.1", 1, 4)
        bridge.log_info("hello")
        state = bridge.to_state_dict()
        self.assertEqual(state["course_code"], "CSIT120")
        self.assertEqual(state["current_quiz"], "1.1.1")
        self.assertIn("hello", state["logs"][-1])

        bridge.set_paused(True)
        self.assertTrue(bridge.is_paused())
        bridge.set_paused(False)
        self.assertFalse(bridge.is_paused())

    def test_queue_tracking(self):
        bridge = DashboardBridge()
        bridge.set_queue([{"item_type": "quiz", "quiz_number": "1.1.1", "text": "Q"}], current_index=0)
        bridge.mark_queue_item(0, "done")
        state = bridge.to_state_dict()
        self.assertEqual(state["queue"][0]["state"], "done")
        self.assertEqual(len(state["timeline"]), 1)


if __name__ == "__main__":
    unittest.main()
