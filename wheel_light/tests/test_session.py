from pathlib import Path
import queue
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from wheel_light.app import main as app_main
from wheel_light.core.clock import FakeClock
from wheel_light.core.events import Event, EventType
from wheel_light.core.lock_plan import TagFilter
from wheel_light.core.models import DetectorConfig, FaceObservation, LockState, SystemState
from wheel_light.core.session import StudySession
from wheel_light.drivers.sim import SimAudio, SimLock, SimWheel
from wheel_light.session import main, finish_session

UID = [17, 34, 51, 68, 68]
ROOT = Path(__file__).resolve().parents[1]


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.events = queue.Queue()
        self.audio, self.lock = SimAudio(), SimLock()
        self.wheel = SimWheel(self.events, self.clock.now)
        self.white_led = Mock()
        self.color_led = Mock()
        self.session = StudySession(self.clock.now, self.events, TagFilter([UID]), self.audio,
                                    self.wheel, self.lock, DetectorConfig(), white_led=self.white_led,
                                    color_led=self.color_led)

    def card(self, uid=UID):
        self.events.put(Event(EventType.TAG_SCANNED, self.clock.now(), {'uid': uid}))
        self.session.poll()

    def feed(self, seconds, closed=False, probabilities=None, detected=True):
        for _ in range(round(seconds * 4)):
            self.clock.advance(.25)
            self.session.observe(FaceObservation(self.clock.now(), detected, .8 if closed else .1,
                                                .8 if closed else .1, model_probabilities=probabilities))

    def test_closed_eyes_before_first_card_never_move_or_play(self):
        self.feed(5, closed=True, probabilities=[0, 0, 1])
        self.assertEqual(self.session.state, SystemState.IDLE)
        self.assertFalse(self.audio.playing)
        self.assertEqual(self.wheel.commands, [])
        self.assertEqual(self.lock.state(), LockState.OPEN)

    def test_saved_ear_calibration_connects_closed_eyes_to_session_alarm(self):
        from wheel_light.core.config import load_config
        from wheel_light.drivers.face_analyzer import OpenCVFaceAnalyzer
        analyzer = OpenCVFaceAnalyzer.__new__(OpenCVFaceAnalyzer)
        # This EAR stays in the old thresholds' hysteresis band, retaining open.
        analyzer.ear_closed, analyzer.ear_open = .18, .24
        self.card()
        for _ in range(14):
            self.clock.advance(.25)
            blink = analyzer._blink_score(.23)
            self.session.observe(FaceObservation(self.clock.now(), True, blink, blink, ear_l=.23, ear_r=.23))
        self.assertFalse(self.session.alert.closed)
        self.assertFalse(self.audio.playing)
        config = load_config(ROOT / 'config.ini')
        analyzer.ear_closed = config.raw.getfloat('blink', 'ear_closed')
        analyzer.ear_open = config.raw.getfloat('blink', 'ear_open')
        for _ in range(14):
            self.clock.advance(.25)
            blink = analyzer._blink_score(.23)
            self.session.observe(FaceObservation(self.clock.now(), True, blink, blink, ear_l=.23, ear_r=.23))
        self.assertEqual(self.session.state, SystemState.DROWSY)
        self.assertTrue(self.audio.playing)
        self.assertIn(('swing_start',), self.wheel.commands)

    def test_diagnostic_frame_gap_does_not_complete_closed_hold(self):
        self.card()
        self.feed(2.75, closed=True)
        self.clock.advance(1)
        self.session.observe(FaceObservation(self.clock.now(), True, .8, .8))
        self.assertEqual(self.session.frame_dt, 1)
        self.assertIn('取得間隔', self.session.alert.reset_reason)
        self.assertFalse(self.audio.playing)

    def test_start_sleep_end_and_restart_reset_all_holds(self):
        self.card()
        self.assertEqual(self.session.state, SystemState.STUDYING)
        self.assertEqual(self.lock.state(), LockState.LOCKED)
        self.feed(3.25, closed=True)
        self.assertEqual(self.session.state, SystemState.DROWSY)
        self.assertTrue(self.audio.playing)
        self.card()
        self.assertEqual(self.session.state, SystemState.IDLE)
        self.assertFalse(self.audio.playing)
        self.assertEqual(self.lock.state(), LockState.OPEN)
        self.assertEqual(self.wheel.commands, [('swing_start',), ('swing_stop_return',)])
        self.feed(4, closed=True, probabilities=[0, 0, 1])
        self.assertFalse(self.audio.playing)
        self.card()
        self.feed(3, closed=True)
        self.assertFalse(self.audio.playing)
        self.feed(.25, closed=True)
        self.assertTrue(self.audio.playing)

    def test_card_sleep_30_degree_round_trip_wake_and_end(self):
        from wheel_light.core.config import load_config
        from wheel_light.runtime import build_wheel
        from wheel_light.tests.test_wheel import EncoderMotor

        config = load_config(ROOT / 'config.ini')
        motor = EncoderMotor(step=360)
        targets = queue.Queue()
        move_by = motor.move_by

        def record_move(degrees):
            move_by(degrees)
            targets.put(motor.target)

        motor.move_by = record_move
        args = SimpleNamespace(motor_port=None, motor_speed=None, swing_deg=None,
                               step_deg=None, step_pause=0, wheel_position=0)
        with patch('wheel_light.runtime.LegoMotorDriver', return_value=motor):
            self.wheel = build_wheel(config, args, self.events)
        self.addCleanup(self.wheel.close)
        self.session = StudySession(self.clock.now, self.events, TagFilter([UID]), self.audio,
                                    self.wheel, self.lock, DetectorConfig(), white_led=self.white_led)
        self.card()
        self.assertEqual(self.lock.state(), LockState.LOCKED)
        self.feed(3.25, closed=True)
        self.assertEqual(self.session.state, SystemState.DROWSY)
        self.assertTrue(self.audio.playing)
        self.assertEqual([targets.get(timeout=2), targets.get(timeout=2)], [30.0, 0.0])
        self.feed(2.25)
        self.assertTrue(self.wheel.wait_until_idle(2))
        self.assertIsNone(self.wheel.error)
        self.assertEqual(self.wheel.position_deg, 0)
        self.assertEqual(self.session.state, SystemState.STUDYING)
        self.assertFalse(self.audio.playing)
        self.assertTrue(all(0 <= target <= 30 for target in motor.moves))
        self.card()
        self.assertEqual(self.session.state, SystemState.IDLE)
        self.assertEqual(self.lock.state(), LockState.OPEN)

    def test_sleepy_and_sleeping_classes_both_trigger(self):
        for probabilities in ([.05, .9, .05], [.05, .05, .9]):
            with self.subTest(probabilities=probabilities):
                self.setUp()
                self.card()
                self.feed(3.25, probabilities=probabilities)
                self.assertEqual(self.session.state, SystemState.DROWSY)
                self.assertTrue(self.audio.playing)
                self.assertAlmostEqual(self.session.model_probability, .95)

    def test_awake_class_and_shadow_mode_do_not_trigger(self):
        self.card()
        self.feed(4, probabilities=[.95, .03, .02])
        self.assertFalse(self.audio.playing)
        self.session.alert.drowsy.model_mode = 'shadow'
        self.feed(4, probabilities=[0, 1, 0])
        self.assertFalse(self.audio.playing)

    def test_wake_stops_alarm_but_keeps_session_and_lock_active(self):
        self.card()
        self.feed(3.25, closed=True)
        self.feed(2.25)
        self.assertEqual(self.session.state, SystemState.STUDYING)
        self.assertTrue(self.session.requested)
        self.assertEqual(self.lock.state(), LockState.LOCKED)
        self.assertFalse(self.audio.playing)

    def test_white_led_follows_sleep_wake_and_session_end(self):
        self.white_led.setWhiteBrightness.assert_called_once_with(0)
        self.card()
        self.feed(2.75, closed=True)
        self.assertEqual(self.white_led.setWhiteBrightness.call_args_list, [call(0), call(255)])
        self.feed(.5, closed=True)
        self.color_led.set_alert.assert_called_once_with(white_led=self.white_led)
        # The color driver owns white fading while alerting; the core must not overwrite it.
        self.assertEqual(self.white_led.setWhiteBrightness.call_args_list, [call(0), call(255)])
        self.feed(1, detected=False)
        self.assertEqual(self.white_led.setWhiteBrightness.call_args_list, [call(0), call(255)])
        self.feed(2)
        self.assertEqual(self.white_led.setWhiteBrightness.call_args_list, [call(0), call(255)])
        self.feed(.25)
        self.white_led.setWhiteBrightness.assert_called_with(255)
        self.feed(3.25, closed=True)
        self.assertEqual(self.color_led.set_alert.call_count, 2)
        self.card()
        self.assertEqual(self.white_led.setWhiteBrightness.call_args_list,
                         [call(0), call(255), call(255), call(0)])

    def test_color_led_is_fully_on_while_awake_and_warns_during_sleep(self):
        self.color_led.set_on.assert_not_called()
        self.color_led.set_alert.assert_not_called()
        self.card([9, 9, 9, 9, 0])
        self.color_led.set_on.assert_not_called()
        self.color_led.set_alert.assert_not_called()
        self.card()
        self.feed(3.25, closed=True)
        self.color_led.set_alert.assert_called_once()
        self.feed(1, detected=False)
        self.assertEqual(self.session.state, SystemState.DROWSY)
        self.color_led.set_on.assert_called_once_with(True)
        self.feed(2.25)
        self.assertEqual(self.session.state, SystemState.STUDYING)
        self.assertEqual(self.color_led.set_on.call_args_list, [call(True), call(True)])
        self.card()
        self.assertEqual(self.color_led.set_on.call_args_list, [call(True), call(True), call(False)])

    def test_start_and_wake_enable_all_channels_and_end_clears_them(self):
        import tempfile
        from wheel_light.drivers.color_led import ColorLedController
        from wheel_light.tests.test_color_led import ShiftRegisterCapture

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        gpio = Mock(BCM=11, BOARD=10, OUT=0, LOW=0, HIGH=1)
        gpio.getmode.return_value = gpio.BOARD
        capture = ShiftRegisterCapture(31, 13, 33)
        gpio.output.side_effect = capture.output
        colors = ColorLedController(gpio, Path(directory.name) / 'led.lock')
        self.addCleanup(colors.close)
        self.session.color_led = colors
        self.assertEqual(capture.latched.get(timeout=1), 0)
        self.card()
        self.assertEqual(capture.latched.get(timeout=1), 0xFFFF)
        self.white_led.setWhiteBrightness.assert_called_with(255)
        self.feed(3.25, closed=True)
        self.assertEqual(capture.latched.get(timeout=1), 0)
        self.assertEqual(capture.latched.get(timeout=2), 3)
        worker = colors._pattern_thread
        self.feed(2.25)
        self.assertEqual(self.session.state, SystemState.STUDYING)
        self.assertEqual(self.lock.state(), LockState.LOCKED)
        self.assertFalse(worker.is_alive())
        self.assertEqual(capture.words[-1], 0xFFFF)
        self.white_led.setWhiteBrightness.assert_called_with(255)
        self.feed(1)
        self.assertEqual(capture.words[-1], 0xFFFF)
        self.white_led.setWhiteBrightness.assert_called_with(255)
        self.card()
        self.assertEqual(capture.words[-1], 0)
        self.white_led.setWhiteBrightness.assert_called_with(0)
        self.assertEqual(self.lock.state(), LockState.OPEN)

    def test_end_card_cancels_lighting_alarm_without_waiting_for_wake(self):
        self.card()
        self.feed(3.25, closed=True)
        self.card()
        self.assertEqual(self.session.state, SystemState.IDLE)
        self.color_led.set_on.assert_called_with(False)
        self.feed(3, closed=True)
        self.color_led.set_alert.assert_called_once()
        self.color_led.set_on.assert_called_with(False)

    def test_lighting_failure_during_end_still_stops_audio_and_unlocks(self):
        self.card()
        self.feed(3.25, closed=True)
        self.color_led.set_on.side_effect = RuntimeError('GPIO disconnected')
        with self.assertLogs(level='ERROR'):
            self.card()
        self.assertTrue(self.session.failed)
        self.assertFalse(self.audio.playing)
        self.assertEqual(self.lock.state(), LockState.OPEN)

    def test_photo_sleep_detection_also_starts_production_lighting(self):
        self.card()
        self.feed(3.25, probabilities=[0, 0, 1])
        self.color_led.set_alert.assert_called_once_with(white_led=self.white_led)

    def test_white_only_mode_still_dims_during_sleep(self):
        self.session.color_led = None
        self.card()
        self.feed(3.25, closed=True)
        self.white_led.setWhiteBrightness.assert_called_with(128)

    def test_unknown_and_debounced_cards_do_not_toggle(self):
        self.card([1, 2, 3, 4, 4])
        self.assertFalse(self.session.requested)
        self.card()
        self.clock.advance(1)
        self.card()
        self.assertTrue(self.session.requested)

    def test_pending_lock_does_not_start_monitoring_and_end_eventually_unlocks(self):
        def queue_lock():
            self.lock._busy = True
        self.lock.lock = queue_lock
        self.card()
        self.assertEqual(self.session.state, SystemState.STARTING)
        self.feed(4, closed=True)
        self.assertFalse(self.audio.playing)
        self.card()
        self.assertEqual(self.session.state, SystemState.IDLE)
        self.assertTrue(self.session.unlock_pending)
        self.lock._state = LockState.LOCKED
        self.lock._busy = False
        self.session.service()
        self.assertEqual(self.lock.state(), LockState.OPEN)
        self.assertFalse(self.session.unlock_pending)

    def test_lock_failure_stops_session_and_alarm(self):
        self.card()
        self.feed(3.25, closed=True)
        self.lock._state = LockState.FAULT
        self.session.service()
        self.assertTrue(self.session.failed)
        self.assertEqual(self.session.state, SystemState.IDLE)
        self.assertFalse(self.audio.playing)

    def test_wheel_failure_during_end_still_unlocks(self):
        self.card()
        self.feed(3.25, closed=True)
        self.wheel.stop_and_return = Mock(side_effect=RuntimeError('motor disconnected'))
        with self.assertLogs(level='ERROR'):
            self.card()
        self.assertEqual(self.session.state, SystemState.IDLE)
        self.assertEqual(self.lock.state(), LockState.OPEN)

    def test_old_observation_is_not_used_after_session_start(self):
        self.clock.advance(10)
        self.card()
        for step in range(20):
            self.session.observe(FaceObservation(step / 4, True, .8, .8))
        self.assertFalse(self.audio.playing)

    def test_real_lock_controller_moves_to_absolute_endpoints_on_start_and_end_cards(self):
        import threading
        import time
        from wheel_light.drivers.lock import LockController
        from wheel_light.tests.test_card_lock import EncoderMotor

        # Exercise the real asynchronous lock controller with an encoder fake.
        # A partially open initial angle must still reach the configured endpoints.
        motor = EncoderMotor(25)
        motor.release = Mock()
        lock = LockController(motor, self.events, 60, 0, clock=self.clock.now)
        self.addCleanup(lock.close)
        self.session.lock = self.lock = lock

        def finish_move():
            deadline = time.monotonic() + 2
            while lock.busy() and time.monotonic() < deadline:
                threading.Event().wait(.005)
            self.assertFalse(lock.busy())
            self.session.poll()

        self.assertEqual(motor.moves, [])
        self.card([9, 9, 9, 9, 0])
        self.assertEqual(motor.moves, [])
        self.card()
        finish_move()
        self.assertEqual(lock.state(), LockState.LOCKED)
        self.assertEqual(self.session.state, SystemState.STUDYING)
        self.assertEqual(motor.angle, 60)
        self.feed(3.25, closed=True)
        self.assertEqual(self.session.state, SystemState.DROWSY)
        self.feed(2.25)
        self.assertEqual(self.session.state, SystemState.STUDYING)
        self.assertEqual(motor.angle, 60)
        self.card()
        finish_move()
        self.assertEqual(lock.state(), LockState.OPEN)
        self.assertEqual(self.session.state, SystemState.IDLE)
        self.assertFalse(self.session.unlock_pending)
        self.assertEqual(motor.angle, 0)
        self.assertEqual(motor.moves, [35, -60])
        self.color_led.set_on.assert_called_with(False)
        self.assertFalse(self.audio.playing)


class SessionRuntimeTests(unittest.TestCase):
    def test_dedicated_launcher_card_sleep_wake_and_end(self):
        self._assert_session_flow(real_lock=True)

    def test_no_lock_override_never_initializes_buildhat(self):
        self._assert_session_flow(real_lock=False)

    def test_legacy_minutes_option_keeps_its_unit(self):
        self._assert_session_flow(real_lock=False, indicator_args=['--indicator-minutes', '.5'],
                                  expected_interval=30)

    def _assert_session_flow(self, real_lock, indicator_args=(), expected_interval=15):
        from card_sleep_wake import main as launch

        clock, audio, lock, reader = FakeClock(), SimAudio(), SimLock(), Mock()
        wheel = SimWheel(initial_position_deg=0)
        wheel.close = Mock()
        lock.close = Mock()
        sessions, samples = [], []

        def create_session(*args, **kwargs):
            session = StudySession(*args, **kwargs)
            sessions.append(session)
            return session

        def analyze(*args, **kwargs):
            # Run the real runtime and state machine with simulated inputs.
            # Frames: idle -> unknown card -> start -> sleep -> wake -> end.
            frame = len(samples)
            session = sessions[0]
            samples.append((session.state, audio.playing, lock.state()))
            clock.advance(.25)
            if frame in (4, 5, 29):
                uid = [1, 2, 3, 4, 4] if frame == 4 else UID
                session.events.put(Event(EventType.TAG_SCANNED, clock.now(), {'uid': uid}))
            closed = frame < 5 or 6 <= frame < 20
            return FaceObservation(clock.now(), True, .8 if closed else .1, .8 if closed else .1)

        with patch('wheel_light.session.time', SimpleNamespace(monotonic=clock.now, sleep=clock.advance)), \
                patch('wheel_light.session.prepare_model', return_value=None), \
                patch('wheel_light.session.AudioPlayer', return_value=audio), \
                patch('wheel_light.session.OpenCVFaceAnalyzer') as analyzer, \
                patch('wheel_light.session.Picamera2Source') as camera, \
                patch('wheel_light.session.build_wheel', return_value=wheel) as build_wheel, \
                patch('wheel_light.session.LegoMotorDriver') as motor, \
                patch('wheel_light.session.LockController', return_value=lock), \
                patch('wheel_light.session.SimLock', return_value=lock), \
                patch('wheel_light.session.open_reader'), \
                patch('wheel_light.session.TagReader', return_value=reader), \
                patch('wheel_light.session.WhiteLedController') as led, \
                patch('wheel_light.session.ColorLedController') as colors, \
                patch('wheel_light.session.IndicatorLeds') as indicators, \
                patch('wheel_light.session.StudySession', side_effect=create_session), \
                self.assertLogs(level='INFO') as logs:
            analyzer.return_value.analyze.side_effect = analyze
            options = [] if real_lock else ['--no-lock']
            self.assertEqual(launch(['--frames', '31', '--interval', '0'] + options + list(indicator_args)), 0)

        self.assertEqual(samples[5], (SystemState.IDLE, False, LockState.OPEN))
        self.assertEqual(samples[6], (SystemState.STUDYING, False, LockState.LOCKED))
        self.assertEqual(samples[20], (SystemState.DROWSY, True, LockState.LOCKED))
        self.assertEqual(samples[29], (SystemState.STUDYING, False, LockState.LOCKED))
        self.assertEqual(samples[30], (SystemState.IDLE, False, LockState.OPEN))
        build_wheel.assert_not_called()
        if real_lock:
            motor.assert_called_once_with('B', 10)
        else:
            motor.assert_not_called()
            self.assertTrue(any('ロックモーターは無効' in line for line in logs.output))
        self.assertEqual(sessions[0].wheel.commands, [('swing_start',), ('swing_stop_return',)])
        indicators.assert_called_once_with(lock_gpio=False)
        self.assertEqual(sessions[0].indicator.interval_s, expected_interval)
        self.assertIn(call(4), indicators.return_value.set_remaining.call_args_list)
        indicators.return_value.set_remaining.assert_called_with(0)
        indicators.return_value.close.assert_called_once()
        colors.assert_called_once_with(lock_gpio=False, data_pin=31, latch_pin=33,
                                       lighting_io=led.return_value.color_io)
        led.assert_called_once_with(color_pins=(31, 33))
        self.assertEqual(colors.return_value.set_on.call_args_list,
                             [call(True), call(True), call(False), call(False)])
        colors.return_value.set_alert.assert_called_once_with(white_led=led.return_value)
        self.assertTrue(colors.return_value.update.called)
        colors.return_value.close.assert_called_once()
        self.assertEqual(led.return_value.setWhiteBrightness.call_args_list,
                         [call(0), call(255), call(255), call(0), call(0)])
        for marker in ('SESSION_CARD_IGNORED', 'SESSION_START:', 'SESSION_DROWSY:',
                       'SESSION_AWAKE:', 'SESSION_END:'):
            self.assertTrue(any(marker in line for line in logs.output), marker)
        reader.close.assert_called_once()
        camera.return_value.close.assert_called_once()
        wheel.close.assert_not_called()
        if real_lock:
            lock.close.assert_called_once()
        else:
            lock.close.assert_not_called()
        led.return_value.close.assert_called_once()

    def test_app_routes_session(self):
        with patch('wheel_light.session.main', return_value=0) as run:
            self.assertEqual(app_main(['--mode', 'session', '--wheel-position', '360']), 0)
            run.assert_called_once_with(['--wheel-position', '360'])

    def test_shared_color_pins_are_rejected_before_model_camera_or_motor_startup(self):
        from card_sleep_wake import main as launch
        with patch('wheel_light.session.prepare_model') as model, \
                patch('wheel_light.session.Picamera2Source') as camera, \
                patch('wheel_light.session.LegoMotorDriver') as motor, \
                patch('wheel_light.session.WhiteLedController') as led, \
                self.assertLogs(level='ERROR') as logs:
            self.assertEqual(launch(['--color-data-pin', '11', '--color-latch-pin', '15']), 2)
        self.assertTrue(any('GPIOが重複' in line for line in logs.output))
        for resource in (model, camera, motor, led):
            resource.assert_not_called()

    def test_camera_reader_audio_and_both_motors_connect_and_close(self):
        from wheel_light.drivers.sim import SimLock
        wheel = SimWheel(initial_position_deg=0)
        wheel.close = Mock()
        reader, lock, audio = Mock(), SimLock(), SimAudio()
        lock.close = Mock()
        audio.close = Mock(wraps=audio.close)
        with patch('wheel_light.session.prepare_model', return_value=None), \
                patch('wheel_light.session.AudioPlayer', return_value=audio), \
                patch('wheel_light.session.OpenCVFaceAnalyzer') as analyzer, \
                patch('wheel_light.session.Picamera2Source') as camera, \
                patch('wheel_light.session.build_wheel', return_value=wheel), \
                patch('wheel_light.session.LegoMotorDriver') as motor, \
                patch('wheel_light.session.LockController', return_value=lock), \
                patch('wheel_light.session.open_reader') as open_card, \
                patch('wheel_light.session.WhiteLedController') as led, \
                patch('wheel_light.session.TagReader', return_value=reader):
            cleanup = Mock()
            cleanup.attach_mock(led.return_value.close, 'led')
            cleanup.attach_mock(reader.close, 'reader')
            analyzer.return_value.analyze.return_value = FaceObservation(0, True, .8, .8)
            self.assertEqual(main(['--frames', '1', '--interval', '0']), 0)
        motor.assert_called_once_with('B', 10)
        open_card.assert_called_once_with(rst_pin=29)
        reader.close.assert_called_once()
        wheel.close.assert_called_once()
        lock.close.assert_called_once()
        camera.return_value.close.assert_called_once()
        audio.close.assert_called_once()
        self.assertFalse(audio.playing)
        led.return_value.setWhiteBrightness.assert_called_with(0)
        led.return_value.close.assert_called_once()
        self.assertFalse(reader.run.call_args.kwargs['close_on_exit'])
        self.assertEqual(cleanup.mock_calls, [call.led(), call.reader()])

    def test_no_white_led_option_does_not_initialize_gpio_pwm(self):
        with patch('wheel_light.session.prepare_model', return_value=None), \
                patch('wheel_light.session.OpenCVFaceAnalyzer') as analyzer, \
                patch('wheel_light.session.Picamera2Source'), \
                patch('wheel_light.session.open_reader'), \
                patch('wheel_light.session.TagReader'), \
                patch('wheel_light.session.WhiteLedController') as led:
            analyzer.return_value.analyze.return_value = FaceObservation(0, True, .1, .1)
            self.assertEqual(main(['--frames', '1', '--interval', '0', '--mute',
                                   '--no-motor', '--no-lock', '--no-white-led']), 0)
        led.assert_not_called()

    def test_camera_error_after_start_stops_audio_returns_wheel_and_unlocks(self):
        clock = FakeClock()
        events, audio, lock = queue.Queue(), SimAudio(), SimLock()
        wheel = SimWheel(events, clock.now)
        session = StudySession(clock.now, events, TagFilter([UID]), audio, wheel, lock, DetectorConfig())
        session.start()
        for step in range(14):
            clock.advance(.25)
            session.observe(FaceObservation(clock.now(), True, .8, .8))
        self.assertTrue(audio.playing)
        finish_session(session, timeout=1)
        self.assertFalse(audio.playing)
        self.assertEqual(lock.state(), LockState.OPEN)
        self.assertIn(('swing_stop_return',), wheel.commands)

    def test_runtime_start_drowsy_camera_failure_performs_full_cleanup(self):
        clock, audio, lock, reader = FakeClock(), SimAudio(), SimLock(), Mock()
        wheel = SimWheel(initial_position_deg=0)
        wheel.close = Mock()
        lock.close = Mock()
        def scan(events, **kwargs):
            events.put(Event(EventType.TAG_SCANNED, clock.now(), {'uid': UID}))
        reader.run.side_effect = scan
        def analyze(*args, **kwargs):
            clock.advance(.25)
            return FaceObservation(clock.now(), True, .8, .8)
        with patch('wheel_light.session.time', SimpleNamespace(monotonic=clock.now, sleep=clock.advance)), \
                patch('wheel_light.session.prepare_model', return_value=None), \
                patch('wheel_light.session.AudioPlayer', return_value=audio), \
                patch('wheel_light.session.OpenCVFaceAnalyzer') as analyzer, \
                patch('wheel_light.session.Picamera2Source') as camera, \
                patch('wheel_light.session.build_wheel', return_value=wheel), \
                patch('wheel_light.session.LegoMotorDriver'), \
                patch('wheel_light.session.LockController', return_value=lock), \
                patch('wheel_light.session.open_reader'), \
                patch('wheel_light.session.WhiteLedController') as led, \
                patch('wheel_light.session.TagReader', return_value=reader), \
                self.assertLogs(level='INFO') as logs:
            analyzer.return_value.analyze.side_effect = analyze
            camera.return_value.read.side_effect = [object()] * 14 + [RuntimeError('camera disconnected')]
            self.assertEqual(main(['--interval', '0']), 2)
        self.assertTrue(any('SESSION_DROWSY' in line for line in logs.output))
        self.assertFalse(audio.playing)
        self.assertEqual(lock.state(), LockState.OPEN)
        self.assertIn(('swing_stop_return',), wheel.commands)
        wheel.close.assert_called_once()
        lock.close.assert_called_once()
        reader.close.assert_called_once()
        camera.return_value.close.assert_called_once()
        self.assertIn(call(128), led.return_value.setWhiteBrightness.call_args_list)
        led.return_value.close.assert_called_once()

    def test_reader_failure_ends_a_running_session(self):
        clock, events, audio, lock = FakeClock(), queue.Queue(), SimAudio(), SimLock()
        session = StudySession(clock.now, events, TagFilter([UID]), audio, SimWheel(), lock, DetectorConfig())
        session.start()
        events.put(Event(EventType.SHUTDOWN, clock.now(), {'error': 'RFID disconnected'}))
        with self.assertLogs(level='ERROR'):
            session.poll()
        self.assertTrue(session.shutdown_requested)
        self.assertTrue(session.failed)
        self.assertEqual(lock.state(), LockState.OPEN)


if __name__ == '__main__':
    unittest.main()
