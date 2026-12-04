import json
from pathlib import Path
import queue
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from wheel_light.app import main
from wheel_light.core.clock import FakeClock
from wheel_light.core.config import load_config
from wheel_light.core.drowsy_alert import DrowsyAudioAlert
from wheel_light.core.models import DetectorConfig, FaceObservation, SystemState
from wheel_light.drivers.drowsy_model import (DrowsyModel, ModelInference,
                                             attach_prediction, prepare_model)
from wheel_light.drivers.sim import SimAudio, SimWheel
from wheel_light.photos import LABELS, Photo, check_counts, photo_directory, scan_photos, split_photos
from wheel_light.runtime import build_study_controller, main as run_runtime
from wheel_light.training import maybe_train, train

ROOT = Path(__file__).resolve().parents[1]


class PhotoDatasetTests(unittest.TestCase):
    def test_labels_nested_files_digest_and_config_relative_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = [root / label / "set01/nested/IMG_001.JPG" for label in LABELS]
            for path in paths:
                path.parent.mkdir(parents=True)
                path.write_bytes(b"photo")
            (root / "awake/ignored.txt").write_text("ignored")
            photos, digest = scan_photos(root)
            self.assertEqual([p.label for p in photos], [0, 1, 2])
            self.assertEqual({p.group for p in photos}, {"set01"})
            self.assertEqual(check_counts(photos, 1), dict.fromkeys(LABELS, 1))
            with self.assertRaisesRegex(ValueError, "写真不足"):
                check_counts(photos, 30)
            paths[0].write_bytes(b"changed")
            self.assertNotEqual(scan_photos(root)[1], digest)
            config = load_config(ROOT / "config.ini")
            config.path = root / "config.ini"
            self.assertEqual(photo_directory(config), root / "data/photos")

    def test_same_session_is_never_split_even_across_labels(self):
        photos = [Photo(Path("%s/%s/%d.jpg" % (label, group, i)), label, group)
                  for label in range(3) for group in ("set01", "set02", "set03") for i in range(3)]
        training, validation = split_photos(photos)
        self.assertFalse({photos[i].group for i in training} & {photos[i].group for i in validation})
        self.assertEqual({photos[i].label for i in validation}, {0, 1, 2})
        with self.assertRaisesRegex(ValueError, "撮影単位"):
            split_photos([p for p in photos if p.group == "set01"])

    def test_external_symlinks_are_not_read(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "outside.jpg").write_bytes(b"outside")
            (root / "photos/awake").mkdir(parents=True)
            (root / "photos/awake/link.jpg").symlink_to(root / "outside.jpg")
            with self.assertRaisesRegex(ValueError, "リンク"):
                scan_photos(root / "photos")

    def test_flat_photos_and_distinct_sessions_per_class_can_be_split(self):
        for prefix in ("file:", "set-"):
            photos = [Photo(Path("%d/%d.jpg" % (label, i)), label, "%s%d-%d" % (prefix, label, i))
                      for label in range(3) for i in range(2)]
            training, validation = split_photos(photos)
            self.assertEqual({photos[i].label for i in training}, {0, 1, 2})
            self.assertEqual({photos[i].label for i in validation}, {0, 1, 2})


class ModelIntegrationTests(unittest.TestCase):
    def test_root_entry_uses_same_training_and_runtime(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("wheel_light_root_entry", ROOT.parent / "main.py")
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        self.assertIs(entry.main, main)

    def test_full_mode_connects_worker_and_closes_it(self):
        from wheel_light.app import _full_main
        controller, worker = Mock(), Mock()
        controller.shutdown_requested = False
        controller.tick.side_effect = lambda: setattr(controller, "shutdown_requested", True)
        inputs = tuple(Mock() for _ in range(5))
        with patch("wheel_light.app.prepare_model", return_value=worker), \
                patch("wheel_light.app.build_controller", return_value=(controller, queue.Queue(), queue.Queue(), [])), \
                patch("wheel_light.app.start_real_inputs", return_value=inputs) as start:
            self.assertEqual(_full_main([]), 0)
            self.assertIs(start.call_args.kwargs["model_worker"], worker)
            worker.close.assert_called_once()
            for resource in inputs[1:]:
                resource.close.assert_called_once()

    def test_full_mode_releases_worker_when_camera_startup_fails(self):
        from wheel_light.app import _full_main
        worker, resource = Mock(), Mock()
        with patch("wheel_light.app.prepare_model", return_value=worker), \
                patch("wheel_light.app.build_controller", return_value=(Mock(), queue.Queue(), queue.Queue(), [resource])), \
                patch("wheel_light.app.start_real_inputs", side_effect=RuntimeError("camera failed")):
            with self.assertRaisesRegex(RuntimeError, "camera failed"):
                _full_main([])
        worker.close.assert_called_once()
        resource.close.assert_called_once()

    def test_model_causes_study_drowsiness_and_keeps_existing_wake(self):
        config = load_config(ROOT / "config.ini")
        config.raw.set("rest", "cooldown_s", "10000")
        events, observations, audio, clock = queue.Queue(), queue.Queue(), SimAudio(), FakeClock()
        wheel = SimWheel(events, clock.now)
        controller = build_study_controller(config, events, observations, wheel, audio, 0)
        controller.clock = clock
        for step in range(14):
            clock.advance(.25)
            observations.put(FaceObservation(clock.now(), True, model_score=.95))
            controller.tick()
        self.assertEqual(controller.state, SystemState.DROWSY)
        self.assertIn("DROWSY_MODEL", controller.last_metrics["reason"])
        self.assertTrue(audio.playing)
        for step in range(10):
            clock.advance(.25)
            observations.put(FaceObservation(clock.now(), True, model_score=0))
            controller.tick()
        self.assertEqual(controller.state, SystemState.STUDYING)
        self.assertFalse(audio.playing)

    def test_alert_assist_and_shadow_and_unknown_pose(self):
        for mode, pose, expected in (("assist", True, True), ("shadow", True, False), ("assist", False, False)):
            audio = SimAudio()
            alert = DrowsyAudioAlert(audio, DetectorConfig(), model_mode=mode)
            for step in range(13):
                alert.update(FaceObservation(step / 4, True, pose_valid=pose, model_score=.95))
            self.assertEqual(alert.alerting, expected)
            alert.close()

    def test_async_inference_expiry_and_face_loss_discard_inflight_result(self):
        import numpy as np
        started, release = threading.Event(), threading.Event()
        def predict(crop):
            started.set()
            release.wait(2)
            return [0, 0, 1]
        worker = ModelInference(Mock(predict=predict), fps=30)
        try:
            worker.submit(np.zeros((32, 32, 3), dtype=np.uint8), 10)
            self.assertTrue(started.wait(1))
            worker.submit(None, 10.1)
            release.set()
            worker.submit(np.zeros((32, 32, 3), dtype=np.uint8), 11)
            deadline = time.monotonic() + 2
            while worker.snapshot(11)[0] is None and time.monotonic() < deadline:
                threading.Event().wait(.01)
            self.assertEqual(worker.snapshot(11), (1, [0, 0, 1]))
            self.assertEqual(worker.snapshot(13.1), (None, None))
            worker.submit(None, 11.1)
            self.assertEqual(worker.snapshot(11.1), (None, None))
        finally:
            release.set()
            worker.close()

    def test_runtime_passes_predictions_to_actual_alert(self):
        worker = Mock()
        worker.snapshot.return_value = (.95, [0, .1, .9])
        observations = [FaceObservation(step / 4, True) for step in range(13)]
        with patch("wheel_light.runtime.prepare_model", return_value=worker), \
                patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer") as analyzer, \
                patch("wheel_light.drivers.camera.Picamera2Source"), \
                patch("wheel_light.runtime.AudioPlayer") as audio:
            audio.return_value.error = None
            analyzer.return_value.analyze.side_effect = observations
            self.assertEqual(run_runtime(["--frames", "13", "--interval", "0"]), 0)
            audio.return_value.play_alert.assert_called_once()
            worker.close.assert_called_once()

    def test_no_photos_falls_back_without_loading_a_model(self):
        config = load_config(ROOT / "config.ini")
        with tempfile.TemporaryDirectory() as directory:
            config.raw.set("drowsy_model", "photo_dir", directory)
            config.raw.set("drowsy_model", "model_dir", directory)
            with patch("wheel_light.drivers.drowsy_model.DrowsyModel") as model, self.assertLogs(level="WARNING"):
                self.assertIsNone(prepare_model(config))
                model.assert_not_called()

    def test_train_entry_does_not_open_hardware(self):
        with patch("wheel_light.training.main", return_value=0) as training:
            self.assertEqual(main(["--train", "--epochs", "2"]), 0)
            training.assert_called_once_with(["--epochs", "2"])


class RealTrainingTests(unittest.TestCase):
    @unittest.skipUnless((ROOT / "assets/models/mobilenet_v2-b0353104.pth").is_file(), "run --download-weights first")
    def test_real_training_export_reload_and_auto_train_digest(self):
        # Use actual pretrained MobileNet weights and torch training/export.
        # Only face boxes are substituted because these are synthetic fixtures.
        import numpy as np
        from PIL import Image
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = load_config(ROOT / "config.ini")
            config.path = root / "config.ini"
            config.raw.set("drowsy_model", "min_per_class", "2")
            config.raw.set("drowsy_model", "input_px", "32")
            models = root / "assets/models"
            models.mkdir(parents=True)
            (models / "mobilenet_v2-b0353104.pth").symlink_to(ROOT / "assets/models/mobilenet_v2-b0353104.pth")
            for index, label in enumerate(LABELS):
                for session in ("set01", "set02"):
                    path = root / "data/photos" / label / session / "image.png"
                    path.parent.mkdir(parents=True)
                    Image.new("RGB", (48, 48), ((index + 1) * 60, 30, 120)).save(path)
            with patch("wheel_light.drivers.face_detector.DnnFaceDetector") as detector:
                detector.return_value.detect.return_value = [(0, 0, 48, 48)]
                result = train(config, epochs=2)
            self.assertTrue(result["published"])
            self.assertEqual(result["counts"], dict.fromkeys(LABELS, 2))
            self.assertFalse({str(p).split('/')[1] for p in result["train_photos"]}
                             & {str(p).split('/')[1] for p in result["validation_photos"]})
            # Embedded metadata is authoritative even if the sidecar is damaged.
            (models / "drowsy.json").write_text("broken")
            model = DrowsyModel(models / "drowsy.pt", models / "drowsy.json")
            values = model.predict(np.zeros((48, 48, 3), dtype=np.uint8))
            self.assertEqual(len(values), 3)
            self.assertAlmostEqual(sum(values), 1, places=5)
            with patch("wheel_light.training.train") as retrain:
                maybe_train(config)
                retrain.assert_not_called()
                Image.new("RGB", (48, 48), "red").save(root / "data/photos/awake/set01/image.png")
                maybe_train(config)
                retrain.assert_called_once_with(config)
            # Model use prevents an overlapping training run.
            config.raw.set("drowsy_model", "auto_train", "off")
            worker = prepare_model(config)
            self.assertIsNotNone(worker)
            try:
                with self.assertRaisesRegex(RuntimeError, "実行中"):
                    train(config, epochs=1)
            finally:
                worker.close()


if __name__ == "__main__":
    unittest.main()
