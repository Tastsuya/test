"""Card-controlled study sessions, independent of device implementations."""
from dataclasses import replace
import logging
import math
from queue import Empty

from .drowsy_alert import DrowsyAudioAlert
from .events import EventType
from .models import LockState, SystemState

LOGGER = logging.getLogger(__name__)


class StudySession:
    def __init__(self, clock, events, tags, audio, wheel, lock, detector_config,
                 model_mode="assist", model_threshold=.7, model_hold_s=3, white_led=None, indicator=None,
                 color_led=None, rest_interval_s=60, rest_duration_s=15):
        if not math.isfinite(rest_interval_s) or rest_interval_s < 0:
            raise ValueError('rest interval must be nonnegative and finite')
        if not math.isfinite(rest_duration_s) or rest_duration_s <= 0:
            raise ValueError('rest duration must be positive and finite')
        self.clock, self.events, self.tags = clock, events, tags
        self.audio, self.wheel, self.lock = audio, wheel, lock
        self.detector_config = detector_config
        self.model_options = dict(model_mode=model_mode, model_threshold=model_threshold, model_hold_s=model_hold_s)
        self.state = SystemState.IDLE
        self.requested = False
        self.unlock_pending = False
        self.shutdown_requested = False
        self.failed = False
        self.started_at = None
        self.awake_since = None
        self.rest_until = None
        self.rest_pair_index = 0
        self.rest_interval_s = rest_interval_s
        self.rest_duration_s = rest_duration_s
        self.alert = None
        self.model_probability = None
        self.frame_dt = None
        self.white_led = white_led
        self.indicator = indicator
        self.color_led = color_led
        if self.white_led is not None:
            self.white_led.setWhiteBrightness(0)

    def _set_awake_lights(self):
        # Join the warning worker before writing either the register or PWM.
        if self.color_led is not None:
            self.color_led.set_on(True)
        if self.white_led is not None:
            self.white_led.setWhiteBrightness(255)

    def _new_alert(self):
        self.alert = DrowsyAudioAlert(self.audio, self.detector_config, wheel=self.wheel, **self.model_options)
        self.model_probability = None
        self.frame_dt = None

    def _begin_rest(self, now):
        self.state = SystemState.RESTING
        self.awake_since = None
        self.rest_until = now + self.rest_duration_s
        # Closing the eyes during the scheduled break is intentional. Discard
        # pre-break holds so none of that time can complete a sleep warning.
        self.alert.stop()
        self.model_probability = None
        self.frame_dt = None
        pair_index = self.rest_pair_index
        if self.color_led is not None:
            self.color_led.set_rest(pair_index=pair_index)
        if self.white_led is not None:
            self.white_led.setWhiteBrightness(255)
        self.rest_pair_index = (pair_index + 1) % 8
        LOGGER.info('SESSION_REST_START: 起床状態%.1f秒 / %.1f秒間休憩 / カラー%d・%d系統だけ点滅・白色255 / 居眠り判定を保留',
                    self.rest_interval_s, self.rest_duration_s, pair_index * 2 + 1, pair_index * 2 + 2)

    def _finish_rest(self, now):
        self.state = SystemState.STUDYING
        self.rest_until = None
        self.awake_since = now
        self._new_alert()
        self._set_awake_lights()
        if self.indicator is not None:
            self.indicator.start(now)
        LOGGER.info('SESSION_REST_END: 休憩終了 / 白色・カラー全点灯 / インジケーター再点灯 / 次の休憩まで起床状態%.1f秒',
                    self.rest_interval_s)

    def start(self):
        if self.unlock_pending or self.lock.busy() or not self.wheel.is_idle():
            LOGGER.info("SESSION_BUSY: モーターの移動完了後、カードを離してから再びかざしてください。")
            return
        if self.lock.state() == LockState.FAULT:
            LOGGER.error("SESSION_REFUSED: ロック異常のため開始できません。")
            return
        self.requested = True
        self.state = SystemState.STARTING
        self.rest_pair_index = 0
        self.lock.lock()
        self._set_awake_lights()
        if self.indicator is not None:
            self.indicator.start(self.clock())
        LOGGER.info("SESSION_START_REQUEST: カード受付 / 白色・カラーLED全点灯の指示 / 施錠完了後に勉強の監視を開始します。")
        self.service()

    def end(self, reason="CARD"):
        was_requested = self.requested
        self.requested = False
        self.awake_since = None
        self.rest_until = None
        # A lighting failure must not prevent stopping the alarm or unlocking.
        for light, operation in ((self.indicator, lambda: self.indicator.stop()),
                                 (self.color_led, lambda: self.color_led.set_on(False)),
                                 (self.white_led, lambda: self.white_led.setWhiteBrightness(0))):
            if light is not None:
                try:
                    operation()
                except Exception:
                    self.failed = True
                    LOGGER.exception("終了時の消灯に失敗しました。音楽停止・解錠処理を続けます。")
        self.audio.stop()
        if self.alert is not None:
            try:
                self.alert.stop()
            except RuntimeError:
                self.failed = True
                LOGGER.exception("警告回転の終了に失敗しました。解錠処理を続けます。")
            self.alert = None
        self.state = SystemState.IDLE
        self.started_at = None
        self.model_probability = None
        self.frame_dt = None
        if was_requested:
            self.unlock_pending = self.lock.state() != LockState.FAULT
            LOGGER.info("SESSION_END: 勉強終了 / %s / 音楽停止・警告回転終了・解錠要求", reason)
        self.service()

    def service(self):
        if self.indicator is not None:
            self.indicator.update(self.clock())
        if self.color_led is not None:
            self.color_led.update(self.clock())
        if self.lock.state() == LockState.FAULT:
            self.failed = True
            self.unlock_pending = False
            if self.requested:
                self.end("LOCK_FAULT")
            return
        if self.unlock_pending and not self.lock.busy():
            if self.lock.state() == LockState.OPEN:
                self.unlock_pending = False
                LOGGER.info("SESSION_UNLOCKED: 解錠完了 / 次の開始カードを待っています。")
            else:
                self.lock.unlock()
                if not self.lock.busy() and self.lock.state() == LockState.OPEN:
                    self.unlock_pending = False
                    LOGGER.info("SESSION_UNLOCKED: 解錠完了 / 次の開始カードを待っています。")
        if (self.requested and self.state == SystemState.STARTING
                and not self.lock.busy() and self.lock.state() == LockState.LOCKED):
            self.started_at = self.clock()
            self.awake_since = self.started_at
            self._new_alert()
            self.state = SystemState.STUDYING
            LOGGER.info("SESSION_START: 勉強開始 / 施錠完了 / 居眠り監視を開始します。")
        if self.requested and not self.shutdown_requested:
            now = self.clock()
            if self.state == SystemState.RESTING and now >= self.rest_until:
                self._finish_rest(now)
            elif (self.state == SystemState.STUDYING and self.rest_interval_s > 0
                  and self.awake_since is not None and now - self.awake_since >= self.rest_interval_s):
                self._begin_rest(now)

    def poll(self):
        while True:
            try:
                event = self.events.get_nowait()
            except Empty:
                break
            if event.type == EventType.TAG_SCANNED:
                uid = event.data.get("uid", []) if event.data else []
                if not self.tags.accept(uid, event.t):
                    LOGGER.info("SESSION_CARD_IGNORED: 未登録カードまたは連続読取間隔内 / %s", uid)
                    continue
                if self.requested:
                    self.end()
                else:
                    self.start()
            elif event.type == EventType.SHUTDOWN:
                self.shutdown_requested = True
                input_failed = bool(event.data and event.data.get("error"))
                self.failed |= input_failed
                if input_failed:
                    LOGGER.error("SESSION_INPUT_ERROR: %s", event.data["error"])
                self.end("SHUTDOWN")
        self.service()

    def observe(self, observation):
        self.poll()
        if (not self.requested or self.alert is None or observation.t < self.started_at
                or self.shutdown_requested or self.state == SystemState.RESTING):
            return None
        # Either drowsy class can trigger an alert. The weighted depth score
        # used by the other modes would give a pure 'sleepy' photo only 0.5.
        probabilities = observation.model_probabilities
        self.model_probability = None
        if (probabilities is not None and len(probabilities) == 3
                and all(math.isfinite(p) and 0 <= p <= 1 for p in probabilities)):
            self.model_probability = min(1.0, probabilities[1] + probabilities[2])
        observation = replace(observation, model_score=self.model_probability)
        self.frame_dt = None if self.alert.last_t is None else observation.t - self.alert.last_t
        transition = self.alert.update(observation)
        if transition == "DROWSY":
            self.state = SystemState.DROWSY
            self.awake_since = None
            if self.color_led is not None:
                self.color_led.set_alert(white_led=self.white_led)
            elif self.white_led is not None:
                self.white_led.setWhiteBrightness(128)
            LOGGER.info("SESSION_DROWSY: 寝ている／眠そうを検知 / 音楽・警告開始 / wheel_led_production.pyと同じ照明演出")
        elif transition == "AWAKE":
            self.state = SystemState.STUDYING
            self.awake_since = self.clock()
            self._set_awake_lights()
            LOGGER.info("SESSION_AWAKE: 開眼継続 / 音楽・警告停止 / 白色255・カラー全16系統ONで監視継続")
        return transition
