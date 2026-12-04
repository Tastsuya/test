import logging
from queue import Empty

from .events import EventType
from .lock_plan import LockAction, LockPlanner
from .models import SystemState
from .rotation_plan import RotationLimitError, plan_rest
from .vision_metrics import VisionMetrics

LOGGER = logging.getLogger(__name__)


class Controller:
    def __init__(self, clock, events, observations, presence, detectors, wheel, led, audio, lock,
                 store=None, wheel_state=None, rest_cooldown_s=300.0, rest_max_s=900.0):
        self.clock, self.events, self.observations = clock, events, observations
        self.presence, self.detectors = presence, detectors
        self.wheel, self.led, self.audio, self.lock, self.store = wheel, led, audio, lock, store
        self.wheel_state = wheel_state
        self.state = SystemState.STARTING
        self.pir_high = False
        self.last_face_t = None
        self.rest_start_t = None
        self.last_rest_start_t = None
        self.rest_cooldown_s, self.rest_max_s = rest_cooldown_s, rest_max_s
        self.starting_t = self.clock.now()
        self.warmup_s = 0.0
        self.shutdown_requested = False
        self.metrics = VisionMetrics(detectors["drowsy"].config, detectors=detectors)
        self.last_metrics = None
        self.pending_rest_plan = None
        self._release_when_idle = False

    def _reset_detectors(self):
        for detector in self.detectors.values():
            if hasattr(detector, "reset"):
                detector.reset()

    def _go(self, target, reason=""):
        if target == self.state:
            return
        old = self.state
        if old == SystemState.DROWSY:
            self.audio.stop()
            self.led.set_mode("ILLUMINATION")
            self.wheel.stop_and_return()
        if target == SystemState.ABSENT:
            self.audio.stop()
            self.led.set_mode("OFF")
            # A drowsy swing already returns to its origin above. Keep the
            # completed rest position/count aligned when releasing the wheel.
            self._release_when_idle = True
        elif target == SystemState.STUDYING:
            self.led.set_mode("ILLUMINATION")
            self._reset_detectors()
        elif target == SystemState.RESTING:
            try:
                plan = plan_rest(self.wheel_state)
            except RotationLimitError:
                LOGGER.exception("rest rotation refused")
                return
            self.wheel.rotate_gondola(plan)
            self.pending_rest_plan = plan
            self.rest_start_t = self.clock.now()
            self.last_rest_start_t = self.rest_start_t
            self.detectors["rest_end"].reset()
            LOGGER.info("REST_START: %s / 目標%.1f° / 回転完了後のカウント%d", reason,
                        plan.new_state.position_deg, plan.new_state.rest_count)
        elif target == SystemState.DROWSY:
            self.detectors["wake"].reset()
            self.led.set_mode("ALERT")
            self.audio.play_alert()
            self.wheel.start_swing()
        self.state = target
        if target != SystemState.ABSENT:
            self._release_when_idle = False
        LOGGER.info("%s -> %s / %s", old.value, target.value, reason)

    def _handle_events(self):
        while True:
            try:
                event = self.events.get_nowait()
            except Empty:
                return
            if event.type == EventType.PIR_LEVEL:
                self.pir_high = bool(event.data and event.data.get("high"))
            elif event.type == EventType.WHEEL_DONE and event.data and "state" in event.data:
                completed = event.data["state"]
                if self.pending_rest_plan is not None and completed == self.pending_rest_plan.new_state:
                    self.wheel_state = completed
                    self.pending_rest_plan = None
                    LOGGER.info("REST_ROTATION_DONE: 位置%.1f° / カウント%d / 次の方向%+d",
                                completed.position_deg, completed.rest_count, completed.direction)
            elif event.type == EventType.TAG_SCANNED:
                uid = event.data.get("uid", []) if event.data else []
                tag_filter = self.detectors["tag_filter"]
                valid = tag_filter.accept(uid, event.t)
                action = LockPlanner.decide(self.lock.state(), valid, self.lock.busy())
                if action == LockAction.LOCK:
                    self.lock.lock()
                elif action == LockAction.UNLOCK:
                    self.lock.unlock()
            elif event.type == EventType.SHUTDOWN:
                self.shutdown_requested = True

    def tick(self):
        now = self.clock.now()
        self._handle_events()
        while True:
            try:
                obs = self.observations.get_nowait()
            except Empty:
                break
            if obs.detected:
                self.last_face_t = obs.t
            self.last_metrics = self.metrics.update(obs, pir_high=self.pir_high,
                                                    model_score=obs.model_score)
        self.presence.update(now, self.pir_high, self.last_face_t)
        if self.shutdown_requested:
            return
        if self._release_when_idle and self.wheel.is_idle():
            self.wheel.release()
            self._release_when_idle = False
        if self.state != SystemState.ABSENT and self.presence.absent_confirmed:
            self._go(SystemState.ABSENT, "ABSENCE_CONFIRMED")
        elif self.state == SystemState.ABSENT and self.presence.present:
            self._go(SystemState.STUDYING, "PRESENT")
        elif self.state == SystemState.STARTING and now - self.starting_t >= self.warmup_s:
            self._go(SystemState.STUDYING if self.presence.present else SystemState.ABSENT, "STARTUP")
        elif self.state == SystemState.STUDYING and self.detectors["drowsy"].active:
            self._go(SystemState.DROWSY, self.last_metrics["reason"] if self.last_metrics else "DROWSY")
        elif self.state == SystemState.DROWSY and self.detectors["wake"].active:
            self._go(SystemState.STUDYING, "AWAKE")
        elif self.state == SystemState.STUDYING and self.detectors["low_focus"].active:
            cooldown_ok = self.last_rest_start_t is None or now - self.last_rest_start_t >= self.rest_cooldown_s
            if cooldown_ok and self.wheel.is_idle() and self.pending_rest_plan is None:
                self._go(SystemState.RESTING, self.last_metrics["reason"] if self.last_metrics else "LOW_FOCUS")
        elif self.state == SystemState.RESTING and (
                self.detectors["rest_end"].active or now - self.rest_start_t >= self.rest_max_s):
            self._go(SystemState.STUDYING,
                     "REST_END_FRONTAL_OPEN" if self.detectors["rest_end"].active else "REST_MAX_TIME")
