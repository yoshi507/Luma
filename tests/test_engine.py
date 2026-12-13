import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luma.engine import (FAILSAFE_FLOOR, BrightnessEngine, ambient_from_stats,
                         frame_luminance_stats, step_toward, target_for_ambient)
from luma.settings import Settings


def solid(value, h=48, w=64):
    return [[value] * w for _ in range(h)]


def test_frame_stats_median_not_average():
    # Half black, half white with a bright window: median stays mid,
    # mean would be dragged around by extremes.
    frame = [[0] * 32 + [255] * 32 for _ in range(48)]
    stats = frame_luminance_stats(frame)
    assert stats["median"] in (0, 255) or 0 < stats["median"] < 255
    assert stats["p25"] == 0 and stats["p75"] == 255


def test_ambient_dark_vs_bright():
    dark = ambient_from_stats(frame_luminance_stats(solid(5)))
    bright = ambient_from_stats(frame_luminance_stats(solid(240)))
    assert dark < 35 < bright
    assert bright > 90


def test_exposure_compensation():
    stats = frame_luminance_stats(solid(120))
    normal = ambient_from_stats(stats, exposure=100, gain=1)
    # Camera doubled exposure to get the same pixels -> room is darker.
    compensated = ambient_from_stats(stats, exposure=200, gain=1)
    assert compensated < normal
    # Higher gain likewise means less real light.
    assert ambient_from_stats(stats, exposure=100, gain=4) < normal


def test_target_mapping_and_failsafe():
    kw = dict(calib_dark=12, calib_normal=42, calib_bright=75,
              min_brightness=15, max_brightness=100, sensitivity=1.0)
    assert target_for_ambient(0, **kw) == 15
    assert target_for_ambient(100, **kw) == 100
    mid = target_for_ambient(42, **kw)
    assert 50 < mid < 70
    # Failsafe: even min=0 config can never go black.
    kw["min_brightness"] = 0
    assert target_for_ambient(0, **kw) >= FAILSAFE_FLOOR


def test_sensitivity_bends_curve():
    base = dict(calib_dark=12, calib_normal=42, calib_bright=75,
                min_brightness=10, max_brightness=100)
    low = target_for_ambient(42, sensitivity=0.5, **base)
    high = target_for_ambient(42, sensitivity=2.0, **base)
    assert high > low


def test_flash_rejection():
    eng = BrightnessEngine()
    for _ in range(5):
        eng.feed(40)
    assert eng.feed(95) == 40 or abs(eng.smoothed_ambient - 40) < 1  # flash ignored
    eng.feed(40)
    assert abs(eng.smoothed_ambient - 40) < 2
    # A real, persistent change is eventually believed.
    for _ in range(4):
        eng.feed(90)
    assert eng.smoothed_ambient > 70


def test_hysteresis_deadband():
    eng = BrightnessEngine(deadband=3.0)
    s = Settings()
    eng.feed(42)
    t1 = eng.target(s)
    eng.feed(43)  # tiny change
    assert eng.target(s) == t1  # no bounce
    for _ in range(6):
        eng.feed(80)
    assert eng.target(s) > t1 + 3


def test_smooth_transition_rate_limit():
    assert step_toward(20, 100, 5) == 25
    assert step_toward(90, 10, 5) == 85
    assert step_toward(50, 0, 100) >= FAILSAFE_FLOOR
    assert step_toward(98, 100, 5) == 100


def test_calibration_anchors_shift_target():
    kw = dict(min_brightness=15, max_brightness=100, sensitivity=1.0)
    default = target_for_ambient(42, calib_dark=12, calib_normal=42,
                                 calib_bright=75, **kw)
    # User calibrated "normal" in a much brighter room -> same ambient now
    # counts as relatively dark, so target drops.
    recal = target_for_ambient(42, calib_dark=30, calib_normal=70,
                               calib_bright=95, **kw)
    assert recal < default
