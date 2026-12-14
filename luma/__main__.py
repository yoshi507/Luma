"""Entry point: GUI by default; --check diagnostics; --daemon headless."""
from __future__ import annotations

import argparse
import json
import signal
import sys
import time

from . import __version__


def diagnostics() -> dict:
    from . import backlight as bl
    from . import pam_install
    from .camera import (camera_device_status, identity_summary,
                         list_cameras)
    from .settings import Settings

    settings = Settings.load()
    devices = bl.detect_backlights()
    try:
        import cv2  # noqa: F401
        opencv = cv2.__version__
    except Exception:
        opencv = None
    try:
        import gi  # noqa: F401
        pygobject = True
    except Exception:
        pygobject = False
    return {
        "luma": __version__,
        "python": sys.version.split()[0],
        "pygobject": pygobject,
        "opencv": opencv,
        "cameras": list_cameras(),
        "camera_device": camera_device_status(settings.camera_index),
        "identity": identity_summary(),
        # v1.0.6: both the user and lightdm need the `video` group;
        # on lock logind revokes its session ACL on /dev/video*.
        "video_group": pam_install.video_group_status(),
        "video_group_warning": pam_install.camera_group_warning(),
        "backlights": [{"name": b.name, "type": b.type, "max": b.max_brightness,
                        "percent": b.percent} for b in devices],
        "selected_backlight": devices[0].name if devices else None,
        "backlight_hint": bl.writable_hint(devices[0] if devices else None),
        "settings": vars(settings),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="luma",
                                     description="Webcam-powered auto brightness")
    parser.add_argument("--version", action="version", version=f"Luma {__version__}")
    parser.add_argument("--check", action="store_true",
                        help="print diagnostics JSON and exit")
    parser.add_argument("--daemon", action="store_true",
                        help="run headless (no window/tray), auto brightness on")
    parser.add_argument("--minimized", action="store_true",
                        help="start hidden in the system tray")
    args = parser.parse_args(argv)

    if args.check:
        print(json.dumps(diagnostics(), indent=2, default=str))
        return 0

    if args.daemon:
        from .controller import Controller
        from .settings import Settings

        controller = Controller(Settings.load())
        controller.start()
        controller.set_enabled(True)
        print("Luma daemon running (Ctrl+C to stop). "
              f"Backlight: {controller.state['backlight_name']}")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            controller.shutdown()
        return 0

    signal.signal(signal.SIGINT, signal.SIG_DFL)
    from .app import run
    return run(minimized=args.minimized)


if __name__ == "__main__":
    raise SystemExit(main())
