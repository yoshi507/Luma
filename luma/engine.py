"""Smart brightness engine.

Pure Python (numpy used opportunistically for frame stats) so every rule is
unit-testable with synthetic frames/values — no camera or backlight needed.

Pipeline:
  frame -> robust luminance (median + percentiles, not a plain average,
           so a bright window or a dark desk in frame doesn't dominate)
        -> exposure/gain compensation when the camera reports them
        -> ambient level 0..100 on a log scale (human brightness perception
           is roughly logarithmic)
        -> flash rejection (a jump must persist for N samples before it is
           believed; brief flashes / exposure hunts are ignored)
        -> EMA temporal smoothing
        -> calibration curve (dark/normal/bright anchors -> target %)
        -> sensitivity shaping, min/max clamp, absolute failsafe floor
        -> hysteresis deadband (no bouncing around a threshold)
        -> rate-limited smooth transition toward the target
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

FAILSAFE_FLOOR = 5.0  # percent — auto mode NEVER goes below this


def _percentile(sorted_vals, q: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = (len(sorted_vals) - 1) * q
    lo, hi = int(math.floor(pos)), int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    return float(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo))


def frame_luminance_stats(frame) -> dict:
    """Robust luminance stats from a frame.

    Accepts a numpy array (H x W or H x W x 3, BGR/RGB — luminance weights
    are close enough either way for ambient sensing) or nested lists.
    Downsamples first: ambient sensing needs ~64x48, not megapixels.
    """
    try:
        import numpy as np

        arr = np.asarray(frame, dtype=np.float32)
        if arr.ndim == 3:
            arr = arr[..., 0] * 0.114 + arr[..., 1] * 0.587 + arr[..., 2] * 0.299
        step_y = max(1, arr.shape[0] // 48)
        step_x = max(1, arr.shape[1] // 64)
        small = arr[::step_y, ::step_x]
        flat = np.sort(small.ravel())
        return {
            "median": float(np.median(flat)),
            "p25": float(np.percentile(flat, 25)),
            "p75": float(np.percentile(flat, 75)),
            "p90": float(np.percentile(flat, 90)),
            "mean": float(flat.mean()),
        }
    except ImportError:
        vals = []
        rows = list(frame)
        step_y = max(1, len(rows) // 48)
        for row in rows[::step_y]:
            row = list(row)
            step_x = max(1, len(row) // 64)
            for px in row[::step_x]:
                if isinstance(px, (list, tuple)):
                    vals.append(px[0] * 0.114 + px[1] * 0.587 + px[2] * 0.299)
                else:
                    vals.append(float(px))
        vals.sort()
        return {
            "median": _percentile(vals, 0.50),
            "p25": _percentile(vals, 0.25),
            "p75": _percentile(vals, 0.75),
            "p90": _percentile(vals, 0.90),
            "mean": sum(vals) / max(1, len(vals)),
        }


def ambient_from_stats(stats: dict, exposure: float | None = None,
                       gain: float | None = None,
                       ref_exposure: float = 100.0, ref_gain: float = 1.0) -> float:
    """Convert frame stats to an ambient level 0..100 (log scale).

    Uses a blend weighted to the median/upper quartile: the room's lit
    surfaces say more about ambient light than the darkest corner, while
    p90 alone would chase windows/lamps. Exposure/gain compensation undoes
    the camera's auto-exposure: if the camera doubled exposure to make a
    dark room look normal, the true ambient is half what the pixels say.
    """
    lum = 0.45 * stats["median"] + 0.35 * stats["p75"] + 0.20 * stats["p90"]
    lum = max(0.0, min(255.0, lum))
    if exposure and exposure > 0:
        lum *= max(0.05, min(20.0, ref_exposure / exposure))
    if gain and gain > 0:
        lum *= max(0.05, min(20.0, ref_gain / gain))
    lum = max(0.0, min(255.0, lum))
    # Log scale: equal ratios feel like equal steps.
    return 100.0 * math.log1p(lum) / math.log1p(255.0)


def target_for_ambient(ambient: float, *, calib_dark: float, calib_normal: float,
                       calib_bright: float, min_brightness: float,
                       max_brightness: float, sensitivity: float) -> float:
    """Piecewise calibration curve: dark->min-ish, normal->mid, bright->max."""
    lo = max(FAILSAFE_FLOOR, min_brightness)
    hi = max(lo, max_brightness)
    mid = lo + (hi - lo) * 0.55
    if ambient <= calib_dark:
        t = lo
    elif ambient <= calib_normal:
        f = (ambient - calib_dark) / max(1e-6, calib_normal - calib_dark)
        t = lo + (mid - lo) * f
    elif ambient <= calib_bright:
        f = (ambient - calib_normal) / max(1e-6, calib_bright - calib_normal)
        t = mid + (hi - mid) * f
    else:
        t = hi
    # Sensitivity bends the curve around the midpoint.
    if sensitivity != 1.0:
        frac = (t - lo) / max(1e-6, hi - lo)
        frac = frac ** (1.0 / sensitivity)
        t = lo + frac * (hi - lo)
    return max(FAILSAFE_FLOOR, min(100.0, t))


@dataclass
class BrightnessEngine:
    """Stateful filter: flash rejection + EMA + hysteresis + transitions."""

    ema_alpha: float = 0.35          # temporal smoothing per sample
    flash_jump: float = 28.0         # ambient jump considered suspicious
    flash_persist: int = 3           # samples a jump must persist to count
    deadband: float = 2.0            # % target change ignored (anti-bounce)
    _ema: float | None = None
    _pending: deque = field(default_factory=lambda: deque(maxlen=8))
    _accepted_target: float | None = None

    def reset(self) -> None:
        self._ema = None
        self._pending.clear()
        self._accepted_target = None

    @property
    def smoothed_ambient(self) -> float | None:
        return self._ema

    def feed(self, ambient: float) -> float:
        """Feed one ambient sample, return smoothed ambient."""
        ambient = max(0.0, min(100.0, float(ambient)))
        if self._ema is None:
            self._ema = ambient
            return self._ema
        if abs(ambient - self._ema) > self.flash_jump:
            # Suspicious jump (flash, exposure hunt, hand over lens...).
            # Only believe it if it persists, consistently, for N samples.
            self._pending.append(ambient)
            recent = list(self._pending)[-self.flash_persist:]
            if len(recent) == self.flash_persist and \
                    max(recent) - min(recent) < self.flash_jump * 0.6:
                self._ema = sum(recent) / len(recent)
                self._pending.clear()
            return self._ema
        self._pending.clear()
        self._ema += self.ema_alpha * (ambient - self._ema)
        return self._ema

    def target(self, settings) -> float | None:
        """Current target brightness %, with hysteresis applied."""
        if self._ema is None:
            return None
        raw = target_for_ambient(
            self._ema,
            calib_dark=settings.calib_dark, calib_normal=settings.calib_normal,
            calib_bright=settings.calib_bright,
            min_brightness=settings.min_brightness,
            max_brightness=settings.max_brightness,
            sensitivity=settings.sensitivity,
        )
        if self._accepted_target is None or \
                abs(raw - self._accepted_target) >= self.deadband:
            self._accepted_target = raw
        return self._accepted_target


def step_toward(current: float, target: float, max_delta: float) -> float:
    """Rate-limited smooth transition; never below the failsafe floor."""
    target = max(FAILSAFE_FLOOR, min(100.0, target))
    if current < target:
        return min(target, current + max_delta)
    return max(target, current - max_delta)
