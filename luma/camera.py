"""Webcam capture via OpenCV + V4L2. Privacy: frames live in memory only,
are downscaled for analysis, and are never written to disk or sent anywhere.
Degrades gracefully when OpenCV or a camera is missing."""
from __future__ import annotations

import glob
import os


def list_cameras() -> list[tuple[int, str]]:
    """[(index, label)] from /dev/video* (capture-capable nodes first)."""
    cams = []
    for dev in sorted(glob.glob("/dev/video*")):
        try:
            idx = int(dev.removeprefix("/dev/video"))
        except ValueError:
            continue
        name = ""
        try:
            name = open(f"/sys/class/video4linux/video{idx}/name").read().strip()
        except Exception:
            pass
        cams.append((idx, name or f"Camera {idx}"))
    return cams


class Camera:
    def __init__(self, index: int = 0, width: int = 320, height: int = 240):
        self.index = index
        self.width = width
        self.height = height
        self._cap = None
        self.error: str | None = None

    @property
    def is_open(self) -> bool:
        return self._cap is not None

    def open(self) -> bool:
        try:
            import cv2
        except ImportError:
            self.error = "OpenCV (python3-opencv) is not installed."
            return False
        cap = cv2.VideoCapture(self.index, cv2.CAP_V4L2)
        if not cap.isOpened():
            cap.release()
            self.error = f"Camera {self.index} could not be opened."
            return False
        # Small frames are plenty for ambient sensing and keep CPU/RAM low
        # on old hardware. Ask for manual-ish exposure where supported so
        # readings are steadier; compensation handles the rest.
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        self._cap = cap
        self.error = None
        return True

    def capture(self):
        """Return (frame, exposure, gain) or (None, None, None) on failure."""
        if self._cap is None:
            return None, None, None
        import cv2

        ok, frame = self._cap.read()
        if not ok or frame is None:
            return None, None, None
        exposure = self._cap.get(cv2.CAP_PROP_EXPOSURE) or None
        gain = self._cap.get(cv2.CAP_PROP_GAIN) or None
        # Many webcams report exposure in odd units / -1 when auto; only
        # trust plausible positive values, engine clamps the rest.
        if exposure is not None and not (0 < exposure < 100000):
            exposure = None
        if gain is not None and not (0 < gain < 1000):
            gain = None
        return frame, exposure, gain

    def close(self) -> None:
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None
