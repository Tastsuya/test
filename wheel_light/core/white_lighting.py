"""Visually verified register/PWM settings for steady white-only lighting."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile


DEFAULT_WHITE_PROFILE = Path(__file__).resolve().parents[1] / 'assets' / 'white_only.json'
# These are exactly the two-color and single-color values in the reference program.
# They are candidates; the program cannot infer the physical LED colors from bits.
WHITE_ONLY_CANDIDATES = (0x5555, 0xAAAA, 0x1111, 0x2222, 0x4444, 0x8888)


@dataclass(frozen=True)
class WhiteOnlyPattern:
    value: int
    white: int = 255

    def __post_init__(self):
        if type(self.value) is not int or not 0 <= self.value <= 0xFFFF:
            raise ValueError('white-only value must be a 16-bit integer')
        if type(self.white) is not int or self.white not in (0, 255):
            raise ValueError('white-only control level must be 0 or 255')


def load_white_profile(path=DEFAULT_WHITE_PROFILE):
    path = Path(path)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if type(data) is not dict or data.get('version') != 1:
            raise ValueError('unsupported profile version')
        return WhiteOnlyPattern(data['value'], data['white'])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError('白色単独点灯の保存設定が不正です: %s: %s' % (path, exc)) from exc


def save_white_profile(pattern, path=DEFAULT_WHITE_PROFILE):
    """Replace the profile only after the operator confirms the actual emission."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix='.white_only-', suffix='.tmp', delete=False) as output:
            temporary = Path(output.name)
            json.dump(dict(version=1, value=pattern.value, white=pattern.white), output, indent=2)
            output.write('\n')
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
