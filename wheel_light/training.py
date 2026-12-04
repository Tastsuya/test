"""Train a three-class MobileNetV2 head from labelled local photographs."""
import argparse
from datetime import datetime, timezone
import json
import logging
import math
import os
from pathlib import Path
import shutil
import tempfile
import time

from .core.config import load_config
from .photos import (LABELS, check_counts, crop_face, model_directory,
                     photo_directory, scan_photos, split_photos)

LOGGER = logging.getLogger(__name__)
MEAN = [0.485, 0.456, 0.406]
STD = [0.229, 0.224, 0.225]
WEIGHTS_NAME = "mobilenet_v2-b0353104.pth"
WEIGHTS_URL = "https://download.pytorch.org/models/" + WEIGHTS_NAME


def normalize_image(image, size):
    """Identical RGB resizing and normalization for training and inference."""
    import numpy as np
    import torch
    from PIL import Image
    image = image.convert("RGB").resize((size, size), Image.Resampling.BILINEAR if hasattr(Image, "Resampling") else Image.BILINEAR)
    values = np.asarray(image, dtype=np.float32).copy() / 255.0
    tensor = torch.from_numpy(values).permute(2, 0, 1)
    return (tensor - torch.tensor(MEAN).view(3, 1, 1)) / torch.tensor(STD).view(3, 1, 1)


def wait_for_temperature():
    path = Path("/sys/class/thermal/thermal_zone0/temp")
    while path.is_file():
        try:
            temperature = float(path.read_text()) / 1000
        except (OSError, ValueError):
            return
        if temperature < 80:
            return
        LOGGER.warning("CPU温度%.1f℃: 80℃未満になるまで学習を待ちます。", temperature)
        time.sleep(5)


def load_backbone(directory):
    import torch
    from torchvision.models import mobilenet_v2
    path = directory / WEIGHTS_NAME
    if not path.is_file():
        path = Path(torch.hub.get_dir()) / "checkpoints" / WEIGHTS_NAME
    if not path.is_file():
        raise RuntimeError("特徴抽出用の重みがありません。python3 -m wheel_light.training --download-weights を実行してください。")
    network = mobilenet_v2(weights=None)
    network.load_state_dict(torch.load(str(path), map_location="cpu"))
    features = torch.nn.Sequential(network.features, torch.nn.AdaptiveAvgPool2d((1, 1)), torch.nn.Flatten()).eval()
    for parameter in features.parameters():
        parameter.requires_grad_(False)
    return features


def metrics_for(targets, predictions):
    matrix = [[0] * 3 for _ in LABELS]
    for actual, predicted in zip(targets, predictions):
        matrix[int(actual)][int(predicted)] += 1
    accuracy = {name: matrix[i][i] / sum(matrix[i]) if sum(matrix[i]) else None
                for i, name in enumerate(LABELS)}
    return {"confusion_matrix": matrix, "accuracy_per_class": accuracy,
            "balanced_accuracy": sum(value for value in accuracy.values() if value is not None) / 3,
            "missed_drowsy": matrix[1][0] + matrix[2][0],
            "false_drowsy": matrix[0][1] + matrix[0][2]}


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, indent=2, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def train(config, epochs=30):
    import fcntl
    directory = model_directory(config)
    directory.mkdir(parents=True, exist_ok=True)
    # The runtime holds a shared lock; training takes an exclusive lock.
    with (directory / "drowsy.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("監視または別の学習が実行中です。終了してから学習してください。") from exc
        return _train(config, epochs)


def _train(config, epochs):
    root = photo_directory(config)
    photos, digest = scan_photos(root)
    minimum = config.raw.getint("drowsy_model", "min_per_class")
    counts = check_counts(photos, minimum)
    LOGGER.info("写真: %s / %s", root, counts)
    import numpy as np
    import torch
    from PIL import Image, ImageEnhance, ImageOps
    from .drivers.face_detector import DnnFaceDetector

    torch.set_num_threads(config.raw.getint("drowsy_model", "train_threads"))
    torch.manual_seed(19)
    size = config.raw.getint("drowsy_model", "input_px")
    backbone = load_backbone(model_directory(config))
    detector = DnnFaceDetector()
    usable, crops, rejected = [], [], []
    for index, photo in enumerate(photos):
        wait_for_temperature()
        try:
            with Image.open(photo.path) as source:
                image = ImageOps.exif_transpose(source).convert("RGB")
                image.thumbnail((1280, 1280))
                rgb = np.asarray(image)
            boxes = detector.detect(rgb, bgr=False)
            if len(boxes) != 1:
                raise ValueError("顔が1人ではありません（検出%d人）" % len(boxes))
            crop = Image.fromarray(crop_face(rgb, boxes[0])).resize(
                (size, size), Image.Resampling.BILINEAR if hasattr(Image, "Resampling") else Image.BILINEAR)
            usable.append(photo)
            crops.append(crop)
        except (OSError, ValueError) as exc:
            rejected.append(str(photo.path) + "\t" + str(exc))
        if index % 10 == 0:
            LOGGER.info("顔の切り出し: %d/%d", index + 1, len(photos))
    work = config.path.resolve().parent / "data/work"
    work.mkdir(parents=True, exist_ok=True)
    (work / "rejected.txt").write_text("\n".join(rejected), encoding="utf-8")
    if len(rejected) > len(photos) * .3:
        LOGGER.warning("写真の30%%超を除外しました: %s", work / "rejected.txt")
    counts = check_counts(usable, minimum)
    if any(photo.group.startswith("file:") for photo in usable):
        LOGGER.warning("撮影サブフォルダのない写真は写真単位で分割します。同じ撮影の画像は同じサブフォルダへまとめてください。")
    train_indices, validation_indices = split_photos(usable)
    train_x, train_y, valid_x, valid_y = [], [], [], []
    # Validation is never augmented. All variants of a training photo stay in training.
    for indices, features, targets, augment in ((train_indices, train_x, train_y, True),
                                               (validation_indices, valid_x, valid_y, False)):
        for index in indices:
            wait_for_temperature()
            image = crops[index]
            variants = [image]
            if augment:
                variants.extend((ImageOps.mirror(image), ImageEnhance.Brightness(image).enhance(.8),
                                 ImageEnhance.Brightness(image).enhance(1.2)))
            with torch.no_grad():
                values = backbone(torch.stack([normalize_image(item, size) for item in variants]))
            features.extend(values.unbind())
            targets.extend([usable[index].label] * len(variants))
    train_x, valid_x = torch.stack(train_x), torch.stack(valid_x)
    train_y, valid_y = torch.tensor(train_y), torch.tensor(valid_y)
    head = torch.nn.Linear(train_x.shape[1], 3)
    weights = len(train_y) / (3 * torch.bincount(train_y, minlength=3).float())
    loss_function = torch.nn.CrossEntropyLoss(weight=weights)
    optimizer = torch.optim.Adam(head.parameters(), lr=.003, weight_decay=.0001)
    best_loss, best_state, patience = float("inf"), None, 0
    for epoch in range(epochs):
        wait_for_temperature()
        head.train()
        order = torch.randperm(len(train_y))
        for batch in order.split(32):
            optimizer.zero_grad()
            loss = loss_function(head(train_x[batch]), train_y[batch])
            loss.backward()
            optimizer.step()
        head.eval()
        with torch.no_grad():
            loss = float(loss_function(head(valid_x), valid_y))
        if not math.isfinite(loss):
            raise RuntimeError("学習中の評価lossが不正です。モデルは更新しません。")
        LOGGER.info("学習 %d/%d: 評価loss=%.4f", epoch + 1, epochs, loss)
        if loss < best_loss - .0001:
            best_loss, patience = loss, 0
            best_state = {key: value.detach().clone() for key, value in head.state_dict().items()}
        else:
            patience += 1
            if patience >= 5:
                break
    head.load_state_dict(best_state)
    head.eval()
    with torch.no_grad():
        result = metrics_for(valid_y.tolist(), head(valid_x).argmax(1).tolist())
    metadata = {"version": 1, "labels": list(LABELS), "input_px": size, "mean": MEAN, "std": STD,
                "trained_at": datetime.now(timezone.utc).isoformat(), "photo_digest": digest,
                "photo_dir": str(root), "counts": counts, "rejected_count": len(rejected),
                "train_photos": [str(usable[i].path.relative_to(root)) for i in train_indices],
                "validation_photos": [str(usable[i].path.relative_to(root)) for i in validation_indices],
                "validation_groups": sorted({usable[i].group for i in validation_indices}),
                "epochs": epoch + 1, "metrics": result, "backbone": WEIGHTS_NAME,
                "face_detector": "opencv-dnn", "crop_margin": .2}
    directory = model_directory(config)
    model_path, metadata_path = directory / "drowsy.pt", directory / "drowsy.json"
    if model_path.is_file():
        from .drivers.drowsy_model import DrowsyModel
        try:
            previous = DrowsyModel(model_path, metadata_path)
            old_predictions = [max(range(3), key=previous.predict(np.asarray(crops[i])).__getitem__)
                               for i in validation_indices]
            old_result = metrics_for(valid_y.tolist(), old_predictions)
        except (OSError, RuntimeError, ValueError) as exc:
            old_result = None
            LOGGER.warning("前モデルを評価できません。新しい学習モデルへ置き換えます: %s", exc)
        metadata["previous_metrics_same_validation"] = old_result
        if old_result is not None and result["balanced_accuracy"] < old_result["balanced_accuracy"]:
            metadata["published"] = False
            atomic_json(work / "training-report.json", metadata)
            LOGGER.warning("同じ評価写真で前モデルより精度が下がったため更新しません: 新%.3f / 前%.3f",
                           result["balanced_accuracy"], old_result["balanced_accuracy"])
            return metadata
    metadata["published"] = True
    network = torch.nn.Sequential(backbone, head).eval()
    scripted = torch.jit.script(network)
    fd, temporary = tempfile.mkstemp(prefix="drowsy.", suffix=".pt", dir=str(directory))
    os.close(fd)
    try:
        # Embedding metadata makes model publication a single atomic operation.
        torch.jit.save(scripted, temporary, _extra_files={"drowsy.json": json.dumps(metadata)})
        with open(temporary, "rb") as handle:
            os.fsync(handle.fileno())
        if model_path.is_file():
            shutil.copy2(model_path, directory / "drowsy.prev.pt")
        atomic_json(metadata_path, metadata)
        os.replace(temporary, model_path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    atomic_json(work / "training-report.json", metadata)
    LOGGER.info("学習完了: %s / 段階別正解率=%s / 混同行列=%s / 見逃し=%d / 誤検知=%d",
                model_path, result["accuracy_per_class"], result["confusion_matrix"],
                result["missed_drowsy"], result["false_drowsy"])
    return metadata


def maybe_train(config):
    if not config.raw.getboolean("drowsy_model", "auto_train", fallback=False):
        return
    photos, digest = scan_photos(photo_directory(config))
    check_counts(photos, config.raw.getint("drowsy_model", "min_per_class"))
    model_path = model_directory(config) / "drowsy.pt"
    if model_path.is_file():
        from .drivers.drowsy_model import DrowsyModel
        current = DrowsyModel(model_path, model_path.with_suffix(".json"))
        if current.metadata.get("photo_digest") == digest:
            LOGGER.info("学習写真に変更なし: 既存モデルを使用します。")
            return
    LOGGER.info("学習写真の変更を検出: 監視開始前に学習します。")
    train(config)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(Path(__file__).resolve().parent / "config.ini"))
    parser.add_argument("--epochs", type=int, default=30)
    parser.add_argument("--download-weights", action="store_true", help="公式の特徴抽出用重みを取得する")
    args = parser.parse_args(argv)
    if not 1 <= args.epochs <= 30:
        parser.error("epochs must be in 1..30")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        config = load_config(args.config)
        if args.download_weights:
            import torch
            directory = model_directory(config)
            directory.mkdir(parents=True, exist_ok=True)
            torch.hub.load_state_dict_from_url(WEIGHTS_URL, model_dir=str(directory), check_hash=True, map_location="cpu")
            LOGGER.info("重み取得完了: %s", directory / WEIGHTS_NAME)
        else:
            if hasattr(os, "nice"):
                os.nice(19)
            train(config, args.epochs)
    except KeyboardInterrupt:
        LOGGER.info("学習を中断しました。")
        return 130
    except Exception as exc:
        LOGGER.error("学習できません: %s", exc)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
