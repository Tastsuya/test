import queue
import unittest
from unittest.mock import patch

from wheel_light.app import main
from wheel_light.core.clock import FakeClock
from wheel_light.core.config import load_config
from wheel_light.core.controller import Controller
from wheel_light.core.detectors import make_detectors
from wheel_light.core.events import Event, EventType
from wheel_light.core.models import FaceObservation, SystemState, WheelState
from wheel_light.core.presence_judge import PresenceJudge
from wheel_light.core.rotation_plan import RotationLimitError, state_at_position
from wheel_light.drivers.sim import SimAudio, SimLed, SimLock, SimWheel
from wheel_light.drivers.wheel import WheelController
from wheel_light.drivers.motor import MotorTimeout
from wheel_light.runtime import main as run_runtime
from wheel_light.tests.test_wheel import EncoderMotor


class StudyControllerTests(unittest.TestCase):
    def setUp(self):
        config = load_config("/home/sozo/wheel_light/config.ini")
        self.clock = FakeClock()
        self.events, self.observations = queue.Queue(), queue.Queue()
        _, self.detectors = make_detectors(config)
        self.wheel = SimWheel(self.events, self.clock.now)
        self.audio = SimAudio()
        self.controller = Controller(
            self.clock, self.events, self.observations, PresenceJudge(), self.detectors,
            self.wheel, SimLed(), self.audio, SimLock(), wheel_state=WheelState())
        self.controller.pir_high = True
        self.controller.tick()

    def feed(self, duration, closed=False, yaw=0, detected=True):
        for _ in range(round(duration * 4)):
            self.clock.advance(.25)
            score = .8 if closed else .1
            self.observations.put(FaceObservation(self.clock.now(), detected, score, score, yaw=yaw))
            self.controller.tick()

    def rest(self):
        self.feed(10.25, yaw=35)
        self.assertEqual(self.controller.state, SystemState.RESTING)
        self.controller.tick()  # consume simulated encoder completion

    def test_yaw_rest_rotates_once_and_returns_to_study_after_thirty_seconds(self):
        self.rest()
        self.assertEqual(self.controller.wheel_state, WheelState(45, 1, 1))
        self.assertEqual(len(self.wheel.commands), 1)
        self.assertFalse(self.audio.playing)
        self.feed(30)
        self.assertEqual(self.controller.state, SystemState.RESTING)
        self.feed(.25)
        self.assertEqual(self.controller.state, SystemState.STUDYING)
        self.assertEqual(self.detectors["low_focus"].window.fill_s(), 0)
        self.assertEqual(self.detectors["low_focus"].yaw.held_s, 0)
        self.assertEqual(len(self.wheel.commands), 1)

    def test_rest_count_is_committed_only_on_encoder_completion(self):
        self.wheel.events = None
        self.rest()
        self.assertIsNotNone(self.controller.pending_rest_plan)
        self.assertEqual(self.controller.wheel_state.rest_count, 0)
        self.events.put(Event(EventType.WHEEL_DONE, self.clock.now(), {"state": WheelState(90, 2, 1)}))
        self.controller.tick()
        self.assertEqual(self.controller.wheel_state.rest_count, 0)
        self.events.put(Event(EventType.WHEEL_DONE, self.clock.now(), {"state": WheelState(45, 1, 1)}))
        self.controller.tick()
        self.assertEqual(self.controller.wheel_state.rest_count, 1)
        self.assertIsNone(self.controller.pending_rest_plan)

    def test_rest_end_hold_starts_at_rest_entry(self):
        self.feed(31)
        self.assertTrue(self.detectors["rest_end"].active)
        # Emulate a high closed ratio becoming the rest trigger while eyes are open.
        self.detectors["low_focus"].active = True
        self.controller.tick()
        self.assertEqual(self.controller.state, SystemState.RESTING)
        self.assertFalse(self.detectors["rest_end"].active)
        self.controller.tick()
        self.assertEqual(self.controller.state, SystemState.RESTING)
        self.feed(1)
        self.assertEqual(self.controller.state, SystemState.RESTING)

    def test_cooldown_is_measured_from_previous_rest_start(self):
        self.rest()
        started = self.controller.last_rest_start_t
        self.feed(30.25)
        self.feed(10.25, yaw=35)
        self.assertEqual(self.controller.state, SystemState.STUDYING)
        self.assertEqual(len(self.wheel.commands), 1)
        self.feed(259.75, yaw=35)
        self.assertAlmostEqual(self.clock.now() - started, 300.25)
        self.assertEqual(self.controller.state, SystemState.RESTING)
        self.controller.tick()
        self.assertEqual(self.controller.wheel_state, WheelState(90, 2, 1))
        self.assertEqual(len(self.wheel.commands), 2)

    def test_sleep_during_rest_does_not_alert_until_rest_expires_and_rechecks(self):
        self.controller.rest_max_s = 15
        self.rest()
        self.feed(14.75, closed=True)
        self.assertEqual(self.controller.state, SystemState.RESTING)
        self.assertFalse(self.audio.playing)
        self.feed(.25, closed=True)
        self.assertEqual(self.controller.state, SystemState.STUDYING)
        self.feed(3, closed=True)
        self.assertFalse(self.audio.playing)
        self.feed(.25, closed=True)
        self.assertEqual(self.controller.state, SystemState.DROWSY)
        self.assertTrue(self.audio.playing)
        self.assertEqual(self.controller.wheel_state.rest_count, 1)
        self.feed(2.25)
        self.assertEqual(self.controller.state, SystemState.STUDYING)
        self.assertFalse(self.audio.playing)
        self.assertIn(("swing_stop_return",), self.wheel.commands)

    def test_drowsiness_has_priority_over_low_focus(self):
        self.feed(3, closed=True)
        with patch.object(self.detectors["low_focus"], "update", return_value=True):
            self.detectors["low_focus"].active = True
            self.feed(.25, closed=True)
        self.assertEqual(self.controller.state, SystemState.DROWSY)
        self.assertEqual(self.wheel.commands, [("swing_start",)])

    def test_encoder_completion_commits_the_real_wheel_worker_rotation(self):
        motor = EncoderMotor(step=45)
        wheel = WheelController(motor, self.events, tolerance=.1)
        self.addCleanup(wheel.close)
        self.controller.wheel = wheel
        self.feed(10.25, yaw=35)
        self.assertTrue(wheel.wait_until_idle(1))
        self.controller.tick()
        self.assertEqual(motor.moves, [45])
        self.assertEqual(wheel.position_deg, 45)
        self.assertEqual(self.controller.wheel_state, WheelState(45, 1, 1))
        self.assertIsNone(self.controller.pending_rest_plan)

    def test_drowsy_swing_returns_to_completed_rest_position(self):
        self.rest()
        self.feed(30.25)
        motor = EncoderMotor(step=45)
        wheel = WheelController(motor, self.events, tolerance=.1, initial_position_deg=45)
        self.addCleanup(wheel.close)
        self.controller.wheel = wheel
        self.feed(3.25, closed=True)
        self.assertEqual(self.controller.state, SystemState.DROWSY)
        self.assertTrue(motor.moving.wait(1))
        self.feed(2.25)
        self.assertTrue(wheel.wait_until_idle(1))
        self.assertFalse(self.audio.playing)
        self.assertEqual(wheel.position_deg, 45)
        self.assertEqual(self.controller.wheel_state, WheelState(45, 1, 1))

    def test_absence_stops_alert_and_preserves_rest_position(self):
        self.rest()
        self.feed(30.25)
        self.feed(3.25, closed=True)
        self.controller.presence.absence_timeout_s = .5
        self.controller.presence.face_grace_s = 0
        self.controller.pir_high = False
        self.feed(.75, detected=False)
        self.assertEqual(self.controller.state, SystemState.ABSENT)
        self.assertFalse(self.audio.playing)
        self.assertIn(("swing_stop_return",), self.wheel.commands)
        self.assertNotIn(("return_to_base",), self.wheel.commands)
        self.assertEqual(self.controller.wheel_state, WheelState(45, 1, 1))

    def test_short_capture_gap_does_not_erase_yaw_in_production_controller(self):
        self.feed(9.25, yaw=35)
        self.clock.advance(.75)
        self.observations.put(FaceObservation(self.clock.now(), False))
        self.controller.tick()
        self.assertEqual(self.detectors["low_focus"].yaw.held_s, 9)
        self.feed(1.25, yaw=35)
        self.assertEqual(self.controller.state, SystemState.RESTING)

    def test_closed_ratio_also_enters_rest(self):
        self.feed(30.25)
        for _ in range(6):
            self.feed(2, closed=True)
            self.feed(3)
        self.assertEqual(self.controller.state, SystemState.RESTING)
        self.controller.tick()
        self.assertEqual(self.controller.wheel_state, WheelState(45, 1, 1))
        self.assertNotIn(("swing_start",), self.wheel.commands)

    def test_eight_rest_rotations_reverse_at_the_range_endpoint(self):
        self.controller.rest_cooldown_s = 0
        for count in range(8):
            self.rest()
            self.assertEqual(self.wheel.position_deg, (count + 1) * 45)
            self.feed(30.25)
            self.assertEqual(self.controller.state, SystemState.STUDYING)
        self.assertEqual(self.controller.wheel_state, WheelState(360, 0, -1))
        self.rest()
        self.assertEqual(self.controller.wheel_state, WheelState(315, 1, -1))

    def test_initial_position_sets_a_consistent_direction_and_count(self):
        self.assertEqual(state_at_position(0), WheelState(0, 0, 1))
        self.assertEqual(state_at_position(135), WheelState(135, 3, 1))
        self.assertEqual(state_at_position(360), WheelState(360, 0, -1))
        for invalid in (15, -45, 405, float("nan")):
            with self.assertRaises(RotationLimitError):
                state_at_position(invalid)


class StudyRuntimeTests(unittest.TestCase):
    def test_app_routes_study_to_shared_runtime(self):
        with patch("wheel_light.runtime.main", return_value=0) as run:
            self.assertEqual(main(["--mode", "study", "--no-motor", "--mute"]), 0)
            run.assert_called_once_with(["--no-motor", "--mute"], motor_default=True, study_default=True)

    def test_camera_only_study_mode_does_not_connect_motor_or_audio(self):
        observations = [FaceObservation(step / 4, True, yaw=35) for step in range(42)]
        with patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer") as analyzer, \
                patch("wheel_light.drivers.camera.Picamera2Source") as camera, \
                patch("wheel_light.runtime.AudioPlayer") as audio, \
                patch("wheel_light.runtime.LegoMotorDriver") as motor, \
                self.assertLogs(level="INFO") as logs:
            analyzer.return_value.analyze.side_effect = observations
            self.assertEqual(run_runtime(["--no-motor", "--mute", "--frames", "42", "--interval", "0"],
                                         motor_default=True, study_default=True), 0)
            audio.assert_not_called()
            motor.assert_not_called()
            camera.return_value.close.assert_called_once()
            self.assertTrue(any("STUDYING -> RESTING" in line for line in logs.output))
            self.assertTrue(any("REST_ROTATION_DONE" in line for line in logs.output))

    def test_study_checks_and_closes_motor_and_audio_on_camera_error(self):
        with patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer"), \
                patch("wheel_light.drivers.camera.Picamera2Source") as camera, \
                patch("wheel_light.runtime.AudioPlayer") as audio, \
                patch("wheel_light.runtime.LegoMotorDriver") as motor, \
                patch("wheel_light.runtime.WheelController") as wheel:
            wheel.return_value.position_deg = 0
            cleanup = []
            audio.return_value.stop.side_effect = lambda: cleanup.append("audio")
            wheel.return_value.close.side_effect = lambda: cleanup.append("wheel")
            camera.return_value.read.side_effect = RuntimeError("camera disconnected")
            self.assertEqual(run_runtime([], motor_default=True, study_default=True), 2)
            motor.assert_called_once_with("A", 10)
            wheel.return_value.close.assert_called_once()
            audio.return_value.stop.assert_called()
            audio.return_value.close.assert_called_once()
            self.assertEqual(cleanup, ["audio", "wheel"])

    def test_startup_timeout_releases_camera_and_audio_before_returning_error(self):
        with patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer") as analyzer, \
                patch("wheel_light.drivers.camera.Picamera2Source") as camera, \
                patch("wheel_light.runtime.AudioPlayer") as audio, \
                patch("wheel_light.runtime.LegoMotorDriver", side_effect=MotorTimeout("初回エンコーダー応答待ち")), \
                patch("wheel_light.runtime.WheelController") as wheel:
            self.assertEqual(run_runtime([], motor_default=True, study_default=True), 2)
            camera.return_value.read.assert_not_called()
            camera.return_value.close.assert_called_once()
            analyzer.return_value.close.assert_called_once()
            audio.return_value.close.assert_called_once()
            wheel.assert_not_called()


if __name__ == "__main__":
    unittest.main()
