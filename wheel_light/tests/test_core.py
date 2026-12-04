import queue
import unittest

from wheel_light.core.clock import FakeClock
from wheel_light.core.config import ConfigError, load_config
from wheel_light.core.detectors import (ClosedRatioWindow, DrowsyDetector, EyeStateFilter,
                                         LowFocusDetector, RestEndDetector, WakeDetector)
from wheel_light.core.lock_plan import LockAction, LockPlanner, TagFilter
from wheel_light.core.models import DetectorConfig, FaceObservation, LockState, WheelState
from wheel_light.core.presence_judge import PresenceJudge
from wheel_light.core.rotation_plan import RotationLimitError, plan_rest


class CoreTests(unittest.TestCase):
    def test_rotation_reverses_after_eight(self):
        state = WheelState()
        for _ in range(8):
            plan = plan_rest(state)
            state = plan.new_state
        self.assertEqual(state.position_deg, 360)
        self.assertEqual(state.direction, -1)
        self.assertEqual(state.rest_count, 0)
        for _ in range(8):
            state = plan_rest(state).new_state
        self.assertEqual(state.position_deg, 0)
        self.assertEqual(state.direction, 1)
        with self.assertRaises(RotationLimitError):
            plan_rest(WheelState(0, 0, -1))

    def test_eye_hysteresis(self):
        eyes = EyeStateFilter()
        self.assertFalse(eyes.update(.5, .5))
        self.assertTrue(eyes.update(.6, .6))
        self.assertTrue(eyes.update(.5, .5))
        self.assertFalse(eyes.update(.4, .4))

    def test_closed_window_ignores_long_gap(self):
        window = ClosedRatioWindow()
        window.add(0, False)
        window.add(1, True)
        window.add(10, True)
        self.assertEqual(window.fill_s(), 1.0)
        self.assertEqual(window.ratio(), 1.0)

    def test_unknown_eyes_clear_previous_state(self):
        eyes = EyeStateFilter()
        self.assertTrue(eyes.update(.8, .8))
        self.assertIsNone(eyes.update(None, None))
        self.assertIsNone(eyes.update(.5, .5))
        self.assertFalse(eyes.update(.1, .1))
        self.assertIsNone(eyes.update(.1, None))

    def test_unknown_eyes_do_not_complete_wake_or_rest(self):
        obs = FaceObservation(0, True, None, None)
        for detector in (WakeDetector(2), RestEndDetector(2)):
            detector.update(0, obs, False)
            self.assertFalse(detector.update(1, obs, None))
            self.assertFalse(detector.update(2, obs, False))
            self.assertTrue(detector.update(4, obs, False))

    def test_unknown_eyes_do_not_count_as_open_in_closed_ratio(self):
        focus = LowFocusDetector(DetectorConfig())
        obs = FaceObservation(0, True)
        focus.update(0, obs, True)
        focus.update(.25, obs, True)
        focus.update(.5, obs, None)
        focus.update(.75, obs, False)
        # Unknown time contributes neither open nor closed time; valid history stays.
        self.assertEqual(focus.window.fill_s(), .25)
        self.assertEqual(focus.window.ratio(), 1)

    def test_presence_boundary(self):
        judge = PresenceJudge(120, 10)
        judge.update(0, False, None)
        self.assertFalse(judge.absent_confirmed)
        judge.update(120, False, None)
        self.assertTrue(judge.absent_confirmed)
        judge.update(121, True, None)
        self.assertTrue(judge.present)
        self.assertFalse(judge.absent_confirmed)

    def test_drowsy_and_wake(self):
        detector = DrowsyDetector(DetectorConfig(drowsy_closed_s=3))
        obs = FaceObservation(0, True, .8, .8)
        detector.update(0, obs, True, False)
        detector.update(2.9, obs, True, False)
        self.assertFalse(detector.active)
        detector.update(3, obs, True, False)
        self.assertTrue(detector.active)
        wake = WakeDetector(2)
        open_obs = FaceObservation(4, True, 0, 0)
        wake.update(4, open_obs, False)
        wake.update(6, open_obs, False)
        self.assertTrue(wake.active)

    def test_tag_and_lock(self):
        tags = TagFilter([[1, 2, 3, 4, 5]], 3)
        self.assertFalse(tags.accept([0, 2, 3, 4, 5], 0))
        self.assertTrue(tags.accept([1, 2, 3, 4, 5], 0))
        self.assertFalse(tags.accept([1, 2, 3, 4, 5], 1))
        self.assertEqual(LockPlanner.decide(LockState.OPEN, True), LockAction.LOCK)
        self.assertEqual(LockPlanner.decide(LockState.LOCKED, True), LockAction.UNLOCK)
        self.assertEqual(LockPlanner.decide(LockState.FAULT, True), LockAction.NONE)

    def test_config(self):
        config = load_config("/home/sozo/wheel_light/config.ini")
        self.assertEqual(config.raw.getint("wheel", "gondolas"), 8)
        self.assertEqual(config.raw.get("drowsy_model", "mode"), "assist")
        self.assertTrue(config.raw.getboolean("drowsy_model", "auto_train"))

    def test_fake_clock(self):
        clock = FakeClock()
        clock.advance(2.5)
        self.assertEqual(clock.now(), 2.5)


if __name__ == "__main__":
    unittest.main()
