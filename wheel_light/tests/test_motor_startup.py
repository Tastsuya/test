import signal
import threading
import time
import unittest
from unittest.mock import Mock, patch

from wheel_light.drivers.motor import LegoMotorDriver, MotorTimeout


class MotorStartupTests(unittest.TestCase):
    def hardware(self):
        hardware = Mock(port=0, connected=True)
        hardware._hat.portcond = [threading.Condition() for _ in range(4)]
        hardware.get.return_value = [0, 12, 12]
        return hardware

    def test_connection_wait_has_a_deadline_and_restores_the_alarm(self):
        before_handler = signal.getsignal(signal.SIGALRM)
        motor = Mock(side_effect=lambda _: threading.Event().wait(2))
        before = time.monotonic()
        with patch.dict("sys.modules", {"buildhat": Mock(Motor=motor)}):
            with self.assertRaisesRegex(MotorTimeout, "Build HAT接続"):
                LegoMotorDriver("A", 10, init_timeout_s=.05)
        self.assertLess(time.monotonic() - before, 1)
        self.assertEqual(signal.getsignal(signal.SIGALRM), before_handler)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0, 0))

    def test_encoder_wait_times_out_and_stops_the_partially_initialized_motor(self):
        hardware = self.hardware()
        condition = hardware._hat.portcond[0]
        hardware.get.side_effect = lambda: condition.wait()
        driver = LegoMotorDriver.__new__(LegoMotorDriver)
        with patch.dict("sys.modules", {"buildhat": Mock(Motor=Mock(return_value=hardware))}):
            with self.assertRaisesRegex(MotorTimeout, "初回エンコーダー"):
                driver.__init__("A", 10, init_timeout_s=.05)
        hardware.stop.assert_called_once()
        hardware.callback.assert_called_once_with(None)
        self.assertIsNone(driver.motor)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0, 0))

    def test_fast_encoder_response_cannot_notify_before_get_starts_waiting(self):
        hardware = self.hardware()
        condition = hardware._hat.portcond[0]
        notified = threading.Event()
        workers = []

        def get():
            def reply():
                with condition:
                    notified.set()
                    condition.notify()

            worker = threading.Thread(target=reply)
            workers.append(worker)
            worker.start()
            # Even if a reply is ready immediately, the adapter holds portcond
            # before get sends its request. The notifier must wait for wait().
            self.assertFalse(notified.wait(.02))
            with condition:
                self.assertTrue(condition.wait(.5))
            return [0, 12, 12]

        hardware.get.side_effect = get
        with patch.dict("sys.modules", {"buildhat": Mock(Motor=Mock(return_value=hardware))}):
            driver = LegoMotorDriver("A", 10, init_timeout_s=1)
        for worker in workers:
            worker.join(timeout=1)
            self.assertFalse(worker.is_alive())
        self.assertEqual(driver.position_deg(), 12)
        driver.close()

    def test_keyboard_interrupt_also_cleans_up_the_motor(self):
        hardware = self.hardware()
        hardware.get.side_effect = KeyboardInterrupt()
        with patch.dict("sys.modules", {"buildhat": Mock(Motor=Mock(return_value=hardware))}):
            with self.assertRaises(KeyboardInterrupt):
                LegoMotorDriver("A", 10)
        hardware.stop.assert_called_once()
        hardware.callback.assert_called_once_with(None)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0, 0))

    def test_startup_logs_each_stage_in_order(self):
        hardware = self.hardware()
        with patch.dict("sys.modules", {"buildhat": Mock(Motor=Mock(return_value=hardware))}), \
                self.assertLogs("wheel_light.drivers.motor", level="INFO") as logs:
            driver = LegoMotorDriver("A", 10)
        text = "\n".join(logs.output)
        stages = ["buildhat読み込み", "Build HAT接続", "認識完了", "初回エンコーダー応答待ち", "相対角度12.0° / 絶対角度12.0°"]
        offsets = [text.index(stage) for stage in stages]
        self.assertEqual(offsets, sorted(offsets))
        driver.close()

    def test_explicit_power_limit_is_sent_to_hardware(self):
        hardware = self.hardware()
        with patch.dict("sys.modules", {"buildhat": Mock(Motor=Mock(return_value=hardware))}):
            driver = LegoMotorDriver("A", 5, power_limit=1.0)
        hardware.plimit.assert_called_once_with(1.0)
        driver.close()

    def test_default_preserves_library_power_limit(self):
        hardware = self.hardware()
        with patch.dict("sys.modules", {"buildhat": Mock(Motor=Mock(return_value=hardware))}):
            driver = LegoMotorDriver("B", 5)
        hardware.plimit.assert_not_called()
        driver.close()

    def test_invalid_power_limit_is_rejected_before_motor_creation(self):
        motor = Mock()
        with patch.dict("sys.modules", {"buildhat": Mock(Motor=motor)}):
            for value in (-0.1, 1.1, float("nan"), float("inf")):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    LegoMotorDriver("A", 5, power_limit=value)
        motor.assert_not_called()


if __name__ == "__main__":
    unittest.main()
