class SimWheel:
    def __init__(self, events=None, clock=None, initial_position_deg=0.0):
        self.commands = []
        self.idle = True
        self.events, self.clock = events, clock
        self.position_deg = initial_position_deg
        self.error = None

    def rotate_gondola(self, plan):
        self.commands.append(("rotate", plan))
        self.position_deg = plan.new_state.position_deg
        if self.events is not None:
            from ..core.events import Event, EventType
            self.events.put(Event(EventType.WHEEL_DONE, self.clock(), {"state": plan.new_state}))

    def start_swing(self):
        self.commands.append(("swing_start",))

    def stop_and_return(self):
        self.commands.append(("swing_stop_return",))

    def return_to_base(self):
        self.commands.append(("return_to_base",))

    def is_idle(self):
        return self.idle

    def release(self):
        self.commands.append(("release",))


class SimLed:
    def __init__(self):
        self.mode = "OFF"

    def set_mode(self, mode):
        self.mode = mode


class SimAudio:
    def __init__(self):
        self.playing = False
        self.error = None

    def play_alert(self):
        self.playing = True

    def stop(self):
        self.playing = False

    def close(self):
        self.stop()

    def check_available(self):
        pass


class SimLock:
    def __init__(self):
        from ..core.models import LockState
        self._state = LockState.OPEN
        self._busy = False

    def state(self):
        return self._state

    def busy(self):
        return self._busy

    def lock(self):
        from ..core.models import LockState
        self._state = LockState.LOCKED

    def unlock(self):
        from ..core.models import LockState
        self._state = LockState.OPEN
