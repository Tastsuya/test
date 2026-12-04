from pathlib import Path
from contextlib import redirect_stdout
from dataclasses import replace
import importlib.util
import io
import queue
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from wheel_light.drivers.color_led import ColorLedController, validate_buildhat_pins
from wheel_light.drivers.indicator import IndicatorLeds
from wheel_light.drivers.white_led import WhiteLedController
from wheel_light.core.lighting_pattern import PRODUCTION_PATTERN, LightingStep, rest_steps


class ShiftRegisterCapture:
    """Observe the 74HC595 clock/latch interface rather than driver internals."""
    def __init__(self, data, clock, latch):
        self.data, self.clock, self.latch = data, clock, latch
        self.levels, self.words = {}, []
        self.shift_register = 0
        self.latched = queue.Queue()

    def output(self, pin, level):
        if isinstance(pin, list):
            for item in pin:
                self.output(item, level)
            return
        if pin == self.clock and level and not self.levels.get(pin, 0):
            self.shift_register = ((self.shift_register << 1) | self.levels.get(self.data, 0)) & 0xFFFF
        if pin == self.latch and level and not self.levels.get(pin, 0):
            self.words.append(self.shift_register)
            self.latched.put(self.shift_register)
        self.levels[pin] = level


class ColorLedTests(unittest.TestCase):
    def test_rest_repeats_only_its_selected_pair_and_is_cancelled_without_white_writes(self):
        def fast_steps(index):
            return tuple(replace(step, wait_s=.005) for step in rest_steps(index))

        for position in (0, 1, 7):
            pattern = rest_steps(position)
            expected = [3 << (2 * position), 0]
            self.assertEqual([step.color for step in pattern], expected)
            self.assertTrue(all(step.wait_s == .5 and step.white is None for step in pattern))
            with self.subTest(position=position), tempfile.TemporaryDirectory() as directory, \
                    patch('wheel_light.drivers.color_led.time.sleep'), \
                    patch('wheel_light.drivers.color_led.rest_steps', side_effect=fast_steps):
                gpio = Mock(BCM=11, BOARD=10, OUT=0, LOW=0, HIGH=1)
                gpio.getmode.return_value = gpio.BOARD
                capture = ShiftRegisterCapture(31, 13, 33)
                gpio.output.side_effect = capture.output
                colors = ColorLedController(gpio, Path(directory) / 'led.lock')
                self.addCleanup(colors.close)
                self.assertEqual(capture.latched.get(timeout=1), 0)
                colors.set_rest(pair_index=position)
                worker = colors._pattern_thread
                self.assertEqual(capture.latched.get(timeout=1), 0)
                # Four complete blinks must never switch to another pair.
                self.assertEqual([capture.latched.get(timeout=1) for _ in range(8)], expected * 4)
                colors.set_on(True)
                self.assertFalse(worker.is_alive())
                self.assertEqual(capture.words[-1], 0xFFFF)
                gpio.PWM.assert_not_called()
                colors.set_rest(pair_index=position)
                worker = colors._pattern_thread
                colors.close()
                self.assertFalse(worker.is_alive())
                self.assertEqual(capture.words[-1], 0)

    def test_shared_board_and_bcm_pins_send_full_16_bit_words_without_touching_indicators(self):
        for mode, data_pin, clock_pin, latch_pin, data_arg, latch_arg in (
                (10, 11, 13, 15, 11, 15), (11, 17, 27, 22, 11, 15),
                (10, 31, 13, 33, 31, 33), (11, 6, 27, 13, 31, 33)):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                gpio = Mock(BCM=11, BOARD=10, OUT=0, LOW=0, HIGH=1)
                gpio.getmode.return_value = mode
                capture = ShiftRegisterCapture(data_pin, clock_pin, latch_pin)
                levels, words = capture.levels, capture.words
                gpio.output.side_effect = capture.output
                white = WhiteLedController(gpio, Path(directory) / 'led.lock')
                self.addCleanup(white.close)
                with patch('wheel_light.drivers.color_led.time.sleep'):
                    colors = ColorLedController(gpio, lock_gpio=False, data_pin=data_arg, latch_pin=latch_arg)
                    self.addCleanup(colors.close)
                    indicator = IndicatorLeds(gpio, lock_gpio=False)
                    self.addCleanup(indicator.close)
                    self.assertFalse(set(indicator.pins) & set(colors.pins))
                    self.assertNotIn(white._pin, indicator.pins + colors.pins)
                    if data_arg == 31 and latch_arg == 33:
                        reserved = {7, 8, 10, 11, 12, 15, 19, 21, 23, 24, 29} if mode == gpio.BOARD else {
                            4, 5, 8, 9, 10, 11, 14, 15, 17, 18, 22}
                        self.assertFalse(set(colors.pins) & reserved)
                    self.assertEqual(words, [0])
                    indicator.set_remaining(4)
                    self.assertEqual(words, [0])
                    colors.set_on(True)
                    white.setWhiteBrightness(255)
                    indicator.set_remaining(3)
                    self.assertEqual(words, [0, 0xFFFF])
                    self.assertEqual([levels[p] for p in indicator.pins], [0, 1, 1, 1])
                    gpio.PWM.return_value.ChangeDutyCycle.assert_called_with(100)
                    colors.set_on(False)
                    colors.close()
                    self.assertEqual(words, [0, 0xFFFF, 0, 0])
                    gpio.cleanup.assert_called_once_with([data_pin, clock_pin, latch_pin])
                    indicator.close()
                    white.close()

    def test_warning_timing_cancellation_and_restart_at_the_gpio_interface(self):
        for mode, data_pin, clock_pin, latch_pin in ((10, 31, 13, 33), (11, 6, 27, 13)):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory, \
                    patch('wheel_light.drivers.color_led.time.sleep'):
                gpio = Mock(BCM=11, BOARD=10, OUT=0, LOW=0, HIGH=1)
                gpio.getmode.return_value = mode
                capture = ShiftRegisterCapture(data_pin, clock_pin, latch_pin)
                gpio.output.side_effect = capture.output
                colors = ColorLedController(gpio, Path(directory) / 'led.lock')
                self.addCleanup(colors.close)
                self.assertEqual(capture.latched.get(timeout=1), 0)
                white = Mock()
                colors.set_alert(white_led=white)
                thread = colors._pattern_thread
                self.assertEqual(capture.latched.get(timeout=1), 0)
                self.assertEqual(capture.latched.get(timeout=2), 3)
                self.assertEqual(capture.latched.get(timeout=1), 12)
                colors.set_on(True)  # Manual full illumination must also cancel the alarm.
                self.assertFalse(thread.is_alive())
                word_count = len(capture.words)
                colors.update(106)
                self.assertEqual(capture.words[-1], 0xFFFF)
                self.assertEqual(len(capture.words), word_count)
                white.setWhiteBrightness.assert_any_call(0)
                white.setWhiteBrightness.assert_any_call(255)
                colors.set_alert(white_led=white)
                thread = colors._pattern_thread
                colors.set_on(False)  # Card/end: off; later ticks must stay off.
                self.assertFalse(thread.is_alive())
                colors.update(779)
                self.assertEqual(capture.words[-1], 0)
                colors.set_alert(white_led=white)
                thread = colors._pattern_thread
                colors.close()  # Shutdown while alerting cancels the pattern before GPIO cleanup.
                self.assertFalse(thread.is_alive())
                word_count = len(capture.words)
                colors.update(801)
                self.assertEqual(capture.words[-1], 0)
                self.assertEqual(len(capture.words), word_count)
                gpio.cleanup.assert_called_once_with([data_pin, clock_pin, latch_pin])

    def test_background_lighting_error_is_reported_and_shutdown_can_still_turn_off(self):
        with tempfile.TemporaryDirectory() as directory, patch('wheel_light.drivers.color_led.time.sleep'):
            gpio = Mock(BCM=11, BOARD=10, OUT=0, LOW=0, HIGH=1)
            gpio.getmode.return_value = gpio.BOARD
            colors = ColorLedController(gpio, Path(directory) / 'led.lock')
            self.addCleanup(colors.close)
            white = Mock()
            white.setWhiteBrightness.side_effect = [None, RuntimeError('PWM unavailable')]
            colors.set_alert(white_led=white)
            colors._pattern_thread.join(timeout=1)
            self.assertFalse(colors._pattern_thread.is_alive())
            with self.assertRaisesRegex(RuntimeError, 'PWM unavailable'):
                colors.update(0)
            colors.set_on(False)
            colors.update(0)

    def test_close_interrupts_the_two_second_all_on_stage(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch('wheel_light.drivers.color_led.time.sleep'), \
                patch('wheel_light.drivers.color_led.PRODUCTION_PATTERN', (LightingStep(2, color=0xFFFF),)):
            gpio = Mock(BCM=11, BOARD=10, OUT=0, LOW=0, HIGH=1)
            gpio.getmode.return_value = gpio.BOARD
            colors = ColorLedController(gpio, Path(directory) / 'led.lock')
            self.addCleanup(colors.close)
            colors.set_alert()
            thread = colors._pattern_thread
            colors.close()
            self.assertFalse(thread.is_alive())

    def test_every_production_write_and_wait_matches_the_original_default_loop(self):
        # Execute the original loop with recorder functions; no GPIO is accessed.
        gpio_module = ModuleType('RPi.GPIO')
        rpi_module = ModuleType('RPi')
        rpi_module.GPIO = gpio_module
        path = Path(__file__).resolve().parents[1] / 'wheel_led_production.py'
        spec = importlib.util.spec_from_file_location('reference_led_production', path)
        reference = importlib.util.module_from_spec(spec)
        with patch.dict('sys.modules', {'RPi': rpi_module, 'RPi.GPIO': gpio_module}):
            spec.loader.exec_module(reference)
        actual = []
        reference.sendData = lambda value: actual.append(('color', value))
        reference.setWhiteBrightness = lambda value: actual.append(('white', value))
        reference.time = SimpleNamespace(sleep=lambda value: actual.append(('wait', value)))
        with redirect_stdout(io.StringIO()):
            reference.loop()
        expected = []
        for step in PRODUCTION_PATTERN:
            if step.color is not None:
                expected.append(('color', step.color))
            if step.white is not None:
                expected.append(('white', step.white))
            if step.wait_s:
                expected.append(('wait', step.wait_s))
        self.assertEqual(expected, actual)

    def test_buildhat_rejects_either_shared_pin(self):
        validate_buildhat_pins(31, 33)
        for data_pin, latch_pin in ((11, 15), (11, 33), (31, 15)):
            with self.subTest(data_pin=data_pin, latch_pin=latch_pin):
                with self.assertRaisesRegex(ValueError, 'GPIOが重複'):
                    validate_buildhat_pins(data_pin, latch_pin)

    def test_other_led_program_is_rejected_before_gpio_access(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'led.lock'
            gpio = Mock(BCM=11, BOARD=10, OUT=0, LOW=0, HIGH=1)
            gpio.getmode.return_value = gpio.BOARD
            white = WhiteLedController(gpio, path)
            self.addCleanup(white.close)
            other_gpio = Mock()
            with self.assertRaisesRegex(RuntimeError, '別のLEDプログラム'):
                ColorLedController(other_gpio, path)
            other_gpio.setup.assert_not_called()


if __name__ == '__main__':
    unittest.main()
