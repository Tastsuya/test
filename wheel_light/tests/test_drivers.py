import queue
import unittest
from unittest.mock import Mock

from wheel_light.core.detectors import EyeStateFilter
from wheel_light.core.events import EventType
from wheel_light.drivers.face_analyzer import OpenCVFaceAnalyzer, eye_aspect_ratio
from wheel_light.drivers.gpio import MockGpio
from wheel_light.drivers.motor import shortest_angle_delta
from wheel_light.drivers.tag_reader import TagReader


class FakeReader:
    def __init__(self):
        self.frames = [(1, None), (0, [1, 2, 3, 4, 5])]
        self.cleaned = False

    def request(self, req_mode=0x26):
        self.error, self.uid = self.frames.pop(0)
        error, uid = self.error, self.uid
        return error, None

    def anticoll(self):
        return (1, None) if self.uid is None else (0, self.uid)

    def cleanup(self):
        self.cleaned = True


class DriverTests(unittest.TestCase):
    @staticmethod
    def eyelids(height=6):
        return [(0, 0), (5, -height / 2), (15, -height / 2),
                (20, 0), (15, height / 2), (5, height / 2)]

    def test_eye_opening_is_independent_of_position_scale_and_roll(self):
        points = self.eyelids()
        self.assertAlmostEqual(eye_aspect_ratio(points), .3)
        transformed = [(100 - y * 2, 200 + x * 2) for x, y in points]
        self.assertAlmostEqual(eye_aspect_ratio(transformed), .3)
        self.assertAlmostEqual(eye_aspect_ratio(self.eyelids(1)), .05)
        self.assertIsNone(eye_aspect_ratio([(0, 0)] * 6))
        self.assertIsNone(eye_aspect_ratio([(float("nan"), 0)] * 6))

    def test_opencv_uses_eyelids_for_open_closed_and_unknown(self):
        def landmarks(height):
            points = [[0, 0] for _ in range(68)]
            points[36:42] = self.eyelids(height)
            points[42:48] = [(x + 40, y) for x, y in self.eyelids(height)]
            return [[points]]

        analyzer = OpenCVFaceAnalyzer.__new__(OpenCVFaceAnalyzer)
        analyzer.face_detector = "haar"
        analyzer.cv2 = Mock()
        analyzer.detector = Mock()
        analyzer.fallback_detector = Mock()
        analyzer.contrast = Mock()
        analyzer.detector.detectMultiScale.return_value = [(10, 10, 100, 100)]
        analyzer.ear_closed, analyzer.ear_open = .18, .24
        analyzer.facemark = Mock()
        analyzer.facemark.fit.side_effect = [
            (True, landmarks(6)), (True, landmarks(1)),
            (False, []), (True, landmarks(6)),
        ]
        eyes = EyeStateFilter()
        states = []
        for t in range(4):
            obs = analyzer.analyze(object(), t)
            self.assertTrue(obs.detected)
            states.append(eyes.update(obs.blink_l, obs.blink_r))
        self.assertEqual(states, [False, True, None, False])
        analyzer.fallback_detector.detectMultiScale.assert_not_called()
        self.assertIs(analyzer.facemark.fit.call_args.args[0], analyzer.cv2.cvtColor.return_value)

    def test_fallback_face_detection_recovers_a_missed_face(self):
        analyzer = OpenCVFaceAnalyzer.__new__(OpenCVFaceAnalyzer)
        analyzer.face_detector = "haar"
        analyzer.cv2 = Mock()
        analyzer.contrast = Mock()
        analyzer.detector = Mock()
        analyzer.detector.detectMultiScale.return_value = []
        analyzer.fallback_detector = Mock()
        analyzer.fallback_detector.detectMultiScale.side_effect = [[(10, 10, 60, 60)], []]
        analyzer.facemark = Mock()
        analyzer.facemark.fit.return_value = (False, [])
        recovered = analyzer.analyze(object(), 0)
        self.assertTrue(recovered.detected)
        self.assertIsNone(recovered.blink_l)
        self.assertFalse(analyzer.analyze(object(), .1).detected)
        analyzer.facemark.fit.assert_called_once()
        self.assertIs(analyzer.detector.detectMultiScale.call_args.args[0], analyzer.contrast.apply.return_value)
        self.assertIs(analyzer.fallback_detector.detectMultiScale.call_args.args[0], analyzer.cv2.cvtColor.return_value)

    def test_ear_boundaries_match_eye_filter_hysteresis(self):
        analyzer = OpenCVFaceAnalyzer.__new__(OpenCVFaceAnalyzer)
        analyzer.ear_closed, analyzer.ear_open = .18, .24
        eyes = EyeStateFilter()
        for ear, expected in ((.30, False), (.18, True), (.21, True), (.24, False)):
            score = analyzer._blink_score(ear)
            self.assertEqual(eyes.update(score, score), expected)

    def test_calibrated_boundaries_switch_even_with_floating_point_rounding(self):
        analyzer = OpenCVFaceAnalyzer.__new__(OpenCVFaceAnalyzer)
        analyzer.ear_closed, analyzer.ear_open = .254321, .287654
        eyes = EyeStateFilter()
        self.assertTrue(eyes.update(analyzer._blink_score(.254321), analyzer._blink_score(.254321)))
        self.assertFalse(eyes.update(analyzer._blink_score(.287654), analyzer._blink_score(.287654)))
        self.assertIsNone(analyzer._blink_score(float("nan")))

    def test_mock_gpio(self):
        gpio = MockGpio()
        gpio.setup_out(25)
        gpio.write(25, True)
        self.assertTrue(gpio.read(25))
        gpio.cleanup()

    def test_shortest_angle(self):
        self.assertEqual(shortest_angle_delta(1, 359), 2)
        self.assertEqual(shortest_angle_delta(359, 1), -2)

    def test_tag_reader_adapter(self):
        reader = TagReader(FakeReader())
        self.assertIsNone(reader.poll())
        # The fake sequence is intentionally simple; adapter output is normalized.
        self.assertIsInstance(reader.poll(), list)
        reader.close()
        self.assertTrue(reader.reader.cleaned)

    def test_tag_reader_can_defer_global_gpio_cleanup_to_owner(self):
        for close_on_exit in (True, False):
            with self.subTest(close_on_exit=close_on_exit):
                hardware = Mock()
                hardware.request.side_effect = RuntimeError('reader disconnected')
                reader = TagReader(hardware)
                with self.assertRaisesRegex(RuntimeError, 'reader disconnected'):
                    reader.run(queue.Queue(), close_on_exit=close_on_exit)
                self.assertEqual(hardware.cleanup.call_count, int(close_on_exit))
                reader.close()
                hardware.cleanup.assert_called_once()


if __name__ == "__main__":
    unittest.main()
