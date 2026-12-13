"""Display backlight control via Linux sysfs, with logind fallback.

Detection is dynamic — nothing is hardcoded. Devices under
/sys/class/backlight are ranked: intel_backlight first (Oliver's Acer and
most Intel laptops; respects the existing Intel backlight setup), then
other 'raw'/'platform' devices, firmware/ACPI devices last.

Writes try, in order:
  1. sysfs brightness file directly (works when the udev rule shipped in
     the .deb has granted the video group write access, or as root)
  2. systemd-logind Session.SetBrightness over D-Bus (gdbus) — works for
     the active local session with no extra permissions
"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

SYSFS_ROOT = Path("/sys/class/backlight")


@dataclass
class Backlight:
    name: str
    path: Path
    max_brightness: int
    type: str = ""

    def _read_int(self, fname: str) -> int | None:
        try:
            return int((self.path / fname).read_text().strip())
        except Exception:
            return None

    @property
    def raw(self) -> int | None:
        return self._read_int("actual_brightness") or self._read_int("brightness")

    @property
    def percent(self) -> float | None:
        raw = self.raw
        if raw is None or self.max_brightness <= 0:
            return None
        return 100.0 * raw / self.max_brightness

    def set_percent(self, percent: float) -> bool:
        percent = max(0.0, min(100.0, percent))
        raw = int(round(percent / 100.0 * self.max_brightness))
        raw = max(1, min(self.max_brightness, raw))  # never fully black
        # 1) direct sysfs
        try:
            (self.path / "brightness").write_text(str(raw))
            return True
        except Exception:
            pass
        # 2) logind SetBrightness(subsystem, name, value)
        try:
            r = subprocess.run(
                ["gdbus", "call", "--system", "--dest", "org.freedesktop.login1",
                 "--object-path", "/org/freedesktop/login1/session/self",
                 "--method", "org.freedesktop.login1.Session.SetBrightness",
                 "backlight", self.name, str(raw)],
                capture_output=True, timeout=5)
            return r.returncode == 0
        except Exception:
            return False


def _rank(name: str, dev_type: str) -> int:
    if name == "intel_backlight":
        return 0
    if name.startswith("intel_"):
        return 1
    if dev_type == "raw":
        return 2
    if dev_type == "platform":
        return 3
    return 4  # firmware / acpi_video etc.


def detect_backlights(root: Path = SYSFS_ROOT) -> list[Backlight]:
    found = []
    try:
        entries = sorted(Path(root).iterdir())
    except Exception:
        return found
    for entry in entries:
        try:
            max_b = int((entry / "max_brightness").read_text().strip())
        except Exception:
            continue
        if max_b <= 0:
            continue
        try:
            dev_type = (entry / "type").read_text().strip()
        except Exception:
            dev_type = ""
        found.append(Backlight(entry.name, entry, max_b, dev_type))
    found.sort(key=lambda b: (_rank(b.name, b.type), b.name))
    return found


def detect_backlight(root: Path = SYSFS_ROOT) -> Backlight | None:
    devices = detect_backlights(root)
    return devices[0] if devices else None


def writable_hint(backlight: Backlight | None) -> str:
    if backlight is None:
        return "No backlight device found under /sys/class/backlight."
    p = backlight.path / "brightness"
    if os.access(p, os.W_OK):
        return f"{backlight.name}: sysfs writable."
    return (f"{backlight.name}: sysfs not writable by this user; "
            "logind fallback will be used (install the .deb for the udev "
            "rule, and make sure your user is in the 'video' group).")
