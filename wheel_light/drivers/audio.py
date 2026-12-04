import logging
import os
import shutil
import subprocess
import threading

LOGGER = logging.getLogger(__name__)


class AudioPlayer:
    def __init__(self, path, output_device="default", volume=100):
        self.path, self.output_device, self.volume = path, output_device, volume
        self._stop = threading.Event()
        self._process = None
        self._thread = None
        self._lock = threading.Lock()
        self._error = None
        if not os.path.isfile(path):
            LOGGER.warning("audio file does not exist: %s", path)

    def _command(self):
        suffix = os.path.splitext(self.path)[1].lower()
        if suffix == ".mp3":
            return ["mpg123", "-q", "-a", self.output_device, self.path]
        if suffix == ".wav":
            return ["aplay", "-q", "-D", self.output_device, self.path]
        raise ValueError("unsupported audio format: %s" % suffix)

    def check_available(self):
        if not os.path.isfile(self.path):
            raise RuntimeError("audio file does not exist: %s" % self.path)
        command = self._command()
        if shutil.which(command[0]) is None:
            raise RuntimeError("audio player not found: %s (use a WAV file with aplay)" % command[0])

    @property
    def error(self):
        return self._error

    def play_alert(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._error = None
        self._thread = threading.Thread(target=self._run, name="audio", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        # Synchronize with process creation so stop cannot miss a new child.
        with self._lock:
            process = self._process
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=0.4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if self._thread:
            self._thread.join(timeout=0.5)

    def close(self):
        self.stop()

    def _run(self):
        try:
            command = self._command()
        except ValueError as exc:
            self._error = str(exc)
            LOGGER.exception("audio disabled")
            return
        while not self._stop.is_set():
            try:
                with self._lock:
                    if self._stop.is_set():
                        return
                    self._process = subprocess.Popen(command)
                    process = self._process
                returncode = process.wait()
                if returncode != 0 and not self._stop.is_set():
                    self._error = "audio player exited with status %s; check output device %s" % (
                        returncode, self.output_device)
                    LOGGER.error(self._error)
                    return
            except OSError as exc:
                self._error = str(exc)
                LOGGER.exception("audio playback failed")
                return
            finally:
                with self._lock:
                    self._process = None
            if self._stop.wait(0.05):
                return
