"""Persistent settings (XDG config, JSON). No third-party deps."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "luma"


@dataclass
class Settings:
    enabled: bool = False            # auto brightness on/off (persisted)
    start_enabled: bool = False      # enable automatically at launch
    launch_on_startup: bool = False  # autostart .desktop present
    min_brightness: float = 15.0     # percent
    max_brightness: float = 100.0    # percent
    sensitivity: float = 1.0         # 0.3 .. 2.5, curve aggressiveness
    update_interval: float = 2.0     # seconds between camera samples
    transition_speed: float = 12.0   # percent per second max change
    camera_index: int = 0
    show_preview: bool = False
    restore_on_disable: bool = True
    # Calibration: measured ambient level (0..100 log scale) that counts as
    # dark / normal / bright. Set from the Calibrate buttons.
    calib_dark: float = 12.0
    calib_normal: float = 42.0
    calib_bright: float = 75.0
    last_manual_brightness: float | None = None
    face_unlock_enabled: bool = False  # PAM integration opt-in, off default
    face_liveness: bool = True

    def clamp(self) -> "Settings":
        self.min_brightness = min(90.0, max(5.0, float(self.min_brightness)))
        self.max_brightness = min(100.0, max(self.min_brightness + 5, float(self.max_brightness)))
        self.sensitivity = min(2.5, max(0.3, float(self.sensitivity)))
        self.update_interval = min(30.0, max(0.5, float(self.update_interval)))
        self.transition_speed = min(60.0, max(1.0, float(self.transition_speed)))
        self.camera_index = max(0, int(self.camera_index))
        # Keep calibration ordered with sane gaps.
        self.calib_dark = min(60.0, max(0.0, float(self.calib_dark)))
        self.calib_normal = min(90.0, max(self.calib_dark + 5, float(self.calib_normal)))
        self.calib_bright = min(100.0, max(self.calib_normal + 5, float(self.calib_bright)))
        return self

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        path = path or (config_dir() / "settings.json")
        try:
            data = json.loads(Path(path).read_text())
            known = {f.name for f in fields(cls)}
            return cls(**{k: v for k, v in data.items() if k in known}).clamp()
        except Exception:
            return cls()

    def save(self, path: Path | None = None) -> Path:
        path = path or (config_dir() / "settings.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self.clamp()), indent=2))
        tmp.replace(path)
        return path
