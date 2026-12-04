import io
import unittest
from unittest.mock import patch

from wheel_light.core.models import FaceObservation
from wheel_light.tools.face_check import main


class FaceCheckTests(unittest.TestCase):
    def run_check(self, observations, *options):
        output = io.StringIO()
        with patch("sys.argv", ["face_check", "--frames", str(len(observations)),
                                "--interval", "0", *options]), \
                patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer") as analyzer, \
                patch("wheel_light.drivers.camera.Picamera2Source") as camera, \
                patch("sys.stdout", output):
            analyzer.return_value.analyze.side_effect = observations
            result = main()
            analyzer.return_value.close.assert_called_once()
            camera.return_value.close.assert_called_once()
        self.assertEqual(result, 0)
        return output.getvalue()

    def test_unknown_is_distinct_from_sleep_awake_and_no_face(self):
        output = self.run_check([
            FaceObservation(0, True, .8, .8),
            FaceObservation(.1, True, None, None),
            FaceObservation(.2, True, 0, 0),
            FaceObservation(.3, False),
        ])
        self.assertEqual(output.splitlines(), ["sleep", "unknown", "awake", "none"])

    def test_details_support_unknown_scores(self):
        output = self.run_check([FaceObservation(0, True, None, None)], "--details")
        self.assertIn("blink_l=unknown blink_r=unknown", output)

    def test_details_show_eyelid_opening(self):
        output = self.run_check([
            FaceObservation(0, True, 0, 0, ear_l=.31, ear_r=.29),
        ], "--details")
        self.assertIn("ear_l=0.310 ear_r=0.290", output)

    def test_unknown_pose_is_not_displayed_as_zero_degrees(self):
        output = self.run_check([FaceObservation(0, True, pose_valid=False)], "--details")
        self.assertIn("yaw=unknown pitch=unknown roll=unknown", output)

    def test_summary_reports_face_detection_rate(self):
        output = self.run_check([
            FaceObservation(0, True, 0, 0), FaceObservation(.1, False),
        ], "--details")
        self.assertIn("1/2 frames detected (50.0%); none=1", output)

    def test_camera_is_not_opened_when_model_cannot_load(self):
        with patch("sys.argv", ["face_check"]), \
                patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer", side_effect=RuntimeError("model missing")), \
                patch("wheel_light.drivers.camera.Picamera2Source") as camera, \
                patch("sys.stderr", io.StringIO()):
            self.assertEqual(main(), 2)
            camera.assert_not_called()

    def test_analyzer_is_closed_when_camera_cannot_open(self):
        with patch("sys.argv", ["face_check"]), \
                patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer") as analyzer, \
                patch("wheel_light.drivers.camera.Picamera2Source", side_effect=RuntimeError("camera unavailable")), \
                patch("sys.stderr", io.StringIO()):
            self.assertEqual(main(), 2)
            analyzer.return_value.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
