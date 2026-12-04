import fcntl
import json
from pathlib import Path
import signal
import tempfile
import unittest
from unittest.mock import patch

from wheel_light.core.clock import FakeClock
from wheel_light.drivers.motor import MotorTimeout, move_to_absolute
from wheel_light.tests.test_card_lock import EncoderMotor
from wheel_light.tools.card_lock import main


class LockMotorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "state.json"
        self.args = ["--motor-only", "--speed", "10", "--state-file", str(self.path)]

    def read_state(self):
        return json.loads(self.path.read_text())

    def test_separate_executions_alternate_60_degree_movements(self):
        motors = [EncoderMotor(60), EncoderMotor(0), EncoderMotor(60)]
        with patch("wheel_light.tools.lock_motor.LegoMotorDriver", side_effect=motors) as driver, \
                patch("wheel_light.tools.card_lock.open_reader") as reader, \
                self.assertLogs(level="INFO"):
            for state in ("OPEN", "LOCKED", "OPEN"):
                self.assertEqual(main(self.args), 0)
                self.assertEqual(self.read_state()["state"], state)
        self.assertEqual([motor.moves for motor in motors], [[-60], [60], [-60]])
        self.assertEqual([motor.angle for motor in motors], [0, 60, 0])
        self.assertEqual(self.read_state()["locked_deg"], 60)
        self.assertTrue(all(motor.closed for motor in motors))
        self.assertEqual([call.args for call in driver.call_args_list], [("B", 10)] * 3)
        reader.assert_not_called()

    def test_failed_or_interrupted_first_move_retries_same_target(self):
        for error in (MotorTimeout("stalled"), KeyboardInterrupt(), InterruptedError()):
            with self.subTest(error=type(error).__name__):
                self.path.unlink(missing_ok=True)
                first = EncoderMotor(60)

                def interrupted_move(motor, *args, **kwargs):
                    motor.angle = 32
                    raise error

                with patch("wheel_light.tools.lock_motor.LegoMotorDriver", return_value=first), \
                        patch("wheel_light.tools.lock_motor.move_to_absolute", side_effect=interrupted_move), \
                        self.assertLogs(level="INFO"):
                    self.assertEqual(main(self.args), 2 if isinstance(error, MotorTimeout) else 0)
                self.assertTrue(first.closed)
                self.assertEqual(self.read_state()["state"], "LOCKED")
                self.assertEqual(self.read_state()["locked_deg"], 60)
                retry = EncoderMotor(32)
                with patch("wheel_light.tools.lock_motor.LegoMotorDriver", return_value=retry), \
                        self.assertLogs(level="INFO"):
                    self.assertEqual(main(self.args), 0)
                self.assertEqual(retry.moves, [-32])
                self.assertEqual(self.read_state()["state"], "OPEN")

    def test_legacy_saved_origin_is_replaced_by_fixed_lock_angle(self):
        self.path.write_text(json.dumps({"version": 1, "port": "B", "locked_deg": 0, "state": "OPEN"}))
        motors = [EncoderMotor(45), EncoderMotor(60)]
        with patch("wheel_light.tools.lock_motor.LegoMotorDriver", side_effect=motors), \
                self.assertLogs(level="INFO"):
            self.assertEqual(main(self.args), 0)
            self.assertEqual(main(self.args), 0)
        self.assertEqual([motor.moves for motor in motors], [[15], [-60]])
        self.assertEqual(self.read_state()["locked_deg"], 60)

    def test_sigterm_cancels_move_and_preserves_pending_action(self):
        previous = signal.getsignal(signal.SIGTERM)
        motor = EncoderMotor(0)

        def terminate(*args, **kwargs):
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            self.assertTrue(kwargs["stop_event"].is_set())
            raise InterruptedError()

        with patch("wheel_light.tools.lock_motor.LegoMotorDriver", return_value=motor), \
                patch("wheel_light.tools.lock_motor.move_to_absolute", side_effect=terminate), \
                self.assertLogs(level="INFO"):
            self.assertEqual(main(self.args), 0)
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)
        self.assertTrue(motor.closed)
        self.assertEqual(self.read_state()["state"], "LOCKED")

    def test_stalled_motor_stops_after_one_second_without_toggling_state(self):
        motor = EncoderMotor(60)
        clock = FakeClock()

        def timed_move(driver, target, tolerance, timeout, stop_event):
            # Advance simulated time during the real movement monitor's waits.
            with patch.object(stop_event, "wait", side_effect=clock.advance):
                move_to_absolute(driver, target, tolerance, timeout, clock=clock.now, stop_event=stop_event)

        with patch.object(motor, "move_by"), \
                patch("wheel_light.tools.lock_motor.LegoMotorDriver", return_value=motor), \
                patch("wheel_light.tools.lock_motor.move_to_absolute", side_effect=timed_move), \
                self.assertLogs(level="ERROR"):
            self.assertEqual(main(self.args), 2)
        self.assertGreaterEqual(clock.now(), 1.0)
        self.assertLess(clock.now(), 1.03)
        self.assertGreater(motor.stops, 0)
        self.assertTrue(motor.closed)
        self.assertEqual(self.read_state()["state"], "LOCKED")

    def test_invalid_saved_state_prevents_motor_initialization(self):
        for data in ("broken json", json.dumps({"version": 1, "port": "A", "state": "OPEN", "locked_deg": 0})):
            with self.subTest(data=data):
                self.path.write_text(data)
                with patch("wheel_light.tools.lock_motor.LegoMotorDriver") as driver, \
                        self.assertLogs(level="ERROR"):
                    self.assertEqual(main(self.args), 2)
                driver.assert_not_called()

    def test_concurrent_execution_does_not_start_motor(self):
        with self.path.with_name(self.path.name + ".lock").open("a") as guard:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch("wheel_light.tools.lock_motor.LegoMotorDriver") as driver, \
                    self.assertLogs(level="ERROR"):
                self.assertEqual(main(self.args), 2)
            driver.assert_not_called()

    def test_state_save_failure_before_first_move_does_not_move_motor(self):
        motor = EncoderMotor(0)
        with patch("wheel_light.tools.lock_motor.LegoMotorDriver", return_value=motor), \
                patch("wheel_light.tools.lock_motor.save_state", side_effect=OSError("disk full")), \
                self.assertLogs(level="ERROR"):
            self.assertEqual(main(self.args), 2)
        self.assertEqual(motor.moves, [])
        self.assertTrue(motor.closed)


if __name__ == "__main__":
    unittest.main()
