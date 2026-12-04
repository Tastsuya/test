import logging

LOGGER = logging.getLogger(__name__)


class OpenCVCamera:
    def __init__(self, index=0, width=640, height=480, fps=15):
        try:
            import cv2
        except ImportError as exc:
            raise RuntimeError("opencv-python is required for camera input") from exc
        self.cv2 = cv2
        self.capture = cv2.VideoCapture(index)
        if not self.capture.isOpened():
            raise RuntimeError("could not open camera %s" % index)
        self.capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        self.capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        self.capture.set(cv2.CAP_PROP_FPS, fps)

    def read(self):
        ok, frame = self.capture.read()
        if not ok:
            raise RuntimeError("camera frame capture failed")
        return frame

    def stop(self):
        if self.capture:
            self.capture.release()
            self.capture = None

    def close(self):
        self.stop()


class Picamera2Source:
    """Return RGB arrays, matching analyzers called with bgr=False."""

    def __init__(self, width=640, height=480, fps=15):
        try:
            from picamera2 import Picamera2
        except Exception as exc:
            raise RuntimeError(
                "Picamera2 could not be imported; check Picamera2, NumPy, and simplejpeg compatibility: %s"
                % exc
            ) from exc
        self.camera = Picamera2()
        # libcamera names packed formats in reverse byte order: BGR888 yields
        # [R,G,B] arrays. RGB888 would feed BGR into our RGB callers.
        # https://datasheets.raspberrypi.com/camera/picamera2-manual.pdf
        config = self.camera.create_video_configuration(
            main={"size": (width, height), "format": "BGR888"},
            controls={"FrameRate": fps})
        self.camera.configure(config)
        self.camera.start()

    def read(self):
        return self.camera.capture_array()

    def stop(self):
        self.camera.stop()

    def close(self):
        self.stop()
