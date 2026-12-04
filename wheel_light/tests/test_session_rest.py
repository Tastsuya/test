from pathlib import Path
import queue
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from wheel_light.core.clock import FakeClock
from wheel_light.core.events import Event, EventType
from wheel_light.core.indicator import StudyIndicator
from wheel_light.core.lock_plan import TagFilter
from wheel_light.core.models import DetectorConfig, FaceObservation, LockState, SystemState
from wheel_light.core.session import StudySession
from wheel_light.drivers.sim import SimAudio, SimLock, SimWheel


UID = [17, 34, 51, 68, 68]


class SessionRestTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.events = queue.Queue()
        self.audio, self.lock = SimAudio(), SimLock()
        self.wheel = SimWheel()
        self.white, self.colors = Mock(), Mock()
        self.session = StudySession(self.clock.now, self.events, TagFilter([UID]), self.audio,
                                    self.wheel, self.lock, DetectorConfig(),
                                    white_led=self.white, color_led=self.colors)

    def card(self):
        self.events.put(Event(EventType.TAG_SCANNED, self.clock.now(), {'uid': UID}))
        self.session.poll()

    def advance(self, seconds):
        self.clock.advance(seconds)
        self.session.poll()

    def feed(self, seconds, closed=False):
        for _ in range(round(seconds * 4)):
            self.clock.advance(.25)
            self.session.observe(FaceObservation(self.clock.now(), True, .8 if closed else .1,
                                                .8 if closed else .1))

    def begin_rest(self):
        self.card()
        self.advance(60)
        self.assertEqual(self.session.state, SystemState.RESTING)

    def test_sixty_seconds_awake_then_fifteen_seconds_rest_and_repeat(self):
        self.card()
        self.advance(59.75)
        self.colors.set_rest.assert_not_called()
        self.assertEqual(self.session.state, SystemState.STUDYING)
        self.advance(.25)
        self.assertEqual(self.session.state, SystemState.RESTING)
        self.colors.set_rest.assert_called_once_with(pair_index=0)
        self.white.setWhiteBrightness.assert_called_with(255)
        self.assertEqual(self.lock.state(), LockState.LOCKED)
        self.assertEqual(self.wheel.commands, [])
        self.advance(14.75)
        self.assertEqual(self.session.state, SystemState.RESTING)
        self.advance(.25)
        self.assertEqual(self.session.state, SystemState.STUDYING)
        self.colors.set_on.assert_called_with(True)
        self.white.setWhiteBrightness.assert_called_with(255)
        self.advance(59.75)
        self.assertEqual(self.colors.set_rest.call_count, 1)
        self.advance(.25)
        self.assertEqual(self.colors.set_rest.call_count, 2)
        self.assertEqual(self.colors.set_rest.call_args_list, [call(pair_index=0), call(pair_index=1)])

    def test_pair_advances_only_between_breaks_and_wraps_after_eight_breaks(self):
        self.card()
        for number in range(9):
            self.advance(60)
            self.assertEqual(self.session.state, SystemState.RESTING)
            self.colors.set_rest.assert_called_with(pair_index=number % 8)
            self.advance(14.75)
            self.assertEqual(self.colors.set_rest.call_count, number + 1)
            self.colors.set_rest.assert_called_with(pair_index=number % 8)
            self.advance(.25)
            self.assertEqual(self.session.state, SystemState.STUDYING)
        self.assertEqual(self.colors.set_rest.call_args_list,
                         [call(pair_index=i % 8) for i in range(9)])

    def test_closed_eyes_during_rest_do_not_warn_or_carry_into_next_study_period(self):
        self.begin_rest()
        self.feed(14.75, closed=True)
        self.assertEqual(self.session.state, SystemState.RESTING)
        self.assertFalse(self.audio.playing)
        self.colors.set_alert.assert_not_called()
        self.feed(.25, closed=True)  # First observation after the break starts a new hold.
        self.assertEqual(self.session.state, SystemState.STUDYING)
        self.feed(2.75, closed=True)
        self.assertFalse(self.audio.playing)
        self.feed(.25, closed=True)
        self.assertEqual(self.session.state, SystemState.DROWSY)
        self.assertTrue(self.audio.playing)
        self.colors.set_alert.assert_called_once_with(white_led=self.white)

    def test_sleep_warning_blocks_rest_and_wake_starts_a_fresh_minute(self):
        self.card()
        self.feed(3.25, closed=True)
        self.advance(100)
        self.assertEqual(self.session.state, SystemState.DROWSY)
        self.assertTrue(self.audio.playing)
        self.colors.set_rest.assert_not_called()
        self.feed(2.25)
        self.assertEqual(self.session.state, SystemState.STUDYING)
        self.assertFalse(self.audio.playing)
        self.advance(59.75)
        self.colors.set_rest.assert_not_called()
        self.advance(.25)
        self.assertEqual(self.session.state, SystemState.RESTING)

    def test_lock_completion_starts_the_awake_minute(self):
        self.lock.lock = lambda: setattr(self.lock, '_busy', True)
        self.card()
        self.advance(120)
        self.assertEqual(self.session.state, SystemState.STARTING)
        self.colors.set_rest.assert_not_called()
        self.lock._state, self.lock._busy = LockState.LOCKED, False
        self.session.poll()
        self.assertEqual(self.session.state, SystemState.STUDYING)
        self.advance(59.75)
        self.colors.set_rest.assert_not_called()
        self.advance(.25)
        self.assertEqual(self.session.state, SystemState.RESTING)

    def test_end_card_during_rest_unlocks_and_prevents_delayed_relit(self):
        leds = Mock()
        self.session.indicator = indicator = StudyIndicator(leds)
        self.begin_rest()
        self.card()
        self.assertEqual(self.lock.state(), LockState.OPEN)
        self.assertEqual(self.session.state, SystemState.IDLE)
        self.assertIsNone(self.session.rest_until)
        self.assertIsNone(self.session.awake_since)
        self.colors.set_on.assert_called_with(False)
        self.white.setWhiteBrightness.assert_called_with(0)
        writes = list(self.colors.mock_calls)
        self.advance(100)
        self.assertEqual(self.session.state, SystemState.IDLE)
        self.colors.set_on.assert_called_with(False)
        self.assertEqual(self.colors.set_rest.call_count, 1)
        self.assertIsNone(indicator.started_at)
        self.assertEqual(indicator.remaining, 0)
        self.assertEqual(sum(entry == call(4) for entry in leds.set_remaining.call_args_list), 1)
        self.assertEqual([c for c in self.colors.mock_calls if c[0] != 'update'],
                         [c for c in writes if c[0] != 'update'])
        self.card()
        self.advance(59.75)
        self.assertEqual(self.session.state, SystemState.STUDYING)
        self.advance(.25)
        self.assertEqual(self.session.state, SystemState.RESTING)
        # A new card session starts again from channels 1 and 2.
        self.assertEqual(self.colors.set_rest.call_args_list, [call(pair_index=0), call(pair_index=0)])

    def test_shutdown_during_rest_cancels_its_deadline(self):
        self.begin_rest()
        self.events.put(Event(EventType.SHUTDOWN, self.clock.now()))
        self.session.poll()
        self.advance(20)
        self.assertTrue(self.session.shutdown_requested)
        self.assertEqual(self.session.state, SystemState.IDLE)
        self.assertEqual(self.lock.state(), LockState.OPEN)
        self.colors.set_on.assert_called_with(False)

    def test_indicator_restarts_after_each_rest_and_repeats_the_fifteen_second_countdown(self):
        leds = Mock()
        self.session.indicator = indicator = StudyIndicator(leds)
        self.begin_rest()
        self.assertEqual(indicator.started_at, 0)
        self.assertEqual(indicator.remaining, 0)
        self.advance(15)
        self.assertEqual(indicator.started_at, 75)
        self.assertEqual(indicator.remaining, 4)
        for remaining in (3, 2, 1, 0):
            self.advance(15)
            self.assertEqual(indicator.remaining, remaining)
            self.assertEqual(indicator.started_at, 75)
        self.assertEqual(self.session.state, SystemState.RESTING)
        self.advance(15)
        self.assertEqual(indicator.started_at, 150)
        self.assertEqual(indicator.remaining, 4)
        self.assertEqual(leds.set_remaining.call_args_list,
                         [call(4), call(0), call(4), call(3), call(2), call(1), call(0), call(4)])

    def test_zero_interval_disables_scheduled_breaks(self):
        self.session.rest_interval_s = 0
        self.card()
        self.advance(3600)
        self.assertEqual(self.session.state, SystemState.STUDYING)
        self.colors.set_rest.assert_not_called()

    def test_invalid_timing_is_rejected_before_starting_any_device(self):
        from wheel_light.session import main
        cases = (['--rest-interval-seconds', '-1'], ['--rest-interval-seconds', 'nan'],
                 ['--rest-seconds', '0'], ['--rest-seconds', 'inf'])
        for arguments in cases:
            with self.subTest(arguments=arguments), patch('sys.stderr'), \
                    patch('wheel_light.session.prepare_model') as prepare:
                with self.assertRaises(SystemExit) as error:
                    main(arguments)
                self.assertEqual(error.exception.code, 2)
                prepare.assert_not_called()

    def test_actual_rest_worker_is_cancelled_before_full_light_and_end(self):
        from wheel_light.drivers.color_led import ColorLedController
        from wheel_light.drivers.white_led import WhiteLedController
        from wheel_light.tests.test_color_led import ShiftRegisterCapture
        with tempfile.TemporaryDirectory() as directory, patch('wheel_light.drivers.lighting_io.time.sleep'):
            gpio = Mock(BCM=11, BOARD=10, OUT=0, LOW=0, HIGH=1)
            gpio.getmode.return_value = gpio.BOARD
            capture = ShiftRegisterCapture(31, 13, 33)
            gpio.output.side_effect = capture.output
            white = WhiteLedController(gpio, Path(directory) / 'led.lock', color_pins=(31, 33))
            self.addCleanup(white.close)
            colors = ColorLedController(lock_gpio=False, lighting_io=white.color_io)
            self.addCleanup(colors.close)
            self.session.white_led, self.session.color_led = white, colors
            self.begin_rest()
            worker = colors._pattern_thread
            self.assertEqual(capture.words[-1], 3)
            gpio.PWM.return_value.ChangeDutyCycle.assert_called_with(100)
            self.advance(15)
            self.assertFalse(worker.is_alive())
            self.assertEqual(capture.words[-1], 0xFFFF)
            gpio.PWM.return_value.ChangeDutyCycle.assert_called_with(100)
            self.advance(60)
            self.assertEqual(capture.words[-1], 0x000C)
            worker = colors._pattern_thread
            gpio.PWM.return_value.ChangeDutyCycle.assert_called_with(100)
            self.card()
            self.assertFalse(worker.is_alive())
            self.assertEqual(capture.words[-1], 0)
            gpio.PWM.return_value.ChangeDutyCycle.assert_called_with(0)


if __name__ == '__main__':
    unittest.main()
