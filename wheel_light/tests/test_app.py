import unittest
from unittest.mock import patch

from wheel_light.app import main


class AppTests(unittest.TestCase):
    def test_drowsy_mode_uses_shared_runtime_with_motor_enabled(self):
        with patch("wheel_light.runtime.main", return_value=0) as run:
            self.assertEqual(main(["--mode", "drowsy", "--wheel-position", "360", "--details"]), 0)
            run.assert_called_once_with(["--wheel-position", "360", "--details"], motor_default=True)

    def test_full_mode_retains_full_system_entry(self):
        with patch("wheel_light.app._full_main", return_value=0) as run:
            self.assertEqual(main(["--mode", "full", "--sim"]), 0)
            run.assert_called_once_with(["--sim"])

    def test_drowsy_profile_uses_30_degree_round_trips(self):
        from wheel_light.core.config import load_config
        from pathlib import Path
        config = load_config(Path(__file__).resolve().parents[1] / "config.ini")
        self.assertEqual(config.raw.getfloat("wheel", "alert_swing_deg"), 30)
        self.assertEqual(config.raw.getfloat("wheel", "alert_step_deg"), 30)
        self.assertEqual(config.raw.getfloat("wheel", "alert_step_pause_s"), 1)
        self.assertEqual(config.raw.getfloat("wheel", "speed"), 10)
        self.assertEqual(config.raw.getfloat("drowsy", "closed_s"), 3)
        self.assertEqual(config.raw.getfloat("wake", "open_s"), 2)
        self.assertEqual(config.raw.getint("rfid", "rst_pin"), 29)


if __name__ == "__main__":
    unittest.main()
