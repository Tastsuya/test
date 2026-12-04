from dataclasses import dataclass
import math

from .models import WheelState


class RotationLimitError(ValueError):
    pass


@dataclass(frozen=True)
class RotationPlan:
    delta_deg: float
    new_state: WheelState


def state_at_position(position_deg):
    """Initialize a manually established gondola position on the 45-degree grid."""
    step = position_deg / 45.0
    if not math.isfinite(position_deg) or not 0 <= position_deg <= 360 or abs(step - round(step)) > 1e-6:
        raise RotationLimitError("study wheel-position must be 0, 45, 90, ..., 360 degrees")
    if position_deg == 360:
        return WheelState(position_deg, 0, -1)
    return WheelState(position_deg, int(round(step)), 1)


def plan_rest(state, gondolas=8):
    gap = 360.0 / gondolas
    new_pos = state.position_deg + state.direction * gap
    new_count = state.rest_count + 1
    if not 0.0 <= new_pos <= gondolas * gap:
        raise RotationLimitError("rest rotation would leave 0..360 degrees")
    new_direction = state.direction
    if new_count == gondolas:
        new_direction = -new_direction
        new_count = 0
    return RotationPlan(state.direction * gap, WheelState(new_pos, new_count, new_direction, False))
