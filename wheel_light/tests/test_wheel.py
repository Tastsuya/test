import queue
import threading
import time
import unittest
from unittest.mock import Mock, patch

from wheel_light.drivers.motor import LegoMotorDriver
from wheel_light.drivers.wheel import WheelController


class EncoderMotor:
    """An encoder-driven motor that can be stopped part-way through a move."""
    def __init__(self, step=3.0):
        self.position = 0.0
        self.target = 0.0
        self.step = step
        self.moves = []
        self.stops = 0
        self.releases = 0
        self.moving = threading.Event()
        self.lock = threading.Lock()

    def position_deg(self):
        with self.lock:
            delta = max(-self.step, min(self.step, self.target - self.position))
            self.position += delta
            return self.position

    def move_by(self, degrees):
        with self.lock:
            self.target = self.position + degrees
            self.moves.append(self.target)
            self.moving.set()

    def stop(self):
        with self.lock:
            self.target = self.position
            self.stops += 1

    def release(self):
        self.releases += 1


class WheelTests(unittest.TestCase):
    def make_wheel(self, position=135, step=3.0, **kwargs):
        motor = EncoderMotor(step)
        wheel = WheelController(motor, queue.Queue(), initial_position_deg=position,
                                tolerance=0.1, **kwargs)
        self.addCleanup(wheel.close)
        return wheel, motor

    def test_wake_interrupts_move_and_returns_to_nonzero_origin_repeatedly(self):
        wheel, motor = self.make_wheel()
        for _ in range(2):
            motor.moving.clear()
            wheel.start_swing()
            self.assertTrue(motor.moving.wait(1))
            before = time.monotonic()
            wheel.stop_and_return()
            self.assertTrue(wheel.wait_until_idle(1))
            self.assertLess(time.monotonic() - before, 1)
            self.assertAlmostEqual(wheel.position_deg, 135)
            self.assertIsNone(wheel.error)
        self.assertTrue(all(0 <= 135 + target <= 360 for target in motor.moves))
        self.assertTrue(any(target == 0 for target in motor.moves))

    def test_upper_boundary_swings_inward_and_keeps_360_distinct_from_zero(self):
        wheel, motor = self.make_wheel(position=360)
        wheel.start_swing()
        self.assertTrue(motor.moving.wait(1))
        self.assertEqual(motor.moves[0], -90)
        wheel.stop_and_return()
        self.assertTrue(wheel.wait_until_idle(1))
        self.assertEqual(wheel.position_deg, 360)
        self.assertTrue(all(0 <= 360 + target <= 360 for target in motor.moves))

    def test_stop_before_worker_start_prevents_motion(self):
        wheel, motor = self.make_wheel()
        with wheel._lock:
            wheel.start_swing()
            wheel.stop_and_return()
        self.assertTrue(wheel.wait_until_idle(1))
        self.assertEqual(motor.moves, [])
        self.assertEqual(wheel.position_deg, 135)

    def test_full_turn_sweeps_both_endpoints_and_returns_to_alert_origin(self):
        for origin in (0, 135, 360):
            with self.subTest(origin=origin):
                wheel, motor = self.make_wheel(position=origin, step=360, alert_swing_deg=360)
                targets = queue.Queue()
                move_by = motor.move_by

                def record_move(degrees):
                    move_by(degrees)
                    targets.put(origin + motor.target)

                motor.move_by = record_move
                wheel.start_swing()
                first = targets.get(timeout=1)
                second = targets.get(timeout=1)
                self.assertEqual((first, second), (360, 0) if origin <= 180 else (0, 360))
                wheel.stop_and_return()
                self.assertTrue(wheel.wait_until_idle(1))
                self.assertAlmostEqual(wheel.position_deg, origin)
                self.assertIsNone(wheel.error)
                self.assertTrue(all(0 <= origin + target <= 360 for target in motor.moves))
                wheel.close()

    def test_close_returns_to_origin_and_worker_exits(self):
        wheel, motor = self.make_wheel()
        wheel.start_swing()
        self.assertTrue(motor.moving.wait(1))
        wheel.close()
        self.assertFalse(wheel.thread.is_alive())
        self.assertEqual(wheel.position_deg, 135)
        self.assertEqual(motor.releases, 1)

    def test_alert_moves_in_steps_out_and_back(self):
        wheel, motor = self.make_wheel(position=0, step=360, alert_swing_deg=30,
                                       alert_step_deg=15, alert_step_pause_s=0)
        targets = queue.Queue()
        move_by = motor.move_by

        def record_move(degrees):
            move_by(degrees)
            targets.put(motor.target)

        motor.move_by = record_move
        wheel.start_swing()
        self.assertEqual([targets.get(timeout=1) for _ in range(4)], [15, 30, 15, 0])
        wheel.stop_and_return()
        self.assertTrue(wheel.wait_until_idle(1))
        self.assertEqual(wheel.position_deg, 0)
        self.assertIsNone(wheel.error)

    def test_wake_interrupts_step_pause_and_restores_origin(self):
        wheel, motor = self.make_wheel(position=0, step=360, alert_swing_deg=360,
                                       alert_step_deg=15, alert_step_pause_s=30)
        paused = threading.Event()

        def on_log(message, *args):
            if message.startswith("刻み回転:"):
                paused.set()

        with patch("wheel_light.drivers.wheel.LOGGER.info", side_effect=on_log):
            wheel.start_swing()
            self.assertTrue(paused.wait(1))
            before = time.monotonic()
            wheel.stop_and_return()
            self.assertTrue(wheel.wait_until_idle(1))
            self.assertLess(time.monotonic() - before, 1)
        self.assertEqual(wheel.position_deg, 0)
        self.assertEqual(motor.moves, [15, 0])
        wheel.close()
        self.assertEqual(motor.releases, 1)

    def test_full_turn_in_45_degree_steps_reverses_at_both_ends(self):
        wheel, motor = self.make_wheel(position=0, step=360, alert_swing_deg=360,
                                       alert_step_deg=45, alert_step_pause_s=0)
        targets = queue.Queue()
        move_by = motor.move_by

        def record_move(degrees):
            move_by(degrees)
            targets.put(motor.target)

        motor.move_by = record_move
        wheel.start_swing()
        expected = list(range(45, 361, 45)) + list(range(315, -1, -45)) + [45]
        self.assertEqual([targets.get(timeout=1) for _ in expected], expected)
        wheel.stop_and_return()
        self.assertTrue(wheel.wait_until_idle(1))
        self.assertAlmostEqual(wheel.position_deg, 0)
        self.assertIsNone(wheel.error)
        self.assertTrue(all(0 <= target <= 360 for target in motor.moves))

    def test_stalled_motor_reports_error_and_rejects_more_motion(self):
        wheel, motor = self.make_wheel(step=0, timeout=0.04)
        with self.assertLogs("wheel_light.drivers.wheel", level="ERROR"):
            wheel.start_swing()
            self.assertTrue(wheel.wait_until_idle(1))
        self.assertIn("timed out", wheel.error)
        self.assertIn("start=135.0deg target=225.0deg actual=135.0deg moved=0.0deg", wheel.error)
        self.assertGreater(motor.stops, 0)
        with self.assertRaises(RuntimeError):
            wheel.return_to_base()
        self.assertEqual(len(motor.moves), 1)

    def test_invalid_target_is_rejected_without_motion(self):
        wheel, motor = self.make_wheel()
        for target in (-1, 361, float('nan')):
            with self.assertRaises(ValueError):
                wheel._move_to(target)
        self.assertEqual(motor.moves, [])

    def test_return_corrects_encoder_drift_after_stop(self):
        wheel, motor = self.make_wheel(step=30)
        stop = motor.stop
        drifted = False

        def stop_with_drift():
            nonlocal drifted
            stop()
            if not drifted:
                with motor.lock:
                    motor.position += 5
                    motor.target = motor.position
                drifted = True

        motor.stop = stop_with_drift
        self.assertTrue(wheel._move_to(150))
        self.assertAlmostEqual(wheel.position_deg, 150)
        self.assertEqual(len(motor.moves), 2)


class MotorAdapterTests(unittest.TestCase):
    def test_final_correction_uses_lower_speed_without_changing_normal_speed(self):
        hardware = Mock(port=1, connected=True, _combi="1 0 2 0 3 0")
        hardware._hat.portcond = [threading.Condition() for _ in range(4)]
        hardware.get.return_value = [0, 90, 90]
        with patch.dict("sys.modules", {"buildhat": Mock(Motor=Mock(return_value=hardware))}):
            driver = LegoMotorDriver("B", 10)
        driver.move_correction(-4)
        self.assertIn("set ramp 0.250000000 0.238888889 0.044444444", hardware._write.call_args.args[0])
        self.assertEqual(driver.speed, 10)
        driver.close()

    def test_position_feedback_and_ramp_do_not_spawn_delayed_commands(self):
        hardware = Mock(port=0, connected=True, _combi="1 0 2 0 3 0")
        hardware._hat.portcond = [threading.Condition() for _ in range(4)]
        hardware.get.return_value = [0, 90, 90]
        with patch.dict("sys.modules", {"buildhat": Mock(Motor=Mock(return_value=hardware))}):
            driver = LegoMotorDriver("A", 10)
        self.assertEqual(driver.position_deg(), 90)
        driver.move_by(45)
        command = hardware._write.call_args.args[0]
        self.assertIn("set ramp 0.250000000 0.375000000 0.250000000", command)
        hardware.run_for_degrees.assert_not_called()
        hardware.when_rotated(0, 120, 120)
        self.assertEqual(driver.position_deg(), 120)
        self.assertEqual(driver.absolute_deg(), 120)
        self.assertEqual(hardware.get.call_count, 1)
        driver.stop()
        hardware.stop.assert_called_once()
        hardware.connected = False
        with self.assertRaisesRegex(RuntimeError, "disconnected"):
            driver.position_deg()
        hardware.connected = True
        driver.close()
        hardware.callback.assert_called_once_with(None)
        driver.close()


if __name__ == "__main__":
    unittest.main()
