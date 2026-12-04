from pathlib import Path
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

from wheel_light.tools import white_check


class WhiteVoltageCheckTests(unittest.TestCase):
    def run_check(self, interrupt=False, cancel=False, board=False):
        with tempfile.TemporaryDirectory() as directory:
            gpio = Mock(BCM=11, BOARD=10, OUT=0, LOW=0, HIGH=1)
            gpio.getmode.return_value = gpio.BOARD if board else gpio.BCM
            pi = ModuleType('RPi')
            pi.GPIO = gpio
            stop = Mock()
            state = {'stopped': False}
            stop.is_set.side_effect = lambda: state['stopped']
            observed = []
            pin = 12 if board else 18

            def wait(seconds):
                self.assertEqual(seconds, 20)
                observed.append(gpio.output.call_args.args)
                if interrupt:
                    raise KeyboardInterrupt
                if cancel:
                    state['stopped'] = True

            stop.wait.side_effect = wait
            with patch.dict('sys.modules', {'RPi': pi, 'RPi.GPIO': gpio}), \
                    patch.object(white_check, 'LED_LOCK_PATH', Path(directory) / 'led.lock'), \
                    patch.object(white_check.threading, 'Event', return_value=stop), \
                    patch.object(white_check.signal, 'signal'):
                self.assertEqual(white_check.main(['--phase', 'levels', '--seconds', '20']), 0)
            gpio.PWM.assert_not_called()
            gpio.setup.assert_called_once_with(pin, gpio.OUT, initial=gpio.LOW)
            self.assertTrue(all(entry.args[0] == pin for entry in gpio.output.call_args_list))
            gpio.output.assert_called_with(pin, gpio.LOW)
            gpio.cleanup.assert_called_once_with(pin)
            return observed, pin

    def test_measurement_uses_static_levels_and_only_the_white_pin(self):
        for board in (False, True):
            with self.subTest(board=board):
                observed, pin = self.run_check(board=board)
                self.assertEqual(observed, [(pin, 0), (pin, 1), (pin, 0)])

    def test_cancellation_or_ctrl_c_leaves_low_without_proceeding_to_high(self):
        for options in ({'cancel': True}, {'interrupt': True}):
            with self.subTest(options=options):
                observed, pin = self.run_check(**options)
                self.assertEqual(observed, [(pin, 0)])


if __name__ == '__main__':
    unittest.main()
