from pathlib import Path
import queue
import tempfile
import unittest
from unittest.mock import Mock, call

from wheel_light.core.clock import FakeClock
from wheel_light.core.events import Event, EventType
from wheel_light.core.indicator import StudyIndicator
from wheel_light.core.lock_plan import TagFilter
from wheel_light.core.models import DetectorConfig, FaceObservation, SystemState
from wheel_light.core.session import StudySession
from wheel_light.drivers.indicator import IndicatorLeds
from wheel_light.drivers.sim import SimAudio, SimLock, SimWheel
from wheel_light.drivers.white_led import WhiteLedController


class IndicatorTimingTests(unittest.TestCase):
    def test_exact_fifteen_second_boundaries_and_no_repeated_writes(self):
        leds = Mock()
        indicator = StudyIndicator(leds)
        indicator.update(10000)  # No timing or lighting before authentication.
        leds.set_remaining.assert_not_called()
        indicator.start(100)
        for elapsed, expected in ((14.999, 4), (15, 3), (29.999, 3), (30, 2),
                                  (45, 1), (60, 0), (120, 0)):
            indicator.update(100 + elapsed)
            self.assertEqual(indicator.remaining, expected)
        self.assertEqual(leds.set_remaining.call_args_list,
                         [call(4), call(3), call(2), call(1), call(0)])

    def test_delayed_tick_stop_and_new_authentication(self):
        leds = Mock()
        indicator = StudyIndicator(leds)
        indicator.start(0)
        indicator.update(46)
        self.assertEqual(indicator.remaining, 1)
        indicator.stop()
        indicator.update(100)
        self.assertEqual(indicator.remaining, 0)
        indicator.start(100)
        indicator.update(114.999)
        self.assertEqual(indicator.remaining, 4)
        indicator.update(115)
        self.assertEqual(indicator.remaining, 3)

    def test_only_authenticated_session_starts_timer_and_sleep_wake_do_not_reset_it(self):
        clock, events, leds = FakeClock(), queue.Queue(), Mock()
        indicator = StudyIndicator(leds)
        session = StudySession(clock.now, events, TagFilter([[1, 2, 3, 4, 4]]), SimAudio(),
                               SimWheel(), SimLock(), DetectorConfig(), indicator=indicator)
        events.put(Event(EventType.TAG_SCANNED, clock.now(), {'uid': [9, 9, 9, 9, 0]}))
        session.poll()
        leds.set_remaining.assert_not_called()
        events.put(Event(EventType.TAG_SCANNED, clock.now(), {'uid': [1, 2, 3, 4, 4]}))
        session.poll()
        self.assertEqual(indicator.started_at, 0)
        leds.set_remaining.assert_called_with(4)
        for closed, frames in ((True, 14), (False, 10)):
            for _ in range(frames):
                clock.advance(.25)
                blink = .8 if closed else .1
                session.observe(FaceObservation(clock.now(), True, blink, blink))
            self.assertEqual(session.state, SystemState.DROWSY if closed else SystemState.STUDYING)
            self.assertEqual(indicator.started_at, 0)
        clock.advance(15 - clock.now())
        session.poll()
        leds.set_remaining.assert_called_with(3)
        session.end()
        leds.set_remaining.assert_called_with(0)
        clock.advance(15)
        session.poll()
        self.assertEqual(indicator.remaining, 0)
        session.start()
        self.assertEqual(indicator.started_at, clock.now())
        leds.set_remaining.assert_called_with(4)


class IndicatorGpioTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.lock_path = Path(directory.name) / 'led.lock'
        self.gpio = Mock(BCM=11, BOARD=10, OUT=0, LOW=0, HIGH=1)

    def open_leds(self, mode, **kwargs):
        self.gpio.getmode.return_value = mode
        leds = IndicatorLeds(self.gpio, self.lock_path, **kwargs)
        self.addCleanup(leds.close)
        return leds

    def test_board_numbering_and_turn_off_in_original_order(self):
        leds = self.open_leds(self.gpio.BOARD)
        self.gpio.setmode.assert_not_called()
        self.assertEqual(leds.pins, [16, 18, 22, 32])
        for remaining in range(4, -1, -1):
            self.gpio.output.reset_mock()
            leds.set_remaining(remaining)
            self.assertEqual(self.gpio.output.call_args_list,
                             [call(pin, int(index >= 4 - remaining))
                              for index, pin in enumerate([16, 18, 22, 32])])
        leds.close()
        leds.close()
        self.gpio.cleanup.assert_called_once_with([16, 18, 22, 32])

    def test_unset_and_bcm_modes_use_new_gpio_numbers(self):
        for mode in (None, self.gpio.BCM):
            self.gpio.reset_mock()
            leds = self.open_leds(mode)
            self.assertEqual(leds.pins, [23, 24, 25, 12])
            if mode is None:
                self.gpio.setmode.assert_called_once_with(self.gpio.BCM)
            else:
                self.gpio.setmode.assert_not_called()
            leds.close()

    def test_white_led_and_indicator_share_lease_and_cleanup_only_their_pins(self):
        self.gpio.getmode.return_value = self.gpio.BOARD
        white = WhiteLedController(self.gpio, self.lock_path)
        self.addCleanup(white.close)
        other_gpio = Mock()
        with self.assertRaisesRegex(RuntimeError, '別のLEDプログラム'):
            IndicatorLeds(other_gpio, self.lock_path)
        other_gpio.setup.assert_not_called()
        leds = self.open_leds(self.gpio.BOARD, lock_gpio=False)
        leds.close()
        self.gpio.cleanup.assert_called_once_with([16, 18, 22, 32])
        white.close()
        self.assertEqual(self.gpio.cleanup.call_args_list, [call([16, 18, 22, 32]), call(12)])
        self.open_leds(self.gpio.BOARD)

    def test_partial_initialization_failure_releases_pins_and_lock(self):
        self.gpio.getmode.return_value = self.gpio.BOARD
        self.gpio.setup.side_effect = [None, RuntimeError('GPIO failed')]
        with self.assertRaisesRegex(RuntimeError, 'GPIO failed'):
            IndicatorLeds(self.gpio, self.lock_path)
        self.gpio.cleanup.assert_called_once_with([16])
        self.gpio.setup.side_effect = None
        self.open_leds(self.gpio.BOARD)


if __name__ == '__main__':
    unittest.main()
