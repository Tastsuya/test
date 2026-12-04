import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from wheel_light.drivers.face_analyzer import OpenCVFaceAnalyzer
from wheel_light.drivers.face_detector import DnnFaceDetector
from wheel_light.drivers.camera import Picamera2Source


class DnnFaceDetectorTests(unittest.TestCase):
    def detector(self, rows):
        detector = DnnFaceDetector.__new__(DnnFaceDetector)
        detector.cv2 = cv2
        detector.confidence = .7
        detector.net = Mock()
        detector.net.forward.return_value = np.asarray(rows, dtype=np.float64).reshape(1, 1, -1, 7)
        return detector

    def test_confident_boxes_are_scaled_and_invalid_boxes_are_excluded(self):
        detector = self.detector([
            [0, 1, .95, .125, .25, .875, .75],
            [0, 1, .6, .1, .1, .9, .9],  # low confidence
            [0, 1, .99, .5, .5, .51, .51],  # too small
            [0, 1, .99, .9, .1, .1, .9],  # reversed box
            [0, 1, .99, float("nan"), .1, .9, .9],
            [0, 2, .99, .1, .1, .9, .9],  # different class
        ])
        self.assertEqual(detector.detect(np.zeros((480, 640, 3), dtype=np.uint8)),
                         [(80, 120, 480, 240)])

    def test_boxes_are_clipped_to_the_frame(self):
        detector = self.detector([[0, 1, .95, -.1, -.1, 1.1, 1.1]])
        self.assertEqual(detector.detect(np.zeros((480, 640, 3), dtype=np.uint8)),
                         [(0, 0, 640, 480)])

    def test_rgb_and_bgr_cameras_use_the_same_network_input(self):
        detector = self.detector([])
        bgr = np.full((480, 640, 3), (10, 20, 30), dtype=np.uint8)
        detector.detect(bgr, bgr=True)
        bgr_blob = detector.net.setInput.call_args.args[0].copy()
        detector.detect(bgr[:, :, ::-1], bgr=False)
        rgb_blob = detector.net.setInput.call_args.args[0]
        np.testing.assert_array_equal(bgr_blob, rgb_blob)
        np.testing.assert_array_equal(bgr_blob[0, :, 0, 0], [-94, -157, -93])
        self.assertEqual(bgr_blob.shape, (1, 3, 300, 300))

    def test_missing_models_report_an_explicit_error(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(RuntimeError, "DNN face model not found"):
                DnnFaceDetector(model_dir=directory)

    def test_shipped_models_load_and_blank_frame_has_no_face(self):
        detector = DnnFaceDetector()
        self.assertEqual(detector.detect(np.zeros((480, 640, 3), dtype=np.uint8)), [])

    def test_picamera_requests_rgb_byte_order_for_its_rgb_callers(self):
        camera = Mock()
        rgb = np.full((480, 640, 3), (30, 20, 10), dtype=np.uint8)
        camera.capture_array.return_value = rgb
        module = SimpleNamespace(Picamera2=Mock(return_value=camera))
        with patch.dict("sys.modules", {"picamera2": module}):
            source = Picamera2Source()
        # libcamera BGR888 is packed as [R,G,B], despite its format name.
        self.assertEqual(camera.create_video_configuration.call_args.kwargs["main"]["format"], "BGR888")
        detector = self.detector([])
        detector.detect(source.read(), bgr=False)
        np.testing.assert_array_equal(detector.net.setInput.call_args.args[0][0, :, 0, 0], [-94, -157, -93])
        source.close()
        camera.stop.assert_called_once()


class FaceBackendTests(unittest.TestCase):
    def make_analyzer(self, **kwargs):
        # Test real backend selection without repeatedly loading the large LBF model.
        with patch("cv2.face.createFacemarkLBF", return_value=Mock()):
            return OpenCVFaceAnalyzer(**kwargs)

    def test_auto_uses_dnn_without_loading_frontal_cascades(self):
        with patch("wheel_light.drivers.face_detector.DnnFaceDetector"), \
                patch("cv2.CascadeClassifier") as cascade:
            analyzer = self.make_analyzer()
            self.assertEqual(analyzer.face_detector, "dnn")
            cascade.assert_not_called()

    def test_auto_warns_and_uses_haar_if_dnn_cannot_load(self):
        with patch("wheel_light.drivers.face_detector.DnnFaceDetector", side_effect=RuntimeError("missing model")), \
                self.assertLogs("wheel_light.drivers.face_analyzer", level="WARNING"):
            analyzer = self.make_analyzer()
        self.assertEqual(analyzer.face_detector, "haar")

    def test_explicit_dnn_does_not_silently_fall_back(self):
        with patch("wheel_light.drivers.face_detector.DnnFaceDetector", side_effect=RuntimeError("missing model")):
            with self.assertRaisesRegex(RuntimeError, "DNN face detector could not initialize"):
                self.make_analyzer(face_detector="dnn")

    def test_dnn_boxes_reach_landmarks_even_when_haar_would_not_detect(self):
        with patch("wheel_light.drivers.face_detector.DnnFaceDetector") as detector:
            analyzer = self.make_analyzer(face_detector="dnn")
            detector.return_value.detect.return_value = [(100, 80, 160, 200)]
            analyzer.facemark.fit.return_value = (False, [])
            observation = analyzer.analyze(np.zeros((480, 640, 3), dtype=np.uint8), 1)
            self.assertTrue(observation.detected)
            self.assertFalse(observation.pose_valid)
            self.assertIsNone(observation.blink_l)
            np.testing.assert_array_equal(analyzer.facemark.fit.call_args.args[1], [[100, 80, 160, 200]])

    def test_no_dnn_detection_does_not_reuse_an_old_face_box(self):
        with patch("wheel_light.drivers.face_detector.DnnFaceDetector") as detector:
            analyzer = self.make_analyzer(face_detector="dnn")
            detector.return_value.detect.side_effect = [[(100, 80, 160, 200)], []]
            analyzer.facemark.fit.return_value = (False, [])
            self.assertTrue(analyzer.analyze(np.zeros((480, 640, 3), dtype=np.uint8), 1).detected)
            self.assertFalse(analyzer.analyze(np.zeros((480, 640, 3), dtype=np.uint8), 2).detected)
            analyzer.facemark.fit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
