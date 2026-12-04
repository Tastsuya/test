import unittest
from unittest.mock import patch

from wheel_light.tools.motor_steps import main


class MotorStepTests(unittest.TestCase):
    def test_steps_cover_one_turn_then_reverse_without_leaving_range(self):
        with patch("wheel_light.tools.motor_steps.LegoMotorDriver") as motor_cls, \
                patch("wheel_light.tools.motor_steps.WheelController") as wheel_cls, \
                self.assertLogs("wheel_light.tools.motor_steps", level="INFO"):
            wheel = wheel_cls.return_value
            wheel.error = None
            wheel.position_deg = 0.0
            wheel.wait_until_idle.return_value = True
            self.assertEqual(main(["--steps", "48", "--pause", "0"]), 0)
            targets = [call.args[0] for call in wheel.move_to_position.call_args_list]
            self.assertEqual(targets, list(range(15, 361, 15)) + list(range(345, -1, -15)))
            motor_cls.assert_called_once_with("A", 10)
            wheel.close.assert_called_once()
            motor_cls.return_value.close.assert_called_once()

    def test_motor_error_stops_further_steps(self):
        with patch("wheel_light.tools.motor_steps.LegoMotorDriver"), \
                patch("wheel_light.tools.motor_steps.WheelController") as wheel_cls, \
                self.assertLogs("wheel_light.tools.motor_steps", level="ERROR"):
            wheel = wheel_cls.return_value
            wheel.error = "motor stalled"
            wheel.wait_until_idle.return_value = True
            self.assertEqual(main(["--pause", "0"]), 2)
            wheel.move_to_position.assert_called_once_with(15)
            wheel.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
