import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from wheel_light.core.white_lighting import WhiteOnlyPattern, load_white_profile, save_white_profile


class WhiteProfileTests(unittest.TestCase):
    def test_missing_profile_does_not_invent_a_mapping(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertIsNone(load_white_profile(Path(directory) / 'missing.json'))

    def test_malformed_or_out_of_range_profile_is_rejected(self):
        invalid = ('{', '[]', '{}',
                   json.dumps(dict(version=2, value=1, white=255)),
                   json.dumps(dict(version=1, value=65536, white=255)),
                   json.dumps(dict(version=1, value=True, white=255)),
                   json.dumps(dict(version=1, value=0x5555, white=128)))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'profile.json'
            for contents in invalid:
                with self.subTest(contents=contents):
                    path.write_text(contents)
                    with self.assertRaisesRegex(ValueError, '保存設定が不正'):
                        load_white_profile(path)

    def test_failed_replacement_preserves_the_previous_profile_and_removes_temporary_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'profile.json'
            save_white_profile(WhiteOnlyPattern(0xAAAA, 0), path)
            with patch('wheel_light.core.white_lighting.os.replace', side_effect=OSError('disk error')):
                with self.assertRaises(OSError):
                    save_white_profile(WhiteOnlyPattern(0x5555), path)
            self.assertEqual(load_white_profile(path), WhiteOnlyPattern(0xAAAA, 0))
            self.assertEqual(list(Path(directory).iterdir()), [path])


if __name__ == '__main__':
    unittest.main()
