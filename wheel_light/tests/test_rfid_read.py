"""Exercise idle recovery without SPI hardware or wall-clock delays."""
import contextlib
import io
import unittest
from unittest.mock import Mock, patch

import rfid_read


class RfidReadTests(unittest.TestCase):
    def run_reader(self, detect, args=None, anticoll_error=False):
        clock = [0.0]
        reader = Mock()
        reader.dev_read.return_value = 0
        reader.anticoll.return_value = (anticoll_error, [1, 2, 3, 4, 4])
        output = io.StringIO()

        def sleep(seconds):
            clock[0] += seconds

        with patch("pirc522.RFID", return_value=reader) as factory, \
                patch.object(rfid_read, "read_versions", return_value=[0x92] * 5), \
                patch.object(rfid_read, "initialize_rf") as initialize, \
                patch.object(rfid_read.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(rfid_read.time, "sleep", side_effect=sleep), \
                contextlib.redirect_stdout(output):
            def request(req_mode):
                if clock[0] >= 25:
                    raise KeyboardInterrupt
                return (not detect(clock[0], req_mode, initialize.call_count), None)

            reader.request.side_effect = request
            result = rfid_read.main(args or [])
        self.assertEqual(result, 0)
        reader.cleanup.assert_called_once()
        reader.spi.close.assert_called_once()
        self.assertEqual(factory.call_args.kwargs["pin_rst"], 29)
        return output.getvalue(), initialize, reader

    def test_card_reads_after_twenty_seconds_of_idle_and_recovery(self):
        # Model a reader requiring a reset before a later card can be read.
        output, initialize, _ = self.run_reader(
            lambda t, mode, resets: t >= 20 and resets >= 2 and mode == 0x52)
        self.assertIn("RECOVER:", output)
        self.assertIn("カードID:", output)
        self.assertGreaterEqual(initialize.call_count, 2)
        self.assertTrue(all(call.args[2] == "hard" for call in initialize.call_args_list))

    def test_regular_reads_do_not_trigger_idle_recovery(self):
        output, initialize, reader = self.run_reader(lambda t, mode, resets: True)
        self.assertIn("カードID:", output)
        self.assertNotIn("RECOVER:", output)
        self.assertEqual(initialize.call_count, 1)
        modes = [call.kwargs["req_mode"] for call in reader.request.call_args_list]
        self.assertEqual(modes[:4], [0x26, 0x52, 0x26, 0x52])

    def test_recovery_can_be_disabled_for_diagnosis(self):
        output, initialize, _ = self.run_reader(
            lambda t, mode, resets: False, ["--recover-after", "0"])
        self.assertNotIn("RECOVER:", output)
        self.assertEqual(initialize.call_count, 1)

    def test_failed_uid_reads_also_trigger_recovery(self):
        output, initialize, _ = self.run_reader(
            lambda t, mode, resets: True, anticoll_error=True)
        self.assertIn("ID取得に失敗", output)
        self.assertNotIn("カードID:", output)
        self.assertGreaterEqual(initialize.call_count, 3)


if __name__ == "__main__":
    unittest.main()
