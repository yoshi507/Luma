"""Background controller: camera -> engine -> backlight, on a thread.

State is exposed as a plain dict snapshot for the UI/tray to poll; the UI
never touches the camera or sysfs directly.
"""
from __future__ import annotations

import contextlib
import threading
import time

from . import backlight as bl
from .camera import Camera
from .engine import BrightnessEngine, ambient_from_stats, frame_luminance_stats, step_toward
from .settings import Settings

MANUAL_OVERRIDE_SECONDS = 120.0

# Periodic sampling (v1.0.4): auto brightness must NOT hold the webcam
# open continuously. Holding V4L2 open blocked the PAM face-verify
# helper at the lock screen ("camera could not be opened", frames=0)
# even though recognition matched in the UI test, and the lock-signal
# release was racy/not always delivered. Instead each sample opens the
# camera, grabs a few warmup frames so auto-exposure settles, uses the
# last one, and closes immediately — the device is free for face
# unlock except for well under a second per update interval, and the
# helper's retry-open loop covers those brief moments.
SAMPLE_WARMUP_FRAMES = 4        # discard all but the last
SAMPLE_MAX_OPEN_SECONDS = 1.0   # hard cap on how long a sample holds it


class Controller:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.engine = BrightnessEngine()
        self.backlight = bl.detect_backlight()
        self.camera = Camera(settings.camera_index)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._pre_auto_brightness: float | None = None
        self._last_set: float | None = None
        self._override_until = 0.0
        self._camera_paused = False
        self._lock_paused = False  # screen locked: release webcam for PAM
        self.state = {
            "enabled": False,
            # camera_active: sensor working (last sample succeeded).
            # camera_open: device literally open right now — only true
            # for the brief sampling moment (v1.0.4 periodic capture).
            "camera_active": False,
            "camera_open": False,
            "camera_error": None,
            "ambient": None,          # 0..100 smoothed
            "ambient_raw": None,
            "current_brightness": self.backlight.percent if self.backlight else None,
            "target_brightness": None,
            "backlight_name": self.backlight.name if self.backlight else None,
            "manual_override": False,
            "status": "Off",
        }

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="luma", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self.set_enabled(False)
        self._stop.set()
        self.camera.close()

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            was = self.state["enabled"]
            self.state["enabled"] = enabled
            self.settings.enabled = enabled
            if enabled and not was:
                self.engine.reset()
                self._override_until = 0.0
                if self.backlight:
                    self._pre_auto_brightness = self.backlight.percent
                self.state["status"] = "Starting camera…"
            elif was and not enabled:
                self.camera.close()
                self.state["camera_active"] = False
                self.state["camera_open"] = False
                self.state["status"] = "Off"
                if self.settings.restore_on_disable and self.backlight \
                        and self._pre_auto_brightness is not None:
                    self.backlight.set_percent(self._pre_auto_brightness)
                    self._last_set = self._pre_auto_brightness
        self.settings.save()

    @contextlib.contextmanager
    def borrow_camera(self):
        """Pause auto-brightness capture and release the V4L2 device so
        face enrollment/test can open the same webcam. Without this the
        second open contends with the controller's continuous capture
        and enrollment silently gets no usable frames. Auto brightness
        resumes (reopening the camera) on exit, even on error."""
        with self._lock:
            self._camera_paused = True
            self.camera.close()
            self.state["camera_active"] = False
            self.state["camera_open"] = False
            if self.state["enabled"]:
                self.state["status"] = "Camera in use by Face Unlock…"
        try:
            yield
        finally:
            with self._lock:
                self._camera_paused = False
                self._last_sample = float('-inf')  # resample promptly

    def set_lock_paused(self, locked: bool) -> bool:
        """Screen lock/unlock hook (app subscribes to the screensaver
        DBus signal). While locked, auto brightness must RELEASE the
        webcam: the PAM face-verify helper needs to open it, and the
        controller holding V4L2 open was contending with unlock
        attempts at the screensaver. Resumes sampling on unlock."""
        with self._lock:
            changed = self._lock_paused != bool(locked)
            self._lock_paused = bool(locked)
            if locked:
                self.camera.close()
                self.state["camera_active"] = False
                self.state["camera_open"] = False
                if self.state["enabled"]:
                    self.state["status"] = "Screen locked — camera released"
            else:
                self._last_sample = float('-inf')  # resample promptly
            return changed

    def apply_settings(self) -> None:
        """Called after settings change; reopen camera if index changed."""
        if self.camera.index != self.settings.camera_index:
            self.camera.close()
            self.state["camera_open"] = False
            self.camera = Camera(self.settings.camera_index)
            self.engine.reset()
        self.settings.save()

    def calibrate(self, which: str) -> float | None:
        """Set dark/normal/bright anchor from the current smoothed ambient."""
        ambient = self.state.get("ambient")
        if ambient is None:
            return None
        setattr(self.settings, f"calib_{which}", round(float(ambient), 1))
        self.settings.clamp().save()
        return ambient

    # -- main loop ---------------------------------------------------------
    def _run(self) -> None:
        last_tick = time.monotonic()
        while not self._stop.is_set():
            now = time.monotonic()
            dt = now - last_tick
            last_tick = now
            try:
                self._tick(dt)
            except Exception as exc:  # never let the daemon die silently
                with self._lock:
                    self.state["status"] = f"Error: {exc}"
            # Wake often enough for smooth transitions; camera sampling is
            # throttled inside _tick by update_interval.
            self._stop.wait(0.25)

    # -inf, not 0.0: time.monotonic() can be < update_interval
    # on a freshly booted machine, delaying the first sample.
    _last_sample = float('-inf')

    def _tick(self, dt: float) -> None:
        with self._lock:
            enabled = self.state["enabled"]
            current = self.backlight.percent if self.backlight else None
            self.state["current_brightness"] = current
            if not enabled:
                return
            if self._camera_paused or self._lock_paused:
                return  # enrollment/test or PAM unlock owns the webcam
            if self.backlight is None:
                self.backlight = bl.detect_backlight()
                self.state["backlight_name"] = \
                    self.backlight.name if self.backlight else None
                if self.backlight is None:
                    self.state["status"] = "No backlight device found"
                    return

            # Manual override: someone changed brightness externally
            # (e.g. Mint slider / Fn keys) since our last write.
            if current is not None and self._last_set is not None \
                    and abs(current - self._last_set) > 3.0 \
                    and time.monotonic() >= self._override_until:
                self._override_until = time.monotonic() + MANUAL_OVERRIDE_SECONDS
                self.settings.last_manual_brightness = round(current, 1)
                self.settings.save()
            self.state["manual_override"] = time.monotonic() < self._override_until

            # Camera sampling at the configured interval.
            if time.monotonic() - self._last_sample >= self.settings.update_interval:
                self._last_sample = time.monotonic()
                self._sample()

            # Smooth transition toward target (paused during override).
            target = self.state["target_brightness"]
            if target is not None and current is not None \
                    and not self.state["manual_override"] \
                    and self.state["camera_active"]:
                nxt = step_toward(current, target,
                                  self.settings.transition_speed * max(dt, 0.01))
                if abs(nxt - current) >= 0.5:
                    if self.backlight.set_percent(nxt):
                        self._last_set = nxt
                        self.state["current_brightness"] = nxt
                    else:
                        self.state["status"] = "Could not write brightness (permissions?)"

    def _sample(self) -> None:
        """One periodic sample: open -> warmup frames -> close.

        The device is released immediately afterwards (v1.0.4) so the
        PAM face-verify helper can open the webcam at the lock screen;
        previously the controller held it open continuously and unlock
        attempts got frames=0 "camera could not be opened". Preview
        uses the stored snapshot frame, refreshed each interval.
        """
        frame = exposure = gain = None
        try:
            if not self.camera.open():
                # Camera missing/disconnected/busy: stop adjusting,
                # preserve current brightness (hardware fallback).
                self.state["camera_active"] = False
                self.state["camera_error"] = self.camera.error
                self.state["status"] = self.camera.error or "No camera"
                return
            self.state["camera_open"] = True
            # Warmup: first frames after open have unsettled
            # auto-exposure; discard them, keep the last, but never
            # hold the device longer than SAMPLE_MAX_OPEN_SECONDS.
            deadline = time.monotonic() + SAMPLE_MAX_OPEN_SECONDS
            for _ in range(SAMPLE_WARMUP_FRAMES):
                got, exp, gn = self.camera.capture()
                if got is None:
                    break
                frame, exposure, gain = got, exp, gn
                if time.monotonic() >= deadline:
                    break
        finally:
            # ALWAYS release, even on error — this is the whole fix.
            self.camera.close()
            self.state["camera_open"] = False
        if frame is None:
            self.state["camera_active"] = False
            self.state["camera_error"] = "Camera disconnected — brightness preserved."
            self.state["status"] = self.state["camera_error"]
            return
        self.state["camera_active"] = True
        self.state["camera_error"] = None
        self.state["last_frame"] = frame  # memory only, for optional preview
        stats = frame_luminance_stats(frame)
        raw = ambient_from_stats(stats, exposure, gain)
        smoothed = self.engine.feed(raw)
        self.state["ambient_raw"] = round(raw, 1)
        self.state["ambient"] = round(smoothed, 1)
        target = self.engine.target(self.settings)
        self.state["target_brightness"] = round(target, 1) if target is not None else None
        if self.state["manual_override"]:
            self.state["status"] = "Manual override — automation paused"
        else:
            self.state["status"] = "Auto brightness active"

    def snapshot(self) -> dict:
        with self._lock:
            return {k: v for k, v in self.state.items() if k != "last_frame"}

    def preview_frame(self):
        with self._lock:
            return self.state.get("last_frame")
