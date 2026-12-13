"""Launch-on-startup via XDG autostart .desktop."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def autostart_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "autostart" / "luma.desktop"


def _exec_line() -> str:
    exe = shutil.which("luma") or sys.argv[0]
    if os.environ.get("APPIMAGE"):
        exe = os.environ["APPIMAGE"]
    return f"{exe} --minimized"


def set_autostart(enabled: bool) -> None:
    path = autostart_path()
    if enabled:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "[Desktop Entry]\nType=Application\nName=Luma\n"
            "Comment=Webcam-powered auto brightness\n"
            f"Exec={_exec_line()}\nIcon=luma\nTerminal=false\n"
            # No X-GNOME-Autostart-Delay: the tray must appear at
            # login immediately, not seconds later (v1.0.3).
            "X-GNOME-Autostart-enabled=true\n")
    else:
        path.unlink(missing_ok=True)


def autostart_enabled() -> bool:
    return autostart_path().exists()
