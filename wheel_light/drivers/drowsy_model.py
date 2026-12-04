import json
import logging
import math
import threading
import time
from collections import deque
from pathlib import Path

from ..photos import LABELS, model_directory, photo_directory

LOGGER = logging.getLogger(__name__)


class DrowsyModel:
    def __init__(self, model_path, metadata_path, input_px=112):
        try:
            import torch
            from PIL import Image
        except ImportError as exc:
            raise RuntimeError("torch and Pillow are required for drowsy model") from exc
        self.torch, self.Image = torch, Image
        extra = {"drowsy.json": ""}
        self.model = torch.jit.load(str(model_path), map_location="cpu", _extra_files=extra).eval()
        if extra["drowsy.json"]:
            self.metadata = json.loads(extra["drowsy.json"])
        else:
            with open(metadata_path, "r", encoding="utf-8") as handle:
                self.metadata = json.load(handle)
        if self.metadata.get("labels") != list(LABELS):
            raise ValueError("model labels must be awake, sleepy, sleeping in that order")
        self.input_px = int(self.metadata.get("input_px", input_px))
        if not 32 <= self.input_px <= 512:
            raise ValueError("invalid model input_px")
        torch.set_num_threads(1)

    def preprocess(self, crop):
        from ..training import normalize_image, MEAN, STD
        if self.metadata.get("mean", MEAN) != MEAN or self.metadata.get("std", STD) != STD:
            raise ValueError("model normalization differs from training")
        image = self.Image.fromarray(crop).convert("RGB")
        return normalize_image(image, self.input_px).unsqueeze(0)

    def predict(self, crop):
        with self.torch.no_grad():
            probabilities = self.torch.softmax(self.model(self.preprocess(crop)), dim=1)[0]
        values = probabilities.tolist()
        if len(values) != 3 or not all(math.isfinite(value) and 0 <= value <= 1 for value in values):
            raise ValueError("drowsy model must return three class probabilities")
        return values

    def infer(self, crop):
        values = self.predict(crop)
        return (values[1] + 2 * values[2]) / 2.0


class ModelScore:
    def __init__(self, horizon_s=2.0):
        self.horizon_s = horizon_s
        self.values = deque()
        self.lock = threading.Lock()

    def update(self, t, score):
        with self.lock:
            self.values.append((t, float(score)))
            while self.values and t - self.values[0][0] > self.horizon_s:
                self.values.popleft()

    def latest(self, now):
        with self.lock:
            valid = [(t, value) for t, value in self.values if now - t <= self.horizon_s]
        return sum(value for _, value in valid) / len(valid) if valid else None


class ModelInference:
    """One latest crop, one worker; inference never blocks the camera loop."""
    def __init__(self, model, fps=3, lease=None):
        self.model, self.fps, self.lease = model, fps, lease
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.pending = None
        self.generation = 0
        self.values = deque()
        self.probabilities = None
        self.thread = threading.Thread(target=self._run, name="drowsy-model", daemon=True)
        self.thread.start()

    def submit(self, crop, t):
        with self.lock:
            if crop is None:
                self.generation += 1
                self.pending = None
                self.values.clear()
                self.probabilities = None
            else:
                self.pending = (crop.copy(), t, self.generation)

    def snapshot(self, now):
        with self.lock:
            valid = [(t, score) for t, score in self.values if 0 <= now - t <= 2]
            if not valid:
                return None, None
            return sum(score for _, score in valid) / len(valid), self.probabilities

    def _run(self):
        while not self.stop.is_set():
            started = time.monotonic()
            with self.lock:
                pending, self.pending = self.pending, None
            if pending is not None:
                crop, t, generation = pending
                try:
                    probabilities = self.model.predict(crop)
                    score = (probabilities[1] + 2 * probabilities[2]) / 2
                    with self.lock:
                        if generation == self.generation:
                            self.values.append((t, score))
                            while self.values and t - self.values[0][0] > 2:
                                self.values.popleft()
                            self.probabilities = probabilities
                except Exception:
                    LOGGER.exception("写真モデルの推論に失敗。従来の判定を続けます。")
                    self.submit(None, t)
                    self.stop.set()
            self.stop.wait(max(.01, 1 / self.fps - (time.monotonic() - started)))

    def close(self):
        self.stop.set()
        self.thread.join()
        if self.lease is not None:
            self.lease.close()
            self.lease = None


def prepare_model(config):
    """Train before opening hardware, then hold a shared lease during inference."""
    if config.get("drowsy_model", "mode") == "off":
        return None
    from ..training import maybe_train
    try:
        maybe_train(config)
    except Exception as exc:
        LOGGER.warning("写真モデルの自動学習を見送りました: %s", exc)
    import fcntl
    lease = None
    try:
        directory = model_directory(config)
        if not (directory / "drowsy.pt").is_file():
            LOGGER.warning("学習済みモデルなし: %s / 写真の置き場所: %s / 従来の閉眼判定を続けます。",
                           directory / "drowsy.pt", photo_directory(config))
            return None
        lease = (directory / "drowsy.lock").open("a+")
        fcntl.flock(lease, fcntl.LOCK_SH | fcntl.LOCK_NB)
        model = DrowsyModel(directory / "drowsy.pt", directory / "drowsy.json")
        worker = ModelInference(model, config.raw.getfloat("drowsy_model", "fps"), lease)
        LOGGER.info("写真モデル有効: %s / mode=%s / threshold=%.2f / hold=%.1fs",
                    directory / "drowsy.pt", config.get("drowsy_model", "mode"),
                    config.raw.getfloat("drowsy_model", "threshold"), config.raw.getfloat("drowsy_model", "hold_s"))
        return worker
    except Exception as exc:
        if lease is not None:
            lease.close()
        LOGGER.warning("写真モデルを使用できません。従来の判定を続けます: %s", exc)
        return None


def attach_prediction(worker, analyzer, observation):
    if worker is None:
        return
    worker.submit(analyzer.latest_crop() if observation.detected else None, observation.t)
    if observation.detected:
        observation.model_score, observation.model_probabilities = worker.snapshot(observation.t)
