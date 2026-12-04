from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from wheel_light.core.config import load_config, make_detector_config
from wheel_light.core.eye_calibration import estimate_ear_thresholds
from wheel_light.core.models import FaceObservation
from wheel_light.core.vision_metrics import VisionMetrics, status_lines
from wheel_light.drivers.face_analyzer import OpenCVFaceAnalyzer
from wheel_light.tools.eye_calibrate import collect_samples, main


ROOT = Path(__file__).resolve().parents[1]


class EyeCalibrationTests(unittest.TestCase):
    def test_calibration_recovers_closed_eyes_above_default_ear_threshold(self):
        opened = [(.33 + i * .0005, .32 + i * .0005) for i in range(20)]
        closed = [(.23 + i * .0005, .22 + i * .0005) for i in range(20)]
        analyzer = OpenCVFaceAnalyzer.__new__(OpenCVFaceAnalyzer)
        analyzer.ear_closed, analyzer.ear_open = .18, .24
        monitor = VisionMetrics(make_detector_config(load_config(ROOT / "config.ini")))
        for step in range(17):
            score = analyzer._blink_score(.23)
            sample = monitor.update(FaceObservation(step / 4, True, score, score))
        self.assertEqual(sample["eyes"], "open")
        self.assertEqual(sample["drowsy"], 0)

        analyzer.ear_closed, analyzer.ear_open = estimate_ear_thresholds(opened, closed)
        for step in range(17, 34):
            sample = monitor.update(FaceObservation(step / 4, True,
                                                    analyzer._blink_score(.23), analyzer._blink_score(.22)))
        self.assertEqual(sample["eyes"], "closed")
        self.assertEqual(sample["drowsy"], 1)
        for step in range(34, 44):
            sample = monitor.update(FaceObservation(step / 4, True,
                                                    analyzer._blink_score(.33), analyzer._blink_score(.32)))
        self.assertEqual(sample["eyes"], "open")
        self.assertEqual(sample["awake"], 1)

    def test_indistinguishable_reversed_asymmetric_or_sparse_samples_are_rejected(self):
        for opened, closed in (([(.25, .25)] * 20, [(.25, .25)] * 20),
                               ([(.22, .22)] * 20, [(.30, .30)] * 20),
                               ([(.30, .20)] * 20, [(.23, .15)] * 20),
                               ([(.30, .30)] * 10, [(.15, .15)] * 20),
                               ([(float("nan"), .30)] * 20, [(.15, .15)] * 20)):
            with self.subTest(opened=opened[0], closed=closed[0]):
                with self.assertRaises(ValueError):
                    estimate_ear_thresholds(opened, closed)

    def test_one_blink_or_one_bad_fit_does_not_choose_thresholds(self):
        opened = [(.31, .32)] * 19 + [(.10, .11)]
        closed = [(.19, .20)] * 19 + [(.35, .36)]
        close, open_ = estimate_ear_thresholds(opened, closed)
        self.assertTrue(.20 < close < open_ < .31)

    def test_collector_excludes_missing_eyes_and_nonfrontal_pose(self):
        clock = [0.0]
        def sleep(seconds):
            clock[0] += seconds
        analyzer = Mock()
        sequence = [FaceObservation(0, False),
                    FaceObservation(1, True, ear_l=None, ear_r=.2),
                    FaceObservation(2, True, ear_l=.2, ear_r=.2, pose_valid=False),
                    FaceObservation(3, True, yaw=35, ear_l=.2, ear_r=.2),
                    FaceObservation(4, True, pitch=40, ear_l=.2, ear_r=.2),
                    FaceObservation(5, True, ear_l=.2, ear_r=.21)]
        analyzer.analyze.side_effect = sequence + [sequence[-1]] * 100
        with patch("builtins.input", return_value=""), \
                patch("wheel_light.tools.eye_calibrate.time.monotonic", side_effect=lambda: clock[0]), \
                patch("wheel_light.tools.eye_calibrate.time.sleep", side_effect=sleep):
            samples = collect_samples(Mock(), analyzer, False, .5, "閉眼")
        self.assertGreater(len(samples), 0)
        self.assertTrue(all(sample == (.2, .21) for sample in samples))

    def test_cli_preserves_rest_settings_and_loads_saved_calibration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "eyes.ini"
            camera, analyzer = Mock(), Mock()
            with patch("wheel_light.drivers.camera.Picamera2Source", return_value=camera), \
                    patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer", return_value=analyzer), \
                    patch("wheel_light.tools.eye_calibrate.collect_samples",
                          side_effect=[[ (.32, .33)] * 20, [(.22, .23)] * 20]):
                self.assertEqual(main(["--config", str(ROOT / "config.rest-timeout-test.ini"),
                                       "--output", str(path)]), 0)
            config = load_config(path)
            self.assertEqual(config.raw.getfloat("rest", "max_s"), 15)
            self.assertEqual(config.raw.getfloat("rest", "cooldown_s"), 0)
            self.assertGreater(config.raw.getfloat("blink", "ear_closed"), .23)
            self.assertLess(config.raw.getfloat("blink", "ear_open"), .32)
            camera.close.assert_called_once()
            analyzer.close.assert_called_once()
            original = path.read_text()
            self.assertEqual(main(["--output", str(path)]), 2)
            self.assertEqual(path.read_text(), original)

    def test_failed_calibration_releases_camera_and_does_not_save(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "eyes.ini"
            camera, analyzer = Mock(), Mock()
            with patch("wheel_light.drivers.camera.Picamera2Source", return_value=camera), \
                    patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer", return_value=analyzer), \
                    patch("wheel_light.tools.eye_calibrate.collect_samples", return_value=[(.25, .25)] * 20):
                self.assertEqual(main(["--output", str(path)]), 2)
            self.assertFalse(path.exists())
            camera.close.assert_called_once()
            analyzer.close.assert_called_once()

    def test_status_includes_raw_eye_measurements(self):
        monitor = VisionMetrics(make_detector_config(load_config(ROOT / "config.ini")))
        sample = monitor.update(FaceObservation(0, True, ear_l=.231, ear_r=.225))
        self.assertIn("ear_l=0.231 ear_r=0.225", " / ".join(status_lines(sample)))
        sample = monitor.update(FaceObservation(.25, False))
        self.assertIn("ear_l=unknown ear_r=unknown", " / ".join(status_lines(sample)))


if __name__ == "__main__":
    unittest.main()
