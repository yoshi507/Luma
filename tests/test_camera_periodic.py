"""v1.0.4 regression: auto brightness must not hold the webcam open.

Oliver's log: UI test match=True score=0.736, PAM attempt frames=0
"camera could not be opened" — the controller held V4L2 continuously
and the lock-signal release never freed it in time. Periodic sampling
(open -> warmup -> close per interval) is the fix; these tests pin it.
"""
import os

import numpy as np

from luma import face
from luma.camera import describe_camera_failure
from luma.controller import SAMPLE_WARMUP_FRAMES, Controller
from luma.settings import Settings


class CountingCam:
    """Fake camera recording open/close/capture counts."""

    def __init__(self, index=0, fail_open=False, fail_capture=False):
        self.index = index
        self.error = None
        self.opens = 0
        self.closes = 0
        self.captures = 0
        self.is_open = False
        self.fail_open = fail_open
        self.fail_capture = fail_capture

    def open(self):
        self.opens += 1
        if self.fail_open:
            self.error = "Camera 0 could not be opened."
            return False
        self.is_open = True
        return True

    def capture(self):
        self.captures += 1
        if self.fail_capture:
            return None, None, None
        frame = np.full((240, 320, 3), 120, dtype=np.uint8)
        return frame, None, None

    def close(self):
        self.closes += 1
        self.is_open = False


class FakeBacklight:
    name = "intel_backlight"
    percent = 50.0

    def set_percent(self, value):
        self.percent = value
        return True


def make_controller(cam):
    c = Controller(Settings())
    c.camera = cam
    c.backlight = FakeBacklight()   # VM has no /sys/class/backlight
    c.state["enabled"] = True
    return c


def test_sample_opens_and_closes_every_interval():
    cam = CountingCam()
    c = make_controller(cam)
    for _ in range(3):
        c._sample()
        # Device released after every sample — PAM can open it.
        assert cam.is_open is False
        assert c.state["camera_open"] is False
        assert c.state["camera_active"] is True
    assert cam.opens == 3
    assert cam.closes == 3
    # Warmup frames grabbed (exposure settle), last one kept.
    assert cam.captures == 3 * SAMPLE_WARMUP_FRAMES
    assert c.state["ambient"] is not None
    assert c.state["target_brightness"] is not None


def test_sample_closes_even_when_capture_fails():
    cam = CountingCam(fail_capture=True)
    c = make_controller(cam)
    c._sample()
    assert cam.opens == 1 and cam.closes == 1 and cam.is_open is False
    assert c.state["camera_active"] is False
    assert "preserved" in c.state["status"]


def test_sample_open_failure_closes_and_preserves():
    cam = CountingCam(fail_open=True)
    c = make_controller(cam)
    c._sample()
    assert cam.is_open is False
    assert c.state["camera_open"] is False
    assert c.state["camera_active"] is False


def test_preview_uses_periodic_snapshot_not_held_camera():
    cam = CountingCam()
    c = make_controller(cam)
    c._sample()
    # Preview frame available while device is closed.
    assert c.preview_frame() is not None
    assert cam.is_open is False
    first = c.preview_frame()
    c._sample()
    assert c.preview_frame() is not first  # refreshed next interval
    assert cam.is_open is False


def test_tick_between_samples_does_not_reopen_camera():
    cam = CountingCam()
    c = make_controller(cam)
    c.settings.update_interval = 30.0
    c._last_sample = float('-inf')
    c._tick(0.25)          # samples once
    assert cam.opens == 1
    c._tick(0.25)          # inside interval: no reopen
    c._tick(0.25)
    assert cam.opens == 1
    assert cam.is_open is False


def test_lock_pause_blocks_sampling_and_reports_change():
    cam = CountingCam()
    c = make_controller(cam)
    assert c.set_lock_paused(True) is True
    assert c.set_lock_paused(True) is False   # dedupe duplicate signals
    c._last_sample = float('-inf')
    c._tick(0.25)
    assert cam.opens == 0                     # never opens while locked
    assert c.set_lock_paused(False) is True
    c._tick(0.25)                             # resamples promptly
    assert cam.opens == 1 and cam.is_open is False


def test_borrow_camera_still_pauses_sampling():
    cam = CountingCam()
    c = make_controller(cam)
    with c.borrow_camera():
        c._last_sample = float('-inf')
        c._tick(0.25)
        assert cam.opens == 0
    c._tick(0.25)
    assert cam.opens == 1 and cam.is_open is False


# -- PAM helper camera-open behaviour ---------------------------------------

class FakeEngine:
    def embed(self, frame):
        return [1.0, 0.0], [0, 0, 10, 10] + [0.0] * 10


def test_verify_retries_until_camera_frees(tmp_path):
    face.save_embedding("no_glasses", [1.0, 0.0], home=tmp_path)
    attempts = {"n": 0}

    class FlakyCam(CountingCam):
        def open(self):
            attempts["n"] += 1
            if attempts["n"] < 3:   # busy for first two tries
                self.error = "busy"
                return False
            self.is_open = True
            return True

        def capture(self):
            return object(), None, None

    r = face.verify(home=tmp_path, engine=FakeEngine(), timeout=4,
                    require_liveness=False,
                    camera_factory=lambda: FlakyCam())
    assert r["match"] is True
    assert attempts["n"] == 3


def test_verify_camera_busy_does_not_burn_attempts(tmp_path):
    face.save_embedding("no_glasses", [1.0, 0.0], home=tmp_path)
    r = face.verify(home=tmp_path, engine=FakeEngine(), timeout=1.2,
                    camera_factory=lambda: CountingCam(fail_open=True))
    assert r["match"] is False
    assert r["frames"] == 0
    assert "camera could not be opened" in r["reason"]
    # No face was tried: attempt budget untouched, no cooldown.
    assert face.AttemptLimiter(home=tmp_path).check()[0] is True
    assert not (face.face_dir(tmp_path) / "attempts.json").exists()


def test_describe_camera_failure_missing_vs_permission_vs_busy(tmp_path):
    # Missing device.
    assert "missing" in describe_camera_failure(7, dev_root=str(tmp_path))
    # Present but not readable/writable.
    dev = tmp_path / "video0"
    dev.write_bytes(b"")
    os.chmod(dev, 0o000)
    try:
        if os.geteuid() != 0:  # root ignores mode bits
            assert "permission denied" in describe_camera_failure(
                0, dev_root=str(tmp_path))
    finally:
        os.chmod(dev, 0o600)
    # Present and accessible but open failed -> busy.
    assert "busy" in describe_camera_failure(0, dev_root=str(tmp_path))


def test_log_event_appends_to_unlock_log(tmp_path):
    face.log_event(tmp_path, "app", "screen locked via test")
    lines = face.recent_log(tmp_path)
    assert any("source=app" in ln and "screen locked" in ln
               for ln in lines)
