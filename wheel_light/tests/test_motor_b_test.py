import signal
import unittest
from unittest.mock import patch

from wheel_light.drivers.motor import MotorTimeout
from wheel_light.tools.motor_b_test import main


class MotorBTestTests(unittest.TestCase):
    def test_only_b_moves_three_round_trips_across_encoder_wrap(self):
        with patch("wheel_light.tools.motor_b_test.LegoMotorDriver") as motor_cls, \
                patch("wheel_light.tools.motor_b_test.move_to_absolute") as move:
            motor = motor_cls.return_value
            motor.input_voltage.return_value = 8.0
            motor.absolute_deg.return_value = 170.0
            self.assertEqual(main(["--pause", "0"]), 0)
            motor_cls.assert_called_once_with("B", 10)
            self.assertEqual([call.args[1] for call in move.call_args_list], [-145.0, 170.0] * 3)
            for call in move.call_args_list:
                self.assertIs(call.args[0], motor)
                self.assertEqual(call.kwargs["timeout"], 10.0)
            motor.close.assert_called_once()

    def test_reverse_returns_to_start(self):
        with patch("wheel_light.tools.motor_b_test.LegoMotorDriver") as motor_cls, \
                patch("wheel_light.tools.motor_b_test.move_to_absolute") as move:
            motor_cls.return_value.input_voltage.return_value = 8.0
            motor_cls.return_value.absolute_deg.return_value = -170.0
            self.assertEqual(main(["--cycles", "1", "--pause", "0", "--reverse"]), 0)
            self.assertEqual([call.args[1] for call in move.call_args_list], [145.0, -170.0])

    def test_failed_or_interrupted_outbound_move_does_not_command_return(self):
        for error, code in ((MotorTimeout("stalled"), 2), (KeyboardInterrupt(), 0)):
            with self.subTest(error=type(error).__name__), \
                    patch("wheel_light.tools.motor_b_test.LegoMotorDriver") as motor_cls, \
                    patch("wheel_light.tools.motor_b_test.move_to_absolute", side_effect=error) as move:
                motor_cls.return_value.input_voltage.return_value = 8.0
                motor_cls.return_value.absolute_deg.return_value = 0.0
                self.assertEqual(main(["--pause", "0"]), code)
                move.assert_called_once()
                motor_cls.return_value.close.assert_called_once()

    def test_sigterm_during_move_cancels_before_return_and_restores_handler(self):
        previous = signal.getsignal(signal.SIGTERM)

        def terminate(*args, **kwargs):
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            self.assertTrue(kwargs["stop_event"].is_set())
            raise InterruptedError()

        with patch("wheel_light.tools.motor_b_test.LegoMotorDriver") as motor_cls, \
                patch("wheel_light.tools.motor_b_test.move_to_absolute", side_effect=terminate) as move:
            motor_cls.return_value.input_voltage.return_value = 8.0
            motor_cls.return_value.absolute_deg.return_value = 0.0
            self.assertEqual(main(["--cycles", "0", "--pause", "0"]), 0)
            move.assert_called_once()
            motor_cls.return_value.close.assert_called_once()
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)

    def test_power_check_never_commands_movement(self):
        with patch("wheel_light.tools.motor_b_test.LegoMotorDriver") as motor_cls, \
                patch("wheel_light.tools.motor_b_test.move_to_absolute") as move:
            motor = motor_cls.return_value
            motor.input_voltage.return_value = 8.0
            motor.absolute_deg.return_value = 140.0
            self.assertEqual(main(["--check-power"]), 0)
            motor_cls.assert_called_once_with("B", 10)
            move.assert_not_called()
            motor.close.assert_called_once()

    def test_invalid_supply_prevents_movement(self):
        for voltage in (0.0, 5.0, 7.1, 9.0, float("nan")):
            with self.subTest(voltage=voltage), \
                    patch("wheel_light.tools.motor_b_test.LegoMotorDriver") as motor_cls, \
                    patch("wheel_light.tools.motor_b_test.move_to_absolute") as move, \
                    self.assertLogs(level="ERROR"):
                motor = motor_cls.return_value
                motor.input_voltage.return_value = voltage
                motor.absolute_deg.return_value = 140.0
                self.assertEqual(main([]), 2)
                move.assert_not_called()
                motor.close.assert_called_once()

    def test_voltage_read_timeout_prevents_movement_and_closes_motor(self):
        with patch("wheel_light.tools.motor_b_test.LegoMotorDriver") as motor_cls, \
                patch("wheel_light.tools.motor_b_test.move_to_absolute") as move, \
                self.assertLogs(level="ERROR"):
            motor_cls.return_value.input_voltage.side_effect = RuntimeError("VIN timeout")
            self.assertEqual(main([]), 2)
            move.assert_not_called()
            motor_cls.return_value.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
