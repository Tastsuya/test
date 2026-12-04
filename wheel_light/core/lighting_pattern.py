"""GPIO-independent steps matching wheel_led_production.py's default loop."""
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class LightingStep:
    wait_s: float
    color: Optional[int] = None
    white: Optional[int] = None


def production_steps():
    """Yield the original writes and their following waits, in order."""
    pairs = [3 << (2 * index) for index in range(8)]
    red, green, yellow, blue = 0x1111, 0x2222, 0x4444, 0x8888

    for brightness in range(0, 256, 5):
        yield LightingStep(.005, white=brightness)
    yield LightingStep(0, white=128)
    yield LightingStep(0, white=255)

    # Rotation chase: five turns, eight positions per turn.
    for _ in range(5):
        for pair in pairs:
            yield LightingStep(.15, color=pair)

    # Opposite pairs, followed by a three-position trail.
    for _ in range(5):
        for index in range(4):
            yield LightingStep(.2, color=pairs[index] | pairs[index + 4])
    for _ in range(5):
        for index in range(8):
            value = 0
            for offset in range(3):
                value |= pairs[(index - offset) % 8]
            yield LightingStep(.12, color=value)

    for index in range(10):
        value = 0
        for position in range(8):
            if position % 2 == index % 2:
                value |= pairs[position]
        yield LightingStep(.25, color=value)

    for _ in range(3):
        for color in (red, green, yellow, blue):
            yield LightingStep(.3, color=color)
            yield LightingStep(.1, color=0)
    for _ in range(10):
        yield LightingStep(.2, color=red | yellow)
        yield LightingStep(.2, color=green | blue)

    yield LightingStep(2, color=0xFFFF)
    yield LightingStep(0, color=0)
    for brightness in range(255, -1, -5):
        yield LightingStep(.005, white=brightness)
    yield LightingStep(1, white=0)


PRODUCTION_PATTERN = tuple(production_steps())

def rest_steps(pair_index=0):
    """Blink the same adjacent pair for a whole break; leave white unchanged."""
    if type(pair_index) is not int or not 0 <= pair_index < 8:
        raise ValueError('rest pair index must be an integer in 0..7')
    return (LightingStep(.5, color=3 << (2 * pair_index)), LightingStep(.5, color=0))
