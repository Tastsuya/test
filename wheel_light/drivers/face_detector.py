"""Local OpenCV SSD face boxes, independent of the eye/pose landmark model."""
import math
from pathlib import Path


class DnnFaceDetector:
    def __init__(self, model_dir=None, confidence=0.7):
        import cv2
        if not math.isfinite(confidence) or not 0 < confidence <= 1:
            raise ValueError("face confidence must be in (0, 1]")
        directory = Path(model_dir) if model_dir else Path(__file__).resolve().parents[1] / "assets/models"
        definition = directory / "face_detector_deploy.prototxt"
        weights = directory / "res10_300x300_ssd_iter_140000_fp16.caffemodel"
        for path in (definition, weights):
            if not path.is_file():
                raise RuntimeError("DNN face model not found: %s" % path)
        self.cv2 = cv2
        self.confidence = confidence
        self.net = cv2.dnn.readNetFromCaffe(str(definition), str(weights))
        self.net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
        self.net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)

    def detect(self, image, bgr=True):
        import numpy as np
        height, width = image.shape[:2]
        bgr_image = image if bgr else self.cv2.cvtColor(image, self.cv2.COLOR_RGB2BGR)
        # OpenCV's opencv_fd sample: BGR, 300x300, mean=(104,177,123).
        blob = self.cv2.dnn.blobFromImage(
            bgr_image, 1.0, (300, 300), (104, 177, 123), swapRB=False, crop=False)
        self.net.setInput(blob)
        detections = self.net.forward().reshape(-1, 7)
        boxes = []
        for row in detections:
            if not np.isfinite(row).all() or row[2] < self.confidence or int(row[1]) != 1:
                continue
            x1, y1, x2, y2 = row[3:7] * (width, height, width, height)
            x1, y1 = max(0, math.floor(x1)), max(0, math.floor(y1))
            x2, y2 = min(width, math.ceil(x2)), min(height, math.ceil(y2))
            if x2 - x1 >= 30 and y2 - y1 >= 30:
                boxes.append((x1, y1, x2 - x1, y2 - y1))
        return boxes
