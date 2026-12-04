import signal
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from wheel_light.app import main as app_main
from wheel_light.drivers.motor import MotorTimeout, move_to_absolute, read_input_voltage
from wheel_light.drivers.rc522 import open_reader
from wheel_light.drivers.tag_reader import TagReader
from wheel_light.tools.card_lock import initial_state, main

UID = [17, 34, 51, 68, 68]


class EncoderMotor:
    def __init__(self, angle=0):
        self.angle = angle
        self.moves = []
        self.stops = 0
        self.closed = False

    def absolute_deg(self):
        return self.angle

    def move_by(self, delta):
        self.moves.append(delta)
        self.angle += delta

    def stop(self):
        self.stops += 1

    def close(self):
        self.closed = True
        self.stop()


class TagPresenceTests(unittest.TestCase):
    def test_held_card_and_transient_read_errors_do_not_retrigger(self):
        raw = Mock()
        raw.request.side_effect = [(False, None), (False, None), (True, None),
                                   (False, None), (False, None), (True, None),
                                   (True, None), (False, None)]
        raw.anticoll.side_effect = [(False, UID), (False, UID), (True, None),
                                   (False, UID), (False, UID)]
        reader = TagReader(raw)
        times = [0, 5, 5.2, 5.4, 6, 7, 9.1, 9.2]
        results = [reader.poll_new(t=t, release_s=3) for t in times]
        self.assertEqual(results, [UID, None, None, None, None, None, None, UID])
        self.assertEqual([call.kwargs['req_mode'] for call in raw.request.call_args_list], [0x26, 0x52] * 4)
        reader.close()
        reader.close()
        raw.cleanup.assert_called_once()
        raw.spi.close.assert_called_once()

    def test_verified_reader_uses_physical_rst_hard_reset_and_closes_on_failure(self):
        raw = Mock()
        gpio = SimpleNamespace(BOARD=10)
        with patch.dict('sys.modules', {'pirc522': SimpleNamespace(RFID=Mock(return_value=raw)), 'RPi.GPIO': gpio}), \
                patch('wheel_light.drivers.rc522.read_versions', return_value=[0x82] * 5), \
                patch('wheel_light.drivers.rc522.initialize_rf') as initialize:
            self.assertIs(open_reader(), raw)
            import pirc522
            pirc522.RFID.assert_called_once_with(bus=0, device=0, pin_rst=22, pin_irq=None, pin_mode=10, speed=1000000)
            initialize.assert_called_once_with(raw, gain=7, reset_method='hard')
        with patch.dict('sys.modules', {'pirc522': SimpleNamespace(RFID=Mock(return_value=raw)), 'RPi.GPIO': gpio}), \
                patch('wheel_light.drivers.rc522.read_versions', return_value=[0] * 5), \
                patch('wheel_light.drivers.rc522.initialize_rf') as initialize:
            with self.assertRaisesRegex(RuntimeError, 'SPI'):
                open_reader()
            initialize.assert_not_called()
            raw.cleanup.assert_called_once()
            raw.spi.close.assert_called_once()


class CardLockTests(unittest.TestCase):
    def test_power_check_does_not_open_card_reader_or_motor(self):
        with patch('wheel_light.tools.card_lock.check_power') as check, \
                patch('wheel_light.tools.card_lock.open_reader') as reader, \
                patch('wheel_light.tools.card_lock.LegoMotorDriver') as motor:
            self.assertEqual(main(['--check-power']), 0)
        check.assert_called_once()
        reader.assert_not_called()
        motor.assert_not_called()

    def test_power_check_reports_voltage_and_connected_ports(self):
        from wheel_light.tools.card_lock import check_power
        hat = Mock()
        hat.get.return_value = {'B': {'connected': True, 'typeid': 65, 'description': 'Small Angular Motor'}}
        with patch.dict('sys.modules', {'buildhat': SimpleNamespace(Hat=Mock(return_value=hat)),
                                      'buildhat.devices': SimpleNamespace(Device=SimpleNamespace(_instance=object()))}), \
                patch('wheel_light.tools.card_lock.read_input_voltage', return_value=8.1), \
                self.assertLogs('wheel_light.tools.card_lock', level='INFO') as logs:
            check_power()
        self.assertTrue(any('入力電圧=8.10V' in line for line in logs.output))
        self.assertTrue(any('HAT_PORT: B / connected=True' in line for line in logs.output))

    def test_mode_routes_to_lock_tool(self):
        with patch('wheel_light.tools.card_lock.main', return_value=0) as run:
            self.assertEqual(app_main(['--mode', 'lock', '--speed', '10']), 0)
            run.assert_called_once_with(['--speed', '10'])

    def test_two_valid_cards_toggle_motor_and_unknown_card_does_not_move(self):
        motor, reader = EncoderMotor(0), Mock()
        scans = iter([[1, 2, 3, 4, 4], UID, UID])
        def read(**kwargs):
            try:
                uid = next(scans)
            except StopIteration:
                raise KeyboardInterrupt()
            if uid != UID:
                self.assertEqual(motor.moves, [])
            return uid
        reader.poll_new.side_effect = read
        before_handler = signal.getsignal(signal.SIGTERM)
        with patch('wheel_light.tools.card_lock.open_reader'), \
                patch('wheel_light.tools.card_lock.TagReader', return_value=reader), \
                patch('wheel_light.tools.card_lock.LegoMotorDriver', return_value=motor) as driver, \
                patch('wheel_light.tools.card_lock.time', SimpleNamespace(monotonic=Mock(side_effect=[0, 10, 20]))), \
                self.assertLogs('wheel_light.tools.card_lock', level='INFO') as logs:
            self.assertEqual(main([]), 0)
        driver.assert_called_once_with('B', 20)
        self.assertEqual(motor.moves, [60, -60])
        self.assertEqual(motor.angle, 0)
        self.assertTrue(motor.closed)
        reader.close.assert_called_once()
        self.assertTrue(any('LOCK_DONE: LOCKED' in line for line in logs.output))
        self.assertTrue(any('LOCK_DONE: OPEN' in line for line in logs.output))
        self.assertEqual(signal.getsignal(signal.SIGTERM), before_handler)

    def test_reader_failure_prevents_motor_initialization(self):
        with patch('wheel_light.tools.card_lock.open_reader', side_effect=RuntimeError('SPI failed')), \
                patch('wheel_light.tools.card_lock.LegoMotorDriver') as motor, \
                self.assertLogs(level='ERROR'):
            self.assertEqual(main([]), 2)
            motor.assert_not_called()

    def test_motor_failure_stops_session_and_closes_reader(self):
        reader = Mock()
        reader.poll_new.return_value = UID
        motor = EncoderMotor(90)
        with patch('wheel_light.tools.card_lock.open_reader'), \
                patch('wheel_light.tools.card_lock.TagReader', return_value=reader), \
                patch('wheel_light.tools.card_lock.LegoMotorDriver', return_value=motor), \
                patch('wheel_light.tools.card_lock.move_to_absolute', side_effect=MotorTimeout('stalled')), \
                self.assertLogs(level='ERROR'):
            self.assertEqual(main([]), 2)
        self.assertTrue(motor.closed)
        reader.close.assert_called_once()
        reader.poll_new.assert_called_once()

    def test_invalid_angles_do_not_open_hardware(self):
        for locked, unlocked in (('0', '360'), ('60', '60')):
            with self.subTest(locked=locked, unlocked=unlocked), \
                    patch('wheel_light.tools.card_lock.open_reader') as reader, \
                    patch('wheel_light.tools.card_lock.LegoMotorDriver') as motor, \
                    self.assertLogs(level='ERROR'):
                self.assertEqual(main(['--locked-deg', locked, '--unlocked-deg', unlocked]), 2)
                reader.assert_not_called()
                motor.assert_not_called()

    def test_absolute_position_interpretation(self):
        self.assertEqual(initial_state(0, 0, 90, 3), 'LOCKED')
        self.assertEqual(initial_state(89, 0, 90, 3), 'OPEN')
        self.assertEqual(initial_state(45, 0, 90, 3), 'UNKNOWN')
        self.assertEqual(initial_state(60, 60, 0, 3), 'LOCKED')
        self.assertEqual(initial_state(0, 60, 0, 3), 'OPEN')
        self.assertEqual(initial_state(30, 60, 0, 3), 'UNKNOWN')

    def test_motor_only_moves_fifteen_degrees_and_returns_without_reader(self):
        for origin in (-175, 175):
            with self.subTest(origin=origin):
                motor = EncoderMotor(origin)
                with patch('wheel_light.tools.card_lock.open_reader') as reader, \
                        patch('wheel_light.tools.card_lock.LegoMotorDriver', return_value=motor):
                    self.assertEqual(main(['--test-motor', '--speed', '10']), 0)
                reader.assert_not_called()
                self.assertEqual(motor.moves, [15, -15])
                self.assertEqual(motor.angle, origin)
                self.assertTrue(motor.closed)

    def test_motor_test_does_not_return_after_movement_timeout(self):
        motor = EncoderMotor(-175)
        with patch('wheel_light.tools.card_lock.open_reader') as reader, \
                patch('wheel_light.tools.card_lock.LegoMotorDriver', return_value=motor), \
                patch('wheel_light.tools.card_lock.move_to_absolute', side_effect=MotorTimeout('stalled')) as move, \
                self.assertLogs(level='ERROR'):
            self.assertEqual(main(['--test-motor']), 2)
        move.assert_called_once()
        reader.assert_not_called()
        self.assertTrue(motor.closed)


class AbsoluteMovementTests(unittest.TestCase):
    def simulate(self, motor, target, timeout=1):
        from wheel_light.core.clock import FakeClock
        clock = FakeClock()
        with patch('wheel_light.drivers.motor.time.sleep', side_effect=clock.advance):
            move_to_absolute(motor, target, 3, timeout, clock=clock.now)
        return clock.now()

    def test_overshoot_is_corrected_in_both_directions_and_across_angle_wrap(self):
        for origin, target, extra in ((-4, 90, 4), (90, 0, -4), (175, -170, 4)):
            with self.subTest(origin=origin, target=target):
                motor = EncoderMotor(origin)
                move = motor.move_by
                def overshoot(delta):
                    move(delta)
                    if len(motor.moves) == 1:
                        motor.angle += extra
                motor.move_by = overshoot
                motor.absolute_deg = lambda: (motor.angle + 180) % 360 - 180
                with self.assertLogs('wheel_light.drivers.motor', level='INFO') as logs:
                    self.simulate(motor, target)
                self.assertEqual(motor.moves[-1], -extra)
                self.assertEqual(len(motor.moves), 2)
                self.assertEqual(motor.absolute_deg(), target)
                self.assertTrue(any('LOCK_MOTOR_CORRECT: 1/3' in line for line in logs.output))

    def test_drift_after_stop_is_corrected_before_success(self):
        motor = EncoderMotor(0)
        stop = motor.stop
        def drift():
            stop()
            if motor.stops == 1:
                motor.angle += 4
        motor.stop = drift
        self.simulate(motor, 90)
        self.assertEqual(motor.moves, [90, -4])
        self.assertEqual(motor.angle, 90)

    def test_settled_undershoot_near_target_is_corrected(self):
        motor = EncoderMotor(0)
        move = motor.move_by
        def undershoot(delta):
            move(delta)
            if len(motor.moves) == 1:
                motor.angle -= 4
        motor.move_by = undershoot
        self.simulate(motor, 90)
        self.assertEqual(motor.moves, [90, 4])
        self.assertEqual(motor.angle, 90)

    def test_unmoving_motor_is_not_retried_even_close_to_target(self):
        motor = EncoderMotor(86)
        motor.move_by = lambda delta: motor.moves.append(delta)
        with self.assertRaisesRegex(MotorTimeout, 'corrections=0'):
            self.simulate(motor, 90)
        self.assertEqual(motor.moves, [4])

    def test_persistent_overshoot_has_bounded_retries_and_keeps_original_deadline(self):
        motor = EncoderMotor(0)
        move = motor.move_by
        def overshoot(delta):
            move(delta)
            motor.angle += 4 if delta > 0 else -4
        motor.move_by = overshoot
        with self.assertRaisesRegex(MotorTimeout, r'elapsed=1.0s corrections=3'):
            self.simulate(motor, 90)
        self.assertEqual(len(motor.moves), 4)

    def test_stop_during_settling_does_not_send_a_correction(self):
        motor = EncoderMotor(0)
        stop = threading.Event()
        def coast():
            motor.stops += 1
            motor.angle += 4
            stop.set()
        motor.stop = coast
        with self.assertRaises(InterruptedError):
            move_to_absolute(motor, 90, 3, 1, stop_event=stop)
        self.assertEqual(motor.moves, [90])

    def test_fresh_voltage_response_cannot_notify_before_wait(self):
        interface = SimpleNamespace(vin=0.0, vincond=threading.Condition())
        workers = []
        def write(command):
            self.assertEqual(command, b'vin\r')
            def reply():
                with interface.vincond:
                    interface.vin = 8.05
                    interface.vincond.notify()
            worker = threading.Thread(target=reply)
            workers.append(worker)
            worker.start()
        interface.write = write
        self.assertEqual(read_input_voltage(interface), 8.05)
        for worker in workers:
            worker.join(timeout=1)
            self.assertFalse(worker.is_alive())

    def test_voltage_read_times_out_instead_of_reusing_stale_value(self):
        interface = SimpleNamespace(vin=8.1, vincond=threading.Condition(), write=Mock())
        with self.assertRaisesRegex(RuntimeError, '入力電圧応答'):
            read_input_voltage(interface, timeout_s=.02)

    def test_timeout_stops_motor(self):
        motor = Mock()
        motor.absolute_deg.return_value = 0
        with self.assertRaisesRegex(MotorTimeout, r'actual=0.0deg moved=0.0deg error=90.0deg elapsed=1.0s'):
            move_to_absolute(motor, 90, 3, 1, clock=Mock(side_effect=[0, 1]))
        motor.stop.assert_called_once()

    def test_stop_signal_during_move_cancels_without_waiting_for_timeout(self):
        stop = threading.Event()
        motor = EncoderMotor()
        def move(delta):
            motor.moves.append(delta)
            stop.set()
        motor.move_by = move
        with self.assertRaises(InterruptedError):
            move_to_absolute(motor, 90, 3, 5, stop_event=stop)
        self.assertEqual(motor.stops, 1)


if __name__ == '__main__':
    unittest.main()
