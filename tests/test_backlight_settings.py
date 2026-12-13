import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luma.backlight import detect_backlight, detect_backlights
from luma.settings import Settings


def fake_sysfs(tmp_path, devices):
    root = tmp_path / "backlight"
    for name, max_b, cur, dev_type in devices:
        d = root / name
        d.mkdir(parents=True)
        (d / "max_brightness").write_text(str(max_b))
        (d / "brightness").write_text(str(cur))
        (d / "actual_brightness").write_text(str(cur))
        (d / "type").write_text(dev_type)
    return root


def test_intel_backlight_preferred(tmp_path):
    root = fake_sysfs(tmp_path, [
        ("acpi_video0", 100, 50, "firmware"),
        ("intel_backlight", 937, 468, "raw"),
    ])
    chosen = detect_backlight(root)
    assert chosen.name == "intel_backlight"
    assert abs(chosen.percent - 50) < 1


def test_no_backlight(tmp_path):
    assert detect_backlights(tmp_path / "missing") == []
    assert detect_backlight(tmp_path / "missing") is None


def test_set_percent_never_zero(tmp_path):
    root = fake_sysfs(tmp_path, [("intel_backlight", 1000, 500, "raw")])
    bl = detect_backlight(root)
    assert bl.set_percent(0)
    assert int((root / "intel_backlight" / "brightness").read_text()) >= 1
    assert bl.set_percent(150)
    assert int((root / "intel_backlight" / "brightness").read_text()) == 1000


def test_settings_roundtrip_and_clamp(tmp_path):
    path = tmp_path / "settings.json"
    s = Settings(min_brightness=1, sensitivity=99, calib_dark=80)
    s.save(path)
    loaded = Settings.load(path)
    assert loaded.min_brightness >= 5
    assert loaded.sensitivity <= 2.5
    assert loaded.calib_dark < loaded.calib_normal < loaded.calib_bright


def test_settings_missing_file_defaults(tmp_path):
    s = Settings.load(tmp_path / "nope.json")
    assert s.min_brightness == 15 and s.enabled is False
