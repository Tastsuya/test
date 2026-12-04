import json
import signal
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from wheel_light.tests.test_wheel import EncoderMotor
from wheel_light.tools.wheel_turn import load_state, main


class WheelTurnTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state_path = Path(directory.name) / "wheel_turn_state.json"
        state_patch = patch("wheel_light.tools.wheel_turn.DEFAULT_STATE_FILE", self.state_path)
        state_patch.start()
        self.addCleanup(state_patch.stop)

    def test_direct_file_execution_from_another_directory(self):
        script = Path(__file__).resolve().parents[1] / "tools" / "wheel_turn.py"
        with tempfile.TemporaryDirectory() as cwd:
            result = subprocess.run([sys.executable, str(script), "--help"], cwd=cwd,
                                    capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--check-power", result.stdout)

    def test_power_check_does_not_initialize_motor_or_wheel(self):
        with patch("wheel_light.tools.card_lock.check_power") as check, \
                patch("wheel_light.tools.wheel_turn.LegoMotorDriver") as motor_cls, \
                patch("wheel_light.tools.wheel_turn.WheelController") as wheel_cls:
            self.assertEqual(main(["--check-power"]), 0)
            check.assert_called_once_with()
            motor_cls.assert_not_called()
            wheel_cls.assert_not_called()

    def test_one_quarter_turn_from_current_encoder_position_without_return(self):
        motor = EncoderMotor(step=360)
        motor.position = motor.target = 123.0
        with patch("wheel_light.tools.wheel_turn.LegoMotorDriver", return_value=motor) as motor_cls, \
                patch.object(motor, "close", create=True) as close, \
                self.assertLogs("wheel_light.tools.wheel_turn", level="INFO") as logs:
            self.assertEqual(main(["--once"]), 0)
        motor_cls.assert_called_once_with("A", 5, power_limit=1.0)
        self.assertEqual(motor.moves, [213.0])
        self.assertEqual(motor.position, 213.0)
        self.assertGreater(motor.stops, 0)
        self.assertEqual(motor.releases, 1)
        self.assertTrue(close.called)
        self.assertIn("片道回転完了", "\n".join(logs.output))

    def test_separate_runs_alternate_90_degrees_and_exit(self):
        motor = EncoderMotor(step=360)
        motor.position = motor.target = 123.0
        with patch("wheel_light.tools.wheel_turn.LegoMotorDriver", return_value=motor), \
                patch.object(motor, "close", create=True), \
                self.assertLogs("wheel_light.tools.wheel_turn", level="INFO"):
            for position in (213.0, 123.0, 213.0):
                self.assertEqual(main([]), 0)
                self.assertEqual(motor.position, position)
        self.assertEqual(motor.moves, [213.0, 123.0, 213.0])

    def test_old_180_degree_state_starts_full_90_degree_leg_in_saved_direction(self):
        for old_target, endpoint in ((180.0, 213.0), (0.0, 33.0)):
            with self.subTest(old_target=old_target):
                self.state_path.write_text(json.dumps({
                    "version": 2, "port": "A", "gear_ratio": 1.0, "turn_deg": 180.0,
                    "position_deg": 70.0, "target_deg": old_target,
                }))
                motor = EncoderMotor(step=360)
                motor.position = motor.target = 123.0
                with patch("wheel_light.tools.wheel_turn.LegoMotorDriver", return_value=motor), \
                        patch.object(motor, "close", create=True), \
                        self.assertLogs("wheel_light.tools.wheel_turn", level="INFO"):
                    self.assertEqual(main([]), 0)
                    self.assertEqual(motor.position, endpoint)
                    self.assertEqual(main([]), 0)
                self.assertEqual(motor.moves, [endpoint, 123.0])
                state = json.loads(self.state_path.read_text())
                self.assertEqual(state["version"], 2)
                self.assertEqual(state["turn_deg"], 90.0)

    def test_legacy_90_degree_state_preserves_unfinished_leg(self):
        self.state_path.write_text(json.dumps({
            "version": 1, "port": "A", "gear_ratio": 1.0,
            "position_deg": 70.0, "target_deg": 90.0,
        }))
        state = load_state(self.state_path, "A", 1.0)
        self.assertEqual(state["version"], 2)
        self.assertEqual(state["turn_deg"], 90.0)
        self.assertEqual((state["position_deg"], state["target_deg"]), (70.0, 90.0))

    def test_ctrl_c_during_rotation_closes_resources_without_return(self):
        previous = signal.getsignal(signal.SIGTERM)
        with patch("wheel_light.tools.wheel_turn.LegoMotorDriver") as motor_cls, \
                patch("wheel_light.tools.wheel_turn.WheelController") as wheel_cls, \
                self.assertLogs("wheel_light.tools.wheel_turn", level="INFO"):
            wheel = wheel_cls.return_value
            wheel.position_deg = 30.0
            wheel.wait_until_idle.side_effect = KeyboardInterrupt()
            self.assertEqual(main([]), 0)
            wheel.move_to_position.assert_called_once_with(90.0)
            wheel.close.assert_called_once()
            wheel.return_to_base.assert_not_called()
            motor_cls.return_value.close.assert_called_once()
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)
        state = json.loads(self.state_path.read_text())
        self.assertEqual((state["position_deg"], state["target_deg"]), (30.0, 90.0))
        motor = EncoderMotor(step=360)
        motor.position = motor.target = 30.0
        with patch("wheel_light.tools.wheel_turn.LegoMotorDriver", return_value=motor), \
                patch.object(motor, "close", create=True), \
                self.assertLogs("wheel_light.tools.wheel_turn", level="INFO"):
            self.assertEqual(main([]), 0)
        self.assertEqual(motor.moves, [90.0])

    def test_motor_error_is_reported_and_resources_are_closed(self):
        with patch("wheel_light.tools.wheel_turn.LegoMotorDriver") as motor_cls, \
                patch("wheel_light.tools.wheel_turn.WheelController") as wheel_cls, \
                self.assertLogs("wheel_light.tools.wheel_turn", level="ERROR"):
            wheel = wheel_cls.return_value
            wheel.position_deg = 0.0
            wheel.wait_until_idle.return_value = True
            wheel.error = "motor stalled"
            self.assertEqual(main([]), 2)
            wheel.move_to_position.assert_called_once_with(90.0)
            wheel.close.assert_called_once()
            motor_cls.return_value.close.assert_called_once()
        self.assertEqual(json.loads(self.state_path.read_text())["target_deg"], 90.0)

    def test_sigterm_stops_waiting_and_restores_handler(self):
        previous = signal.getsignal(signal.SIGTERM)
        with patch("wheel_light.tools.wheel_turn.LegoMotorDriver") as motor_cls, \
                patch("wheel_light.tools.wheel_turn.WheelController") as wheel_cls, \
                self.assertLogs("wheel_light.tools.wheel_turn", level="INFO"):
            wheel = wheel_cls.return_value
            wheel.position_deg = 0.0

            def interrupt(_):
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
                return False

            wheel.wait_until_idle.side_effect = interrupt
            self.assertEqual(main([]), 0)
            wheel.wait_until_idle.assert_called_once()
            wheel.close.assert_called_once()
            motor_cls.return_value.close.assert_called_once()
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)

    def test_invalid_saved_state_prevents_motor_initialization(self):
        self.state_path.write_text('{"position_deg": 90}')
        with patch("wheel_light.tools.wheel_turn.LegoMotorDriver") as motor_cls, \
                self.assertLogs("wheel_light.tools.wheel_turn", level="ERROR"):
            self.assertEqual(main([]), 2)
            motor_cls.assert_not_called()

    def test_invalid_speed_is_rejected_before_hardware_initialization(self):
        with patch("wheel_light.tools.wheel_turn.LegoMotorDriver") as motor_cls, \
                patch("sys.stderr"):
            for speed in ("0", "-1", "101", "nan", "inf"):
                with self.subTest(speed=speed), self.assertRaises(SystemExit) as raised:
                    main(["--speed", speed])
                self.assertEqual(raised.exception.code, 2)
            motor_cls.assert_not_called()


if __name__ == "__main__":
    unittest.main()
