import logging
import math
from pathlib import Path

from ..core.models import FaceObservation
from ..photos import crop_face

LOGGER = logging.getLogger(__name__)


# Generic face geometry in camera-aligned axes: x right, y down, z away.
# Nose, chin, image-left/right outer eye corners, image-left/right mouth corners.
# Units are arbitrary; proportions and landmark correspondence matter to PnP.
POSE_LANDMARKS = (30, 8, 36, 45, 48, 54)
FACE_MODEL_POINTS = ((0, 0, 0), (0, 63.6, 12.5),
                     (-43.3, -32.7, 26), (43.3, -32.7, 26),
                     (-28.9, 28.9, 24.1), (28.9, 28.9, 24.1))


def estimate_head_pose(points, image_shape, cv2_module=None):
    """Approximate (yaw, pitch, roll) or None; pitch is positive downward.

    Uses a generic face and an approximate pinhole camera (f=max(width,height),
    no distortion). Angles need validation on the installed camera and user.
    Rejects poses behind the camera and poor landmark fits.
    https://docs.opencv.org/4.x/d5/d1f/calib3d_solvePnP.html
    """
    import numpy as np
    if image_shape is None or len(image_shape) < 2:
        return None
    height, width = image_shape[:2]
    if min(height, width) <= 0:
        return None
    points = np.asarray(points, dtype=np.float64)
    if points.shape != (68, 2) or not np.isfinite(points).all():
        return None
    image_points = np.ascontiguousarray(points[list(POSE_LANDMARKS)])
    eye_span = float(np.linalg.norm(image_points[3] - image_points[2]))
    if eye_span < 8:
        return None
    cv = cv2_module
    if cv is None:
        import cv2 as cv
    model = np.asarray(FACE_MODEL_POINTS, dtype=np.float64)
    focal = float(max(width, height))
    camera = np.array(((focal, 0, width / 2), (0, focal, height / 2), (0, 0, 1)))
    distortion = np.zeros((4, 1))
    try:
        ok, rotation, translation = cv.solvePnP(
            model, image_points, camera, distortion, flags=cv.SOLVEPNP_ITERATIVE)
        if not ok or not np.isfinite(rotation).all() or not np.isfinite(translation).all():
            return None
        matrix, _ = cv.Rodrigues(rotation)
        camera_points = (matrix @ model.T).T + translation.reshape(1, 3)
        if (camera_points[:, 2] <= 0).any():
            return None
        projected, _ = cv.projectPoints(model, rotation, translation, camera, distortion)
        error = float(np.sqrt(np.mean(np.sum((projected.reshape(-1, 2) - image_points) ** 2, axis=1))))
        if error > eye_span * 0.15:
            return None
        # R = Rz(roll) Ry(yaw) Rx(pitch). Positive pitch turns the nose down.
        yaw = math.asin(max(-1.0, min(1.0, -float(matrix[2, 0]))))
        pitch = math.atan2(float(matrix[2, 1]), float(matrix[2, 2]))
        roll = math.atan2(float(matrix[1, 0]), float(matrix[0, 0]))
        angles = tuple(math.degrees(angle) for angle in (yaw, pitch, roll))
        return angles if all(math.isfinite(angle) and abs(angle) < 85 for angle in angles) else None
    except cv.error:
        return None


def matrix_to_euler(matrix):
    """Return yaw, pitch, roll in degrees for a 3x3 rotation matrix."""
    r20 = max(-1.0, min(1.0, float(matrix[2][0])))
    pitch = math.asin(-r20)
    if abs(math.cos(pitch)) > 1e-6:
        yaw = math.atan2(float(matrix[1][0]), float(matrix[0][0]))
        roll = math.atan2(float(matrix[2][1]), float(matrix[2][2]))
    else:
        yaw = math.atan2(-float(matrix[0][1]), float(matrix[1][1]))
        roll = 0.0
    return tuple(math.degrees(value) for value in (yaw, pitch, roll))


class FaceAnalyzer:
    """MediaPipe Tasks adapter.

    The exact landmark model is deliberately kept outside the domain layer. This
    class returns a FaceObservation even when a frame has no detectable face.
    """

    def __init__(self, model_path):
        try:
            from mediapipe.tasks import python
            from mediapipe.tasks.python import vision
        except ImportError as exc:
            raise RuntimeError("mediapipe is required for face analysis") from exc
        base = python.BaseOptions(model_asset_path=model_path)
        options = vision.FaceLandmarkerOptions(
            base_options=base, running_mode=vision.RunningMode.VIDEO,
            num_faces=1, output_face_blendshapes=True,
            output_facial_transformation_matrixes=True)
        self.landmarker = vision.FaceLandmarker.create_from_options(options)
        self.latest = None

    def analyze(self, image, t, bgr=False):
        import mediapipe as mp
        rgb = image[:, :, ::-1] if bgr and getattr(image, "shape", (0, 0, 0))[-1] == 3 else image
        result = self.landmarker.detect_for_video(
            mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), int(t * 1000))
        if not result.face_landmarks:
            self.latest = None
            return FaceObservation(t, False, pose_valid=False)
        height, width = rgb.shape[:2]
        landmarks = result.face_landmarks[0]
        left, right = min(p.x for p in landmarks) * width, max(p.x for p in landmarks) * width
        top, bottom = min(p.y for p in landmarks) * height, max(p.y for p in landmarks) * height
        self.latest = crop_face(rgb, (left, top, right - left, bottom - top))
        blends = {}
        if result.face_blendshapes:
            blends = {item.category_name: item.score for item in result.face_blendshapes[0]}
        yaw = pitch = roll = 0.0
        if result.facial_transformation_matrixes:
            matrix = result.facial_transformation_matrixes[0]
            yaw, pitch, roll = matrix_to_euler(matrix)
        return FaceObservation(t, True, blends.get("eyeBlinkLeft"),
                               blends.get("eyeBlinkRight"), yaw, pitch, roll,
                               pose_valid=bool(result.facial_transformation_matrixes))

    def latest_crop(self):
        return self.latest

    def close(self):
        self.landmarker.close()


class OpenCVFaceAnalyzer:
    """Measure eyelid opening and approximate pose using OpenCV LBF landmarks."""

    def __init__(self, cascade_path=None, model_path=None, ear_closed=0.18, ear_open=0.24,
                 face_detector="auto"):
        try:
            import cv2
        except ImportError as exc:
            raise RuntimeError("OpenCV is required for the fallback face detector") from exc
        if not (math.isfinite(ear_closed) and math.isfinite(ear_open)
                and 0 < ear_closed < ear_open < 1):
            raise ValueError("EAR thresholds must satisfy 0 < ear_closed < ear_open < 1")
        self.ear_closed, self.ear_open = ear_closed, ear_open
        self.cv2 = cv2
        if face_detector not in ("auto", "dnn", "haar"):
            raise ValueError("face_detector must be auto, dnn or haar")
        self.face_detector = "haar" if cascade_path and face_detector == "auto" else face_detector
        self.dnn_detector = None
        if self.face_detector != "haar":
            from .face_detector import DnnFaceDetector
            try:
                self.dnn_detector = DnnFaceDetector()
                self.face_detector = "dnn"
            except (RuntimeError, cv2.error) as exc:
                if self.face_detector == "dnn":
                    raise RuntimeError("DNN face detector could not initialize: %s" % exc) from exc
                LOGGER.warning("DNN顔検出を使用できないためHaarを使います: %s", exc)
                self.face_detector = "haar"
        if self.face_detector == "haar":
            cascade_dir = Path("/usr/share/opencv4/haarcascades")
            path = str(cascade_path or cascade_dir / "haarcascade_frontalface_alt2.xml")
            self.detector = cv2.CascadeClassifier(path)
            if self.detector.empty():
                raise RuntimeError("could not load face cascade: %s" % path)
            fallback_path = str(cascade_dir / ("haarcascade_frontalface_alt2.xml" if cascade_path else
                                               "haarcascade_frontalface_default.xml"))
            self.fallback_detector = cv2.CascadeClassifier(fallback_path)
            if self.fallback_detector.empty():
                raise RuntimeError("could not load face cascade: %s" % fallback_path)
            self.contrast = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        LOGGER.info("顔検出方式: %s / 目の開閉・顔向き: LBFランドマーク", self.face_detector.upper())
        model = (Path(model_path) if model_path else
                 Path(__file__).resolve().parents[1] / "assets/models/lbfmodel.yaml")
        if not model.is_file():
            raise RuntimeError("OpenCV landmark model not found: %s; place lbfmodel.yaml in assets/models or pass --model" % model)
        if not hasattr(cv2, "face") or not hasattr(cv2.face, "createFacemarkLBF"):
            raise RuntimeError("OpenCV contrib face module is required for eyelid detection")
        self.facemark = cv2.face.createFacemarkLBF()
        self.facemark.loadModel(str(model))

    def _blink_score(self, ear):
        if ear is None or not math.isfinite(ear):
            return None
        # Explicit boundaries avoid floating point rounding retaining the old
        # eye state at an exactly calibrated open/closed threshold.
        if ear <= self.ear_closed:
            return min(1.0, 0.6 + (self.ear_closed - ear) * 0.2 /
                       (self.ear_open - self.ear_closed))
        if ear >= self.ear_open:
            return max(0.0, 0.4 - (ear - self.ear_open) * 0.2 /
                       (self.ear_open - self.ear_closed))
        # Map the EAR boundaries to the shared filter's 0.6/0.4 hysteresis.
        return max(0.0, min(1.0, 0.6 + (self.ear_closed - ear) * 0.2 /
                            (self.ear_open - self.ear_closed)))

    def analyze(self, image, t, bgr=True):
        self._latest = None
        gray = self.cv2.cvtColor(image, self.cv2.COLOR_BGR2GRAY if bgr else self.cv2.COLOR_RGB2GRAY)
        if self.face_detector == "dnn":
            faces = self.dnn_detector.detect(image, bgr=bgr)
        else:
            # Original pixels are used for the second cascade and LBF fitting.
            normalized = self.contrast.apply(gray)
            options = dict(scaleFactor=1.05, minNeighbors=4, minSize=(30, 30))
            faces = self.detector.detectMultiScale(normalized, **options)
            if len(faces) == 0:
                faces = self.fallback_detector.detectMultiScale(gray, **options)
        if len(faces) == 0:
            return FaceObservation(t, False, pose_valid=False)
        import numpy as np
        face = max(faces, key=lambda face: face[2] * face[3])
        if getattr(image, "shape", None) is not None:
            self._latest = crop_face(image[:, :, ::-1] if bgr else image, face)
        ok, shapes = self.facemark.fit(gray, np.asarray([face], dtype=np.int32))
        if not ok or len(shapes) == 0:
            return FaceObservation(t, True, None, None, pose_valid=False)
        points = np.asarray(shapes[0]).reshape(-1, 2)
        if points.shape != (68, 2) or not np.isfinite(points).all():
            return FaceObservation(t, True, None, None, pose_valid=False)
        ear_l = eye_aspect_ratio(points[42:48])
        ear_r = eye_aspect_ratio(points[36:42])
        pose = estimate_head_pose(points, getattr(image, "shape", None), self.cv2)
        return FaceObservation(t, True, self._blink_score(ear_l), self._blink_score(ear_r),
                               *(pose or (0.0, 0.0, 0.0)),
                               ear_l=ear_l, ear_r=ear_r, pose_valid=pose is not None)

    def latest_crop(self):
        return getattr(self, "_latest", None)

    def close(self):
        pass


def eye_aspect_ratio(points):
    """Six eyelid contour points -> opening/width ratio; pupils are not used."""
    if len(points) != 6 or not all(math.isfinite(float(v)) for p in points for v in p):
        return None

    def distance(a, b):
        return math.hypot(float(a[0]) - float(b[0]), float(a[1]) - float(b[1]))

    width = distance(points[0], points[3])
    if width < 2.0:
        return None
    ratio = (distance(points[1], points[5]) + distance(points[2], points[4])) / (2 * width)
    return ratio if 0 <= ratio <= 0.6 else None
