"""Webcam capture via OpenCV + V4L2. Privacy: frames live in memory only,
are downscaled for analysis, and are never written to disk or sent anywhere.
Degrades gracefully when OpenCV or a camera is missing."""
from __future__ import annotations

import glob
import os
import stat


def camera_holders(index: int, proc_root: str = "/proc") -> list[str]:
    """Best-effort list of processes holding /dev/video<index> open.

    Scans /proc/*/fd symlinks (readable for our own processes; other
    users' may be hidden). Used only for diagnostics in the unlock log
    so "camera busy" can name the holder instead of guessing.
    """
    target = f"/dev/video{index}"
    holders = []
    try:
        pids = [p for p in os.listdir(proc_root) if p.isdigit()]
    except Exception:
        return holders
    for pid in pids:
        fd_dir = os.path.join(proc_root, pid, "fd")
        try:
            fds = os.listdir(fd_dir)
        except Exception:
            continue
        for fd in fds:
            try:
                if os.readlink(os.path.join(fd_dir, fd)) != target:
                    continue
            except Exception:
                continue
            name = ""
            try:
                with open(os.path.join(proc_root, pid, "comm")) as fh:
                    name = fh.read().strip()
            except Exception:
                pass
            holders.append(f"{name or 'pid'}[{pid}]")
            break
    return holders


def camera_device_status(index: int, dev_root: str = "/dev",
                         proc_root: str = "/proc") -> dict:
    """Distinguish missing vs permission-denied vs busy for diagnostics.

    Returns {path, exists, readable, writable, mode, holders}. Never
    raises — this runs on the PAM auth path.
    """
    path = os.path.join(dev_root, f"video{index}")
    status = {"path": path, "exists": False, "readable": False,
              "writable": False, "mode": None, "holders": []}
    try:
        st = os.stat(path)
        status["exists"] = True
        status["mode"] = stat.filemode(st.st_mode)
        status["readable"] = os.access(path, os.R_OK)
        status["writable"] = os.access(path, os.W_OK)
    except Exception:
        return status
    if dev_root == "/dev":
        status["holders"] = camera_holders(index, proc_root)
    return status


def describe_camera_failure(index: int, dev_root: str = "/dev",
                            proc_root: str = "/proc") -> str:
    """Human reason a camera open failed: missing / permission / busy."""
    st = camera_device_status(index, dev_root, proc_root)
    if not st["exists"]:
        return (f"camera device {st['path']} missing "
                f"(no such device — wrong camera index or unplugged?)")
    if not (st["readable"] and st["writable"]):
        return (f"camera device {st['path']} permission denied "
                f"(mode {st['mode']}, readable={st['readable']} "
                f"writable={st['writable']} — is the user in the "
                f"'video' group?)")
    holders = ", ".join(st["holders"]) or "holder not visible"
    return (f"camera {st['path']} busy (open failed after retries; "
            f"held by: {holders})")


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
