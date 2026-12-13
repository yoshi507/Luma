"""System tray indicator, run as a separate GTK3 process.

AyatanaAppIndicator (the Cinnamon-compatible StatusNotifier route) is a
GTK3 library and cannot be loaded into the GTK4 main process, so the tray
lives here and talks to the parent over stdin/stdout JSON lines:
  parent -> helper : {"enabled": bool, "ambient": ..., "brightness": ...}
  helper -> parent : {"action": "toggle"|"show"|"quit"}
If AppIndicator is unavailable the helper exits and the main app falls
back to hide-on-close with single-instance re-show.
"""
from __future__ import annotations

import json
import sys
import threading


def main() -> int:
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        try:
            gi.require_version("AyatanaAppIndicator3", "0.1")
            from gi.repository import AyatanaAppIndicator3 as AppIndicator
        except Exception:
            gi.require_version("AppIndicator3", "0.1")
            from gi.repository import AppIndicator3 as AppIndicator
        from gi.repository import GLib, Gtk
    except Exception as exc:
        print(json.dumps({"action": "unavailable", "error": str(exc)}), flush=True)
        return 1

    def send(action: str) -> None:
        print(json.dumps({"action": action}), flush=True)

    indicator = AppIndicator.Indicator.new(
        "luma", "luma", AppIndicator.IndicatorCategory.APPLICATION_STATUS)
    indicator.set_status(AppIndicator.IndicatorStatus.ACTIVE)
    indicator.set_title("Luma — auto brightness")

    menu = Gtk.Menu()
    item_toggle = Gtk.MenuItem(label="Auto brightness: off")
    item_toggle.connect("activate", lambda *_: send("toggle"))
    item_show = Gtk.MenuItem(label="Open Luma")
    item_show.connect("activate", lambda *_: send("show"))
    item_quit = Gtk.MenuItem(label="Quit Luma")
    item_quit.connect("activate", lambda *_: send("quit"))
    for item in (item_toggle, item_show, Gtk.SeparatorMenuItem(), item_quit):
        menu.append(item)
    menu.show_all()
    indicator.set_menu(menu)
    # Left-click opens the window where the shell supports it.
    try:
        indicator.set_secondary_activate_target(item_show)
    except Exception:
        pass

    def reader() -> None:
        for line in sys.stdin:
            try:
                state = json.loads(line)
            except Exception:
                continue

            def apply(state=state):
                on = state.get("enabled")
                item_toggle.set_label(
                    f"Auto brightness: {'on' if on else 'off'}")
                bits = []
                if state.get("ambient") is not None:
                    bits.append(f"Light {state['ambient']:.0f}")
                if state.get("current_brightness") is not None:
                    bits.append(f"Brightness {state['current_brightness']:.0f}%")
                indicator.set_title("Luma — " + (" · ".join(bits) or "auto brightness"))
                return False

            GLib.idle_add(apply)
        GLib.idle_add(Gtk.main_quit)  # parent gone

    threading.Thread(target=reader, daemon=True).start()
    print(json.dumps({"action": "ready"}), flush=True)
    # At login the Cinnamon StatusNotifier watcher may not be up yet
    # when we first register, and the icon then appears late (or not
    # until something pokes it). Re-assert ACTIVE a few times over
    # the first seconds so registration lands as soon as the panel
    # is listening (v1.0.3 tray-delay fix).
    reasserts = [0]
    def reassert():
        reasserts[0] += 1
        try:
            indicator.set_status(AppIndicator.IndicatorStatus.ACTIVE)
        except Exception:
            pass
        return reasserts[0] < 6
    GLib.timeout_add_seconds(1, reassert)
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
