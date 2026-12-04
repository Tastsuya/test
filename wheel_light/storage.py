import json
import os
import tempfile
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from .core.models import LockState, WheelState


class StateStore:
    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        if not self.path.exists():
            return None
        with self.path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        if data.get("version") != 1:
            raise ValueError("unsupported state version")
        return data

    def save(self, wheel, lock_state, clean_shutdown, home_abs_deg=0.0, locked_at=None):
        data = {"version": 1, **asdict(wheel), "home_abs_deg": home_abs_deg,
                "lock_state": lock_state.value, "locked_at": locked_at,
                "clean_shutdown": bool(clean_shutdown),
                "saved_at": datetime.now(timezone.utc).isoformat()}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=self.path.name + ".", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
