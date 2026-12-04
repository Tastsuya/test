import queue
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from wheel_light.core.drowsy_alert import DrowsyAudioAlert
from wheel_light.core.models import DetectorConfig, FaceObservation
from wheel_light.drivers.audio import AudioPlayer
from wheel_light.tools.drowsy_audio import main


class DrowsyAudioTests(unittest.TestCase):
    def setUp(self):
        self.audio = Mock()
        self.alert = DrowsyAudioAlert(self.audio, DetectorConfig())

    def feed(self, start, end, closed=True, detected=True, yaw=0, pitch=0):
        transition = None
        for step in range(round((end - start) * 4) + 1):
            t = start + step / 4
            score = 0.8 if closed else 0.1
            transition = self.alert.update(FaceObservation(t, detected, score, score, yaw, pitch))
        return transition

    def test_full_cycle_and_repeat(self):
        self.feed(0, 2.75)
        self.audio.play_alert.assert_not_called()
        self.assertEqual(self.feed(3, 3), "DROWSY")
        self.audio.play_alert.assert_called_once()
        self.feed(3.25, 4)
        self.audio.play_alert.assert_called_once()
        self.feed(4.25, 6, closed=False)
        self.audio.stop.assert_not_called()
        self.assertEqual(self.feed(6.25, 6.25, closed=False), "AWAKE")
        self.audio.stop.assert_called_once()
        self.assertEqual(self.feed(6.5, 9.5), "DROWSY")
        self.assertEqual(self.audio.play_alert.call_count, 2)
        self.alert.close()
        self.assertFalse(self.alert.alerting)

    def test_blink_and_face_loss_do_not_trigger(self):
        self.feed(0, 0.25)
        self.feed(0.5, 1, closed=False)
        self.feed(1.25, 3.75)
        self.feed(4, 4, detected=False)
        self.feed(4.25, 6.75)
        self.audio.play_alert.assert_not_called()

    def test_pose_rejection(self):
        self.feed(0, 4, yaw=31)
        self.feed(4.25, 8, pitch=26)
        self.audio.play_alert.assert_not_called()
        self.assertEqual(self.feed(8.25, 11.25), "DROWSY")

    def test_unknown_eyes_reset_closed_hold_and_do_not_start_alert(self):
        self.feed(0, 2.75)
        for step in range(12, 29):
            self.alert.update(FaceObservation(step / 4, True, None, None))
        self.assertIsNone(self.alert.closed)
        self.assertIsNotNone(self.alert.reset_reason)
        self.audio.play_alert.assert_not_called()
        self.feed(7.25, 10)
        self.audio.play_alert.assert_not_called()
        self.assertEqual(self.feed(10.25, 10.25), "DROWSY")

    def test_unknown_eyes_do_not_stop_alert_or_complete_wake(self):
        self.feed(0, 3)
        self.feed(3.25, 5, closed=False)
        for step in range(21, 34):
            self.alert.update(FaceObservation(step / 4, True, None, None))
        self.audio.stop.assert_not_called()
        self.feed(8.5, 10.25, closed=False)
        self.audio.stop.assert_not_called()
        self.assertEqual(self.feed(10.5, 10.5, closed=False), "AWAKE")

    def test_long_capture_gap_does_not_complete_hold(self):
        self.feed(0, 2.75)
        self.feed(10, 10)
        self.assertIsNotNone(self.alert.reset_reason)
        self.audio.play_alert.assert_not_called()
        self.assertEqual(self.feed(10.25, 13), "DROWSY")

    def test_missing_face_does_not_stop_music_or_complete_wake(self):
        self.feed(0, 3)
        self.feed(3.25, 5, closed=False)
        self.feed(5.25, 6, detected=False)
        self.feed(6.25, 8, closed=False)
        self.audio.stop.assert_not_called()
        self.assertEqual(self.feed(8.25, 8.25, closed=False), "AWAKE")

    def test_cli_cleans_up_after_capture_failure(self):
        with patch("wheel_light.runtime.AudioPlayer") as audio_cls, \
                patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer") as analyzer_cls, \
                patch("wheel_light.drivers.camera.Picamera2Source") as camera_cls:
            camera_cls.return_value.read.side_effect = RuntimeError("camera disconnected")
            self.assertEqual(main([]), 2)
            audio_cls.return_value.stop.assert_called()
            audio_cls.return_value.close.assert_called_once()
            camera_cls.return_value.close.assert_called_once()
            analyzer_cls.return_value.close.assert_called_once()

    def test_wheel_starts_and_returns_on_each_sleep_wake_cycle(self):
        wheel = Mock()
        self.alert = DrowsyAudioAlert(self.audio, DetectorConfig(), wheel=wheel)
        for start in (0, 6):
            self.assertEqual(self.feed(start, start + 3), "DROWSY")
            self.assertEqual(self.feed(start + 3.25, start + 5.25, closed=False), "AWAKE")
        self.assertEqual(wheel.start_swing.call_count, 2)
        self.assertEqual(wheel.stop_and_return.call_count, 2)
        self.alert.close()
        wheel.close.assert_called_once()

    def test_motor_cli_connects_only_when_enabled_and_closes_after_error(self):
        with patch("wheel_light.runtime.AudioPlayer") as audio_cls, \
                patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer"), \
                patch("wheel_light.drivers.camera.Picamera2Source") as camera_cls, \
                patch("wheel_light.runtime.LegoMotorDriver") as motor_cls, \
                patch("wheel_light.runtime.WheelController") as wheel_cls:
            motor_cls.return_value.position_deg.return_value = 0
            camera_cls.return_value.read.side_effect = RuntimeError("camera disconnected")
            self.assertEqual(main(["--motor", "--swing-deg", "15", "--step-deg", "15", "--motor-speed", "10"]), 2)
            motor_cls.assert_called_once_with("A", 10)
            self.assertEqual(wheel_cls.call_args.kwargs["alert_swing_deg"], 15)
            self.assertEqual(wheel_cls.call_args.kwargs["alert_step_deg"], 15)
            self.assertEqual(wheel_cls.call_args.kwargs["alert_step_pause_s"], 1)
            wheel_cls.return_value.close.assert_called()
            audio_cls.return_value.close.assert_called_once()

    def test_cli_continues_monitoring_through_two_sleep_wake_cycles(self):
        # Default invocation runs until interrupted, including after each wake.
        observations = []
        for closed, frames in ((True, 13), (False, 14), (True, 13), (False, 14)):
            for _ in range(frames):
                score = 0.8 if closed else 0.1
                observations.append(FaceObservation(len(observations) / 4, True, score, score))
        for _ in range(4):
            observations.append(FaceObservation(len(observations) / 4, False))
        with patch("wheel_light.runtime.AudioPlayer") as audio_cls, \
                patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer") as analyzer_cls, \
                patch("wheel_light.drivers.camera.Picamera2Source") as camera_cls, \
                self.assertLogs("wheel_light.runtime", level="INFO") as logs:
            audio_cls.return_value.error = None
            analyzer_cls.return_value.analyze.side_effect = observations
            camera_cls.return_value.read.side_effect = [object()] * len(observations) + [KeyboardInterrupt()]
            self.assertEqual(main(["--interval", "0"]), 0)
            self.assertEqual(audio_cls.return_value.play_alert.call_count, 2)
            # Two wake stops, then final cleanup on the explicit interruption.
            self.assertEqual(audio_cls.return_value.stop.call_count, 3)
            self.assertEqual(camera_cls.return_value.read.call_count, len(observations) + 1)
            wake_logs = [i for i, message in enumerate(logs.output) if "AWAKE:" in message]
            self.assertEqual(len(wake_logs), 2)
            self.assertTrue(any("MONITORING:" in message for message in logs.output[wake_logs[-1] + 1:]))
            self.assertTrue(any("顔=なし" in message for message in logs.output))
            self.assertTrue(any("閉眼継続=" in message for message in logs.output))
            camera_cls.return_value.close.assert_called_once()

    def test_cli_links_improved_eye_scores_to_music_and_configured_motor(self):
        from wheel_light.drivers.face_analyzer import OpenCVFaceAnalyzer
        analyzer = OpenCVFaceAnalyzer.__new__(OpenCVFaceAnalyzer)
        analyzer.ear_closed, analyzer.ear_open = .18, .24
        observations = []
        for ear, frames in ((.10, 13), (.30, 10), (.10, 13), (.30, 10)):
            score = analyzer._blink_score(ear)
            for _ in range(frames):
                observations.append(FaceObservation(len(observations) / 4, True, score, score))
        with patch("wheel_light.runtime.AudioPlayer") as audio_cls, \
                patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer") as analyzer_cls, \
                patch("wheel_light.drivers.camera.Picamera2Source"), \
                patch("wheel_light.runtime.LegoMotorDriver") as motor_cls, \
                patch("wheel_light.runtime.WheelController") as wheel_cls:
            audio_cls.return_value.error = None
            wheel_cls.return_value.error = None
            analyzer_cls.return_value.analyze.side_effect = observations
            self.assertEqual(main(["--motor", "--frames", str(len(observations)), "--interval", "0"]), 0)
            motor_cls.assert_called_once_with("A", 10)
            self.assertEqual(wheel_cls.call_args.kwargs["alert_swing_deg"], 30)
            self.assertEqual(wheel_cls.call_args.kwargs["alert_step_deg"], 30)
            self.assertEqual(wheel_cls.call_args.kwargs["alert_step_pause_s"], 1)
            self.assertEqual(wheel_cls.return_value.start_swing.call_count, 2)
            self.assertEqual(wheel_cls.return_value.stop_and_return.call_count, 2)
            self.assertEqual(audio_cls.return_value.play_alert.call_count, 2)
            self.assertEqual(audio_cls.return_value.stop.call_count, 3)

    def test_cli_explains_exit_when_frame_limit_is_requested(self):
        with patch("wheel_light.runtime.AudioPlayer") as audio_cls, \
                patch("wheel_light.drivers.face_analyzer.OpenCVFaceAnalyzer") as analyzer_cls, \
                patch("wheel_light.drivers.camera.Picamera2Source") as camera_cls, \
                self.assertLogs("wheel_light.runtime", level="INFO") as logs:
            audio_cls.return_value.error = None
            analyzer_cls.return_value.analyze.return_value = FaceObservation(0, False)
            self.assertEqual(main(["--frames", "1", "--interval", "0"]), 0)
            camera_cls.return_value.read.assert_called_once()
            self.assertTrue(any("--frames を外してください" in message for message in logs.output))


class AudioProcessTests(unittest.TestCase):
    def test_process_loops_and_stops_within_one_second(self):
        # Exercise real child creation/termination without using a speaker.
        audio = AudioPlayer(__file__)
        started = queue.Queue()
        real_popen = __import__("subprocess").Popen

        def popen(*args, **kwargs):
            process = real_popen(*args, **kwargs)
            started.put(process)
            return process

        audio._command = lambda: [sys.executable, "-c", "import time; time.sleep(0.05)"]
        with patch("wheel_light.drivers.audio.subprocess.Popen", side_effect=popen):
            try:
                audio.play_alert()
                started.get(timeout=2).wait(timeout=2)
                started.get(timeout=2).wait(timeout=2)
                audio.stop()
                self.assertFalse(audio._thread.is_alive())
                audio._command = lambda: [sys.executable, "-c", "import time; time.sleep(30)"]
                audio.play_alert()
                process = started.get(timeout=2)
                before = time.monotonic()
                audio.stop()
                self.assertLess(time.monotonic() - before, 1)
                self.assertIsNotNone(process.poll())
                self.assertFalse(audio._thread.is_alive())
            finally:
                audio.close()

    def test_failed_player_is_reported_without_retry_loop(self):
        audio = AudioPlayer(__file__)
        audio._command = lambda: [sys.executable, "-c", "raise SystemExit(1)"]
        try:
            audio.play_alert()
            audio._thread.join(timeout=2)
            self.assertFalse(audio._thread.is_alive())
            self.assertIn("status 1", audio.error)
        finally:
            audio.close()

    def test_missing_file_fails_before_monitoring(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = AudioPlayer(str(Path(directory) / "missing.wav"))
            with self.assertRaisesRegex(RuntimeError, "audio file does not exist"):
                audio.check_available()


if __name__ == "__main__":
    unittest.main()
