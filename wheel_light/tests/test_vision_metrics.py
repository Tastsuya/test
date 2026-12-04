import csv
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

from wheel_light.core.detectors import ClosedRatioWindow, DrowsyDetector, LowFocusDetector, RestEndDetector
from wheel_light.core.models import DetectorConfig, FaceObservation
from wheel_light.core.vision_metrics import VisionMetrics
from wheel_light.drivers.face_analyzer import (FACE_MODEL_POINTS, POSE_LANDMARKS,
                                               OpenCVFaceAnalyzer, estimate_head_pose)
from wheel_light.tools.metrics_check import main


class PoseTests(unittest.TestCase):
    @staticmethod
    def projected_landmarks(yaw=0, pitch=0, roll=0):
        # Known camera-space rotations and pinhole projection, independent of PnP.
        y, p, r = map(math.radians, (yaw, pitch, roll))
        rx = np.array(((1, 0, 0), (0, math.cos(p), -math.sin(p)), (0, math.sin(p), math.cos(p))))
        ry = np.array(((math.cos(y), 0, math.sin(y)), (0, 1, 0), (-math.sin(y), 0, math.cos(y))))
        rz = np.array(((math.cos(r), -math.sin(r), 0), (math.sin(r), math.cos(r), 0), (0, 0, 1)))
        coordinates = (rz @ ry @ rx @ np.asarray(FACE_MODEL_POINTS).T).T + (0, 0, 600)
        projected = coordinates[:, :2] / coordinates[:, 2:] * 640 + (320, 240)
        landmarks = np.zeros((68, 2))
        landmarks[list(POSE_LANDMARKS)] = projected
        return landmarks

    def test_front_yaw_pitch_and_roll_are_distinct_and_downward_pitch_positive(self):
        for angles in ((0, 0, 0), (35, 0, 0), (-35, 0, 0), (0, 35, 0),
                       (0, -35, 0), (0, 0, 20), (-30, 25, -10)):
            with self.subTest(angles=angles):
                result = estimate_head_pose(self.projected_landmarks(*angles), (480, 640, 3))
                self.assertIsNotNone(result)
                for actual, expected in zip(result, angles):
                    self.assertAlmostEqual(actual, expected, places=3)

    def test_invalid_or_inconsistent_landmarks_do_not_become_frontal_pose(self):
        self.assertIsNone(estimate_head_pose(np.zeros((68, 2)), (480, 640, 3)))
        self.assertIsNone(estimate_head_pose(np.full((68, 2), float("nan")), (480, 640, 3)))
        self.assertIsNone(estimate_head_pose(self.projected_landmarks(), None))
        points = self.projected_landmarks()
        points[30] += (150, 150)
        self.assertIsNone(estimate_head_pose(points, (480, 640, 3)))

    def test_failed_solver_returns_unknown(self):
        with patch("cv2.solvePnP", return_value=(False, None, None)):
            self.assertIsNone(estimate_head_pose(self.projected_landmarks(), (480, 640, 3)))

    def test_opencv_analyzer_passes_measured_pose_alongside_eye_scores(self):
        import cv2
        analyzer = OpenCVFaceAnalyzer.__new__(OpenCVFaceAnalyzer)
        analyzer.face_detector = "haar"
        analyzer.cv2 = cv2
        analyzer.detector = Mock()
        analyzer.detector.detectMultiScale.return_value = [(100, 100, 200, 200)]
        analyzer.contrast = cv2.createCLAHE()
        analyzer.facemark = Mock()
        analyzer.ear_closed, analyzer.ear_open = .18, .24
        points = self.projected_landmarks(yaw=35)
        eyelids = np.array(((0, 0), (6, -1), (18, -1), (24, 0), (18, 1), (6, 1)))
        left, right = points[36].copy(), points[45].copy()
        points[36:42] = left + eyelids
        points[42:48] = right - (24, 0) + eyelids
        analyzer.facemark.fit.return_value = (True, np.array([points]))
        obs = analyzer.analyze(np.zeros((480, 640, 3), dtype=np.uint8), 0)
        self.assertTrue(obs.pose_valid)
        self.assertAlmostEqual(obs.yaw, 35, places=3)
        self.assertGreater(obs.blink_l, .6)
        self.assertGreater(obs.blink_r, .6)
        with patch("wheel_light.drivers.face_analyzer.estimate_head_pose", return_value=None):
            unknown = analyzer.analyze(np.zeros((480, 640, 3), dtype=np.uint8), 1)
        self.assertFalse(unknown.pose_valid)
        self.assertIsNotNone(unknown.blink_l)

    def test_dnn_box_and_lbf_pose_can_feed_sideways_focus_detection(self):
        analyzer = OpenCVFaceAnalyzer.__new__(OpenCVFaceAnalyzer)
        import cv2
        analyzer.cv2 = cv2
        analyzer.face_detector = "dnn"
        analyzer.dnn_detector = Mock()
        analyzer.dnn_detector.detect.return_value = [(200, 150, 200, 200)]
        analyzer.ear_closed, analyzer.ear_open = .18, .24
        analyzer.facemark = Mock()
        analyzer.facemark.fit.return_value = (True, np.array([self.projected_landmarks(yaw=35)]))
        monitor = VisionMetrics(DetectorConfig())
        frame = np.zeros((480, 640, 3), dtype=np.uint8)
        for step in range(41):
            observation = analyzer.analyze(frame, step / 4)
            sample = monitor.update(observation)
        self.assertTrue(observation.pose_valid)
        self.assertAlmostEqual(observation.yaw, 35, places=3)
        self.assertEqual(sample["yaw_s"], 10)
        self.assertEqual(sample["low_focus"], 1)
        self.assertIn("LOW_FOCUS_YAW", sample["reason"])


class MetricsTests(unittest.TestCase):
    def test_drowsy_requires_measured_frontal_pose(self):
        monitor = VisionMetrics(DetectorConfig())
        for step in range(17):
            sample = monitor.update(FaceObservation(step / 4, True, .8, .8, pose_valid=False))
        self.assertEqual(sample["drowsy"], 0)
        self.assertIsNone(sample["yaw_deg"])
        self.assertIn("POSE_UNKNOWN", sample["reason"])
        for step in range(17, 30):
            sample = monitor.update(FaceObservation(step / 4, True, .8, .8))
        self.assertEqual(sample["drowsy"], 1)
        self.assertIn("DROWSY_CLOSED", sample["reason"])

    def test_looking_down_does_not_start_closed_eye_drowsiness(self):
        monitor = VisionMetrics(DetectorConfig())
        for step in range(17):
            sample = monitor.update(FaceObservation(step / 4, True, .8, .8, pitch=35))
        self.assertEqual(sample["drowsy"], 0)
        self.assertEqual(sample["closed_s"], 0)
        self.assertIn("DROWSY_POSE_REJECTED", sample["reason"])

    def test_capture_gap_cannot_complete_drowsy_wake_or_rest_hold(self):
        monitor = VisionMetrics(DetectorConfig(rest_end_hold_s=2, yaw_hold_s=2))
        for t in (0, .25, .5, .75, 10):
            sample = monitor.update(FaceObservation(t, True, .8, .8))
        self.assertEqual(sample["drowsy"], 0)
        self.assertEqual(sample["closed_s"], 0)
        self.assertIn("FRAME_GAP", sample["reason"])
        for t in (10.25, 10.5, 20):
            sample = monitor.update(FaceObservation(t, True, .1, .1))
        self.assertEqual(sample["awake"], 0)
        self.assertEqual(sample["rest_end"], 0)
        for t in (20.25, 20.5, 30):
            sample = monitor.update(FaceObservation(t, True, .1, .1, yaw=35))
        self.assertEqual(sample["low_focus"], 0)
        # Existing yaw evidence survives a sub-timeout capture gap, without
        # adding any of the missing time or completing the hold.
        self.assertEqual(sample["yaw_s"], .25)

    def test_one_unknown_frame_with_slow_capture_keeps_yaw_and_can_reach_ten_seconds(self):
        for missing in (FaceObservation(9.75, False),
                        FaceObservation(9.75, True, pose_valid=False)):
            with self.subTest(detected=missing.detected):
                monitor = VisionMetrics(DetectorConfig())
                for step in range(37):
                    sample = monitor.update(FaceObservation(step / 4, True, yaw=35))
                self.assertEqual(sample["yaw_s"], 9)
                sample = monitor.update(missing)
                self.assertEqual(sample["yaw_s"], 9)
                self.assertEqual(sample["low_focus"], 0)
                self.assertEqual(sample["yaw_status"], "HOLD_UNKNOWN")
                self.assertIn("FRAME_GAP", sample["reason"])
                self.assertEqual(sample["frame_dt_s"], .75)
                sample = monitor.update(FaceObservation(10, True, yaw=35))
                self.assertEqual(sample["yaw_s"], 9)
                for t in (10.25, 10.5, 10.75):
                    sample = monitor.update(FaceObservation(t, True, yaw=35))
                    self.assertEqual(sample["low_focus"], 0)
                sample = monitor.update(FaceObservation(11, True, yaw=35))
                self.assertEqual(sample["yaw_s"], 10)
                self.assertEqual(sample["low_focus"], 1)
                self.assertIn("LOW_FOCUS_YAW", sample["reason"])

    def test_unknown_eyes_do_not_interrupt_measured_yaw(self):
        monitor = VisionMetrics(DetectorConfig(yaw_hold_s=1))
        for step in range(5):
            sample = monitor.update(FaceObservation(step / 4, True, None, None, yaw=35))
        self.assertEqual(sample["eyes"], "unknown")
        self.assertEqual(sample["yaw_s"], 1)
        self.assertEqual(sample["low_focus"], 1)

    def test_slow_valid_frame_preserves_yaw_but_missing_interval_is_not_counted(self):
        monitor = VisionMetrics(DetectorConfig(yaw_hold_s=1))
        for t in (0, .25, .5, .75):
            sample = monitor.update(FaceObservation(t, True, yaw=35))
        sample = monitor.update(FaceObservation(2, True, yaw=35))
        self.assertEqual(sample["yaw_s"], .75)
        self.assertEqual(sample["low_focus"], 0)
        sample = monitor.update(FaceObservation(2.25, True, yaw=35))
        self.assertEqual(sample["yaw_s"], 1)
        self.assertEqual(sample["low_focus"], 1)

    def test_unknown_timeout_and_frontal_return_still_reset_yaw(self):
        monitor = VisionMetrics(DetectorConfig(yaw_hold_s=1))
        for step in range(5):
            monitor.update(FaceObservation(step / 4, True, yaw=35))
        sample = monitor.update(FaceObservation(11, False))
        self.assertEqual(sample["yaw_s"], 1)  # exactly 10s since last valid pose
        sample = monitor.update(FaceObservation(11.25, False))
        self.assertEqual(sample["yaw_s"], 0)
        self.assertEqual(sample["yaw_status"], "RESET_LOST")
        for t in (11.5, 11.75, 12):
            sample = monitor.update(FaceObservation(t, True, yaw=35))
        self.assertEqual(sample["yaw_s"], .5)
        sample = monitor.update(FaceObservation(12.25, True, yaw=29))
        self.assertEqual(sample["yaw_s"], 0)
        self.assertEqual(sample["yaw_status"], "RESET_FRONT")

    def test_backward_timestamp_clears_yaw_history(self):
        monitor = VisionMetrics(DetectorConfig())
        for t in (5, 5.25, 5.5):
            monitor.update(FaceObservation(t, True, yaw=35))
        sample = monitor.update(FaceObservation(1, True, yaw=35))
        self.assertEqual(sample["yaw_s"], 0)
        self.assertEqual(sample["low_focus"], 0)
        self.assertIn("FRAME_GAP", sample["reason"])

    def test_first_missing_frame_after_long_gap_reports_timeout_reset(self):
        monitor = VisionMetrics(DetectorConfig())
        for t in (0, .25, .5):
            monitor.update(FaceObservation(t, True, yaw=35))
        sample = monitor.update(FaceObservation(11, False))
        self.assertEqual(sample["yaw_s"], 0)
        self.assertEqual(sample["yaw_status"], "RESET_LOST")
        self.assertEqual(sample["low_focus"], 0)

    def test_custom_capture_gap_excludes_unobserved_yaw_time(self):
        monitor = VisionMetrics(DetectorConfig(), max_gap_s=.25)
        for t in (0, .25):
            monitor.update(FaceObservation(t, True, yaw=35))
        sample = monitor.update(FaceObservation(.6, True, yaw=35))
        self.assertEqual(sample["yaw_s"], .25)
        self.assertIn("FRAME_GAP", sample["reason"])

    def test_shared_yaw_timer_does_not_count_a_gap_without_an_unknown_frame(self):
        focus = LowFocusDetector(DetectorConfig(yaw_hold_s=1))
        for t in (0, .25, .5):
            focus.update(t, FaceObservation(t, True, yaw=35), False)
        self.assertFalse(focus.update(3, FaceObservation(3, True, yaw=35), False))
        self.assertEqual(focus.yaw.held_s, .5)
        focus.update(3.25, FaceObservation(3.25, True, yaw=35), False)
        self.assertTrue(focus.update(3.5, FaceObservation(3.5, True, yaw=35), False))

    def test_low_focus_ratio_needs_valid_data_and_strictly_exceeds_limit(self):
        monitor = VisionMetrics(DetectorConfig(min_fill_s=30))
        for step in range(120):
            sample = monitor.update(FaceObservation(step / 4, True, .8, .8))
        self.assertEqual(sample["low_focus"], 0)
        sample = monitor.update(FaceObservation(30, True, .8, .8))
        self.assertEqual(sample["low_focus"], 1)
        self.assertIn("LOW_FOCUS_CLOSED_RATIO", sample["reason"])
        window = ClosedRatioWindow()
        for step in range(401):
            window.add(step / 10, step in range(1, 61))
        self.assertAlmostEqual(window.ratio(), .15)

    def test_face_loss_preserves_history_but_does_not_create_a_focus_candidate(self):
        focus = LowFocusDetector(DetectorConfig(yaw_hold_s=1))
        for t in (0, .25, .5, .75):
            focus.update(t, FaceObservation(t, True, yaw=35), False)
        self.assertFalse(focus.update(1, FaceObservation(1, False), None))
        self.assertFalse(focus.update(2, FaceObservation(2, False), None))
        self.assertEqual(focus.window.fill_s(), .75)
        self.assertEqual(focus.yaw.held_s, .75)
        self.assertFalse(focus.update(2.25, FaceObservation(2.25, True, yaw=35), False))
        self.assertTrue(focus.update(2.5, FaceObservation(2.5, True, yaw=35), False))
        self.assertEqual(focus.yaw.held_s, 1)

    def test_window_expires_during_missing_face_and_clips_boundary_interval(self):
        window = ClosedRatioWindow(window_s=1)
        window.add(0, False)
        window.add(.5, True)
        window.add(1, False)
        window.pause(1.25)
        self.assertAlmostEqual(window.fill_s(), .75)
        self.assertAlmostEqual(window.ratio(), 1 / 3)
        window.pause(3)
        self.assertEqual(window.fill_s(), 0)
        self.assertEqual(window.ratio(), 0)

    def test_pose_unknown_blocks_rest_end_and_model_assist_and_resets_prone(self):
        rest = RestEndDetector(hold_s=1)
        invalid = FaceObservation(0, True, pose_valid=False)
        for t in (0, 1, 2):
            self.assertFalse(rest.update(t, invalid, False))
        detector = DrowsyDetector(model_mode="assist", model_hold_s=1)
        for t in (0, 1, 2):
            self.assertFalse(detector.update(t, invalid, False, False, model_score=1))
        detector = DrowsyDetector(DetectorConfig(prone_hold_s=1))
        detector.update(0, FaceObservation(0, True, pitch=35), False, False)
        detector.update(.25, FaceObservation(.25, False), None, False)
        self.assertTrue(detector.update(1.25, FaceObservation(1.25, False), None, False))
        self.assertFalse(detector.update(1.5, FaceObservation(1.5, True), False, False))

    def test_camera_only_does_not_infer_prone_without_pir(self):
        monitor = VisionMetrics(DetectorConfig(prone_hold_s=1))
        monitor.update(FaceObservation(0, True, pitch=35))
        for step in range(1, 12):
            sample = monitor.update(FaceObservation(step / 4, False))
        self.assertEqual(sample["drowsy"], 0)
        self.assertIsNone(sample["pitch_deg"])
        self.assertIn("NO_FACE", sample["reason"])


class MetricsCommandTests(unittest.TestCase):
    def test_brief_reset_is_logged_even_between_regular_console_reports(self):
        with patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer") as analyzer, \
                patch("wheel_light.drivers.camera.Picamera2Source"), \
                self.assertLogs("wheel_light.tools.metrics_check", level="INFO") as logs:
            analyzer.return_value.analyze.side_effect = [
                FaceObservation(0, True, yaw=35),
                FaceObservation(.25, True, yaw=35),
                FaceObservation(.5, True, yaw=29),
            ]
            self.assertEqual(main(["--frames", "3", "--interval", "0"]), 0)
        self.assertTrue(any("YAW_RESET: RESET_FRONT" in line for line in logs.output))
        self.assertTrue(any("yaw=29.0" in line for line in logs.output))

    def test_csv_records_unknown_as_empty_and_closes_camera_on_interruption(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metrics.csv"
            with patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer") as analyzer, \
                    patch("wheel_light.drivers.camera.Picamera2Source") as camera:
                analyzer.return_value.analyze.side_effect = [
                    FaceObservation(0, True, .8, .8, pitch=15),
                    FaceObservation(.25, True, None, None, pose_valid=False),
                ]
                camera.return_value.read.side_effect = [object(), object(), KeyboardInterrupt()]
                self.assertEqual(main(["--log-metrics", str(path), "--interval", "0"]), 0)
                analyzer.return_value.close.assert_called_once()
                camera.return_value.close.assert_called_once()
            with path.open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["pitch_deg"], "15")
            self.assertEqual(rows[1]["eyes"], "unknown")
            self.assertEqual(rows[1]["pitch_deg"], "")
            self.assertEqual(rows[1]["blink_l"], "")

    def test_existing_csv_is_preserved_before_camera_opens(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metrics.csv"
            path.write_text("previous metrics\n")
            with patch("wheel_light.drivers.camera.Picamera2Source") as camera:
                self.assertEqual(main(["--log-metrics", str(path)]), 2)
                camera.assert_not_called()
            self.assertEqual(path.read_text(), "previous metrics\n")

    def test_camera_failure_closes_analyzer_and_csv(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer") as analyzer, \
                    patch("wheel_light.drivers.camera.Picamera2Source", side_effect=RuntimeError("camera unavailable")):
                self.assertEqual(main(["--log-metrics", str(Path(directory) / "metrics.csv")]), 2)
                analyzer.return_value.close.assert_called_once()

    def test_preview_q_exits_and_closes_window_and_camera(self):
        with patch.dict("os.environ", {"DISPLAY": ":test"}), \
                patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer") as analyzer, \
                patch("wheel_light.drivers.camera.Picamera2Source") as camera, \
                patch("cv2.imshow") as show, patch("cv2.waitKey", return_value=ord("q")), \
                patch("cv2.destroyAllWindows") as close_windows:
            analyzer.return_value.analyze.return_value = FaceObservation(0, True)
            camera.return_value.read.return_value = np.zeros((480, 640, 3), dtype=np.uint8)
            self.assertEqual(main(["--debug-preview"]), 0)
            show.assert_called_once()
            close_windows.assert_called_once()
            camera.return_value.read.assert_called_once()
            camera.return_value.close.assert_called_once()

    def test_headless_preview_reports_error_before_opening_camera(self):
        with patch.dict("os.environ", {}, clear=True), \
                patch("wheel_light.drivers.camera.Picamera2Source") as camera:
            self.assertEqual(main(["--debug-preview"]), 2)
            camera.assert_not_called()


if __name__ == "__main__":
    unittest.main()
