from .models import LockState


class TagFilter:
    def __init__(self, registered, debounce_s=3.0):
        self.registered = {tuple(int(x) for x in uid) for uid in registered}
        self.debounce_s = debounce_s
        self.last_valid_t = None

    def accept(self, uid, t):
        normalized = tuple(int(x) for x in uid)
        if normalized not in self.registered:
            return False
        if self.last_valid_t is not None and t - self.last_valid_t < self.debounce_s:
            return False
        self.last_valid_t = t
        return True


class LockAction:
    LOCK = "LOCK"
    UNLOCK = "UNLOCK"
    NONE = "NONE"


class LockPlanner:
    @staticmethod
    def decide(state, tag_valid, busy=False):
        if not tag_valid or busy or state == LockState.FAULT:
            return LockAction.NONE
        return LockAction.UNLOCK if state == LockState.LOCKED else LockAction.LOCK
