"""Photo labels, session-aware splitting, and paths shared by training/runtime."""
from dataclasses import dataclass
import hashlib
from pathlib import Path
import random

LABELS = ("awake", "sleepy", "sleeping")
EXTENSIONS = {".jpg", ".jpeg", ".png"}


def configured_path(config, key, default):
    path = Path(config.raw.get("drowsy_model", key, fallback=default)).expanduser()
    return path if path.is_absolute() else config.path.resolve().parent / path


def photo_directory(config):
    return configured_path(config, "photo_dir", "data/photos")


def model_directory(config):
    return configured_path(config, "model_dir", "assets/models")


@dataclass(frozen=True)
class Photo:
    path: Path
    label: int
    group: str


def scan_photos(directory):
    directory = Path(directory).resolve()
    photos = []
    digest = hashlib.sha256()
    for label, name in enumerate(LABELS):
        folder = directory / name
        for path in sorted(folder.rglob("*")) if folder.is_dir() else []:
            if not path.is_file() or path.suffix.lower() not in EXTENSIONS:
                continue
            if directory not in path.resolve().parents:
                raise ValueError("写真フォルダ外へのリンクは使用できません: %s" % path)
            relative = path.relative_to(folder)
            # A session name is shared across all three labels.
            group = relative.parts[0] if len(relative.parts) > 1 else "file:" + name + "/" + path.name
            photos.append(Photo(path, label, group))
            stat = path.stat()
            digest.update((str(path.relative_to(directory)) + ":%d:%d\n" % (stat.st_size, stat.st_mtime_ns)).encode())
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
    return photos, digest.hexdigest()


def check_counts(photos, minimum):
    counts = {name: sum(photo.label == index for photo in photos) for index, name in enumerate(LABELS)}
    if any(count < minimum for count in counts.values()):
        raise ValueError("写真不足: 各段階%d枚以上必要です。%s" % (minimum, counts))
    return counts


def split_photos(photos, seed=19):
    """Keep each named session entirely on one side, including across labels."""
    groups = sorted({photo.group for photo in photos})
    labels_by_group = {group: set() for group in groups}
    for photo in photos:
        labels_by_group[photo.group].add(photo.label)
    totals = [sum(label in labels_by_group[group] for group in groups) for label in range(3)]
    randomizer = random.Random(seed)
    # Search deterministic candidate partitions; both sides need every label.
    for _ in range(1000):
        randomizer.shuffle(groups)
        counts = [0, 0, 0]
        for count, group in enumerate(groups[:-1], 1):
            for label in labels_by_group[group]:
                counts[label] += 1
            # Small datasets may require more than 20% to cover all classes.
            if count >= max(1, round(len(groups) * .2)) and all(0 < counts[i] < totals[i] for i in range(3)):
                validation_groups = set(groups[:count])
                train = [i for i, photo in enumerate(photos) if photo.group not in validation_groups]
                validation = [i for i, photo in enumerate(photos) if photo.group in validation_groups]
                return train, validation
    raise ValueError("撮影単位を分けて評価できません。各段階を少なくとも2つの撮影サブフォルダに分けてください。")


def crop_face(rgb, box, margin=.2):
    height, width = rgb.shape[:2]
    x, y, w, h = box
    left, top = max(0, int(x - w * margin)), max(0, int(y - h * margin))
    right, bottom = min(width, int(x + w * (1 + margin))), min(height, int(y + h * (1 + margin)))
    if right <= left or bottom <= top:
        raise ValueError("invalid face crop")
    return rgb[top:bottom, left:right].copy()
