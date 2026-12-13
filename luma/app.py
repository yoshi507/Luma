"""Luma GTK4 + Libadwaita interface. Dark-first, electric blue, glassy."""
from __future__ import annotations

import json
import subprocess
import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import APP_ID, __version__, autostart  # noqa: E402
from .camera import list_cameras  # noqa: E402
from .controller import Controller  # noqa: E402
from .settings import Settings  # noqa: E402

CSS = """
window { background: #0b0f17; }
.hero { background: linear-gradient(135deg, rgba(0,140,255,.28), rgba(0,60,140,.12));
        border: 1px solid rgba(90,180,255,.35); border-radius: 20px; padding: 18px; }
.card { background: rgba(255,255,255,.045); border: 1px solid rgba(255,255,255,.08);
        border-radius: 16px; padding: 14px; }
.accent { color: #38b6ff; }
.big { font-size: 30px; font-weight: 800; }
.dim { color: rgba(235,245,255,.62); }
.dot-on { color: #ff5252; font-weight: 800; }
.dot-off { color: rgba(235,245,255,.35); }
levelbar trough { border-radius: 8px; min-height: 10px; }
levelbar block.filled { background: #1293ff; border-radius: 8px; }
scale trough { border-radius: 8px; }
scale highlight { background: #1293ff; border-radius: 8px; }
button.pill { border-radius: 999px; }
"""


def _label(text, css=None, xalign=0.0):
    lab = Gtk.Label(label=text, xalign=xalign, wrap=True)
    if css:
        for c in css.split():
            lab.add_css_class(c)
    return lab


def _scale_row(title, lo, hi, value, step, fmt, on_change):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    head = Gtk.Box(spacing=8)
    head.append(_label(title))
    val = _label(fmt(value), "accent")
    val.set_hexpand(True)
    val.set_xalign(1.0)
    head.append(val)
    scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, step)
    scale.set_value(value)
    scale.set_draw_value(False)
    scale.set_hexpand(True)

    def changed(s):
        v = s.get_value()
        val.set_label(fmt(v))
        on_change(v)

    scale.connect("value-changed", changed)
    box.append(head)
    box.append(scale)
    return box, scale


def _switch_row(title, subtitle, value, on_change):
    row = Gtk.Box(spacing=10)
    texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
    texts.set_hexpand(True)
    texts.append(_label(title))
    if subtitle:
        texts.append(_label(subtitle, "dim"))
    switch = Gtk.Switch(active=bool(value), valign=Gtk.Align.CENTER)
    switch.connect("notify::active", lambda s, _p: on_change(s.get_active()))
    row.append(texts)
    row.append(switch)
    return row, switch


class LumaWindow(Adw.ApplicationWindow):
    def __init__(self, app, controller: Controller, settings: Settings):
        super().__init__(application=app, title="Luma")
        self.controller = controller
        self.settings = settings
        self.set_default_size(430, 720)
        self.connect("close-request", self._on_close)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Luma",
                                                subtitle="See the light. Match the light."))
        toolbar.add_top_bar(header)

        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        outer.set_margin_top(16); outer.set_margin_bottom(16)
        outer.set_margin_start(16); outer.set_margin_end(16)
        scroll.set_child(outer)
        toolbar.set_content(scroll)
        self.set_content(toolbar)

        # Hero / main toggle
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        hero.add_css_class("hero")
        title_row = Gtk.Box(spacing=10)
        icon = Gtk.Image.new_from_icon_name("luma")
        icon.set_pixel_size(44)
        title_row.append(icon)
        tt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        tt.set_hexpand(True)
        tt.append(_label("Luma", "big"))
        tt.append(_label("Webcam-powered auto brightness", "dim"))
        title_row.append(tt)
        self.cam_dot = _label("● camera off", "dot-off")
        title_row.append(self.cam_dot)
        hero.append(title_row)

        toggle_row, self.toggle = _switch_row(
            "Auto brightness", "Uses your webcam as an ambient light sensor",
            settings.enabled, self._on_toggle)
        hero.append(toggle_row)
        self.status = _label("Off", "dim")
        hero.append(self.status)
        outer.append(hero)

        # Live readings
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("card")
        card.append(_label("Live light level", "accent"))
        self.light_bar = Gtk.LevelBar(min_value=0, max_value=100, value=0)
        card.append(self.light_bar)
        self.light_label = _label("—", "dim")
        card.append(self.light_label)
        grid = Gtk.Grid(column_spacing=18, row_spacing=4)
        self.cur_label = _label("—", "big")
        self.tgt_label = _label("—", "big")
        grid.attach(_label("Current brightness", "dim"), 0, 0, 1, 1)
        grid.attach(_label("Target", "dim"), 1, 0, 1, 1)
        grid.attach(self.cur_label, 0, 1, 1, 1)
        grid.attach(self.tgt_label, 1, 1, 1, 1)
        card.append(grid)
        self.preview = Gtk.Picture()
        self.preview.set_size_request(-1, 150)
        self.preview.set_visible(settings.show_preview)
        card.append(self.preview)
        outer.append(card)

        # Sensitivity + settings
        card2 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        card2.add_css_class("card")
        card2.append(_label("Brightness engine", "accent"))
        row, _ = _scale_row("Sensitivity", 0.3, 2.5, settings.sensitivity, 0.05,
                            lambda v: f"{v:.2f}×",
                            lambda v: self._set("sensitivity", round(v, 2)))
        card2.append(row)
        row, _ = _scale_row("Minimum brightness", 5, 80, settings.min_brightness, 1,
                            lambda v: f"{v:.0f}%",
                            lambda v: self._set("min_brightness", v))
        card2.append(row)
        row, _ = _scale_row("Maximum brightness", 30, 100, settings.max_brightness, 1,
                            lambda v: f"{v:.0f}%",
                            lambda v: self._set("max_brightness", v))
        card2.append(row)
        row, _ = _scale_row("Update interval", 0.5, 15, settings.update_interval, 0.5,
                            lambda v: f"{v:.1f}s",
                            lambda v: self._set("update_interval", v))
        card2.append(row)
        row, _ = _scale_row("Transition speed", 1, 50, settings.transition_speed, 1,
                            lambda v: f"{v:.0f}%/s",
                            lambda v: self._set("transition_speed", v))
        card2.append(row)

        # Calibration
        card2.append(_label("Calibration — set each in that lighting", "accent"))
        calib = Gtk.Box(spacing=8, homogeneous=True)
        self.calib_labels = {}
        for which in ("dark", "normal", "bright"):
            btn = Gtk.Button(label=which.capitalize())
            btn.add_css_class("pill")
            btn.connect("clicked", lambda _b, w=which: self._calibrate(w))
            calib.append(btn)
        card2.append(calib)
        self.calib_label = _label("", "dim")
        card2.append(self.calib_label)
        self._refresh_calib_label()
        outer.append(card2)

        # Options
        card3 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        card3.add_css_class("card")
        card3.append(_label("Options", "accent"))
        cams = list_cameras() or [(0, "Default camera")]
        cam_row = Gtk.Box(spacing=10)
        cam_texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        cam_texts.set_hexpand(True)
        cam_texts.append(_label("Camera"))
        cam_texts.append(_label("Frames stay in memory — never recorded", "dim"))
        self.cam_combo = Gtk.ComboBoxText()
        for idx, name in cams:
            self.cam_combo.append(str(idx), f"{name} (video{idx})")
        self.cam_combo.set_active_id(str(settings.camera_index))
        if self.cam_combo.get_active() < 0:
            self.cam_combo.set_active(0)
        self.cam_combo.connect("changed", self._on_camera)
        cam_row.append(cam_texts)
        cam_row.append(self.cam_combo)
        card3.append(cam_row)

        row, _ = _switch_row("Camera preview", "Small live preview in this window",
                             settings.show_preview, self._on_preview)
        card3.append(row)
        row, _ = _switch_row("Launch on startup", "Start Luma when you log in",
                             autostart.autostart_enabled(), self._on_autostart)
        card3.append(row)
        row, _ = _switch_row("Start with auto brightness on", "",
                             settings.start_enabled,
                             lambda v: self._set("start_enabled", v))
        card3.append(row)
        row, _ = _switch_row("Restore brightness when switched off", "",
                             settings.restore_on_disable,
                             lambda v: self._set("restore_on_disable", v))
        card3.append(row)
        outer.append(card3)

        outer.append(self._face_card())

        outer.append(_label(
            "Privacy: webcam frames are analysed in memory only. Nothing is "
            "recorded, saved or sent anywhere. Closing this window keeps "
            "Luma running in the system tray.", "dim"))
        GLib.timeout_add(500, self._refresh)

    # -- face unlock -------------------------------------------------------
    def _face_card(self):
        from . import face as face_mod

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        card.add_css_class("card")
        card.append(_label("Face Unlock (optional)", "accent"))
        card.append(_label(
            "Unlock with your face instead of typing your password. "
            "Max 3 attempts, then it falls back to password/PIN — it can "
            "never lock you out or spam login like Howdy. Enrollment is "
            "stored locally only (embeddings, not photos, 0600). A photo "
            "of you might fool it despite the movement check — keep a "
            "strong password.", "dim"))
        self.face_status = _label("", "dim")
        for slot, label in (("glasses", "With glasses"), ("no_glasses", "Without glasses")):
            row = Gtk.Box(spacing=8)
            lab = _label(label)
            lab.set_hexpand(True)
            row.append(lab)
            cap = Gtk.Button(label="Capture")
            cap.add_css_class("pill")
            cap.connect("clicked", lambda _b, s=slot: self._face_enroll(s, None))
            row.append(cap)
            imp = Gtk.Button(label="Import photo")
            imp.add_css_class("pill")
            imp.connect("clicked", lambda _b, s=slot: self._face_import(s))
            row.append(imp)
            card.append(row)
        btns = Gtk.Box(spacing=8, homogeneous=True)
        test = Gtk.Button(label="Test recognition")
        test.add_css_class("pill")
        test.connect("clicked", lambda _b: self._face_test())
        btns.append(test)
        delete = Gtk.Button(label="Delete enrollment")
        delete.add_css_class("pill")
        delete.add_css_class("destructive-action")
        delete.connect("clicked", lambda _b: self._face_delete())
        btns.append(delete)
        card.append(btns)
        row, self.face_toggle = _switch_row(
            "Enable face unlock for login & screensaver",
            "Off by default. Asks for admin password; backs up PAM config",
            self.settings.face_unlock_enabled, self._on_face_toggle)
        card.append(row)
        card.append(self.face_status)
        self._refresh_face_status(face_mod)
        return card

    def _refresh_face_status(self, face_mod=None):
        from . import face as fm

        face_mod = face_mod or fm
        slots = face_mod.enrolled_slots()
        names = {"glasses": "with glasses", "no_glasses": "without glasses"}
        enrolled = ", ".join(names.get(s, s) for s in slots) or "none yet"
        models = "models ready" if face_mod.models_available() else "models missing"
        self.face_status.set_label(f"Enrolled: {enrolled} · {models} · "
                                   "attempts: max 3, then password/PIN")

    def _face_enroll(self, slot, image_path):
        def work():
            from . import face as face_mod
            from .camera import Camera

            try:
                engine = face_mod.FaceEngine()
                if image_path:
                    import cv2

                    frame = cv2.imread(image_path)
                    embedding, _f = engine.embed(frame) if frame is not None else (None, None)
                else:
                    cam = Camera(self.settings.camera_index)
                    if not cam.open():
                        raise RuntimeError(cam.error or "camera unavailable")
                    embedding = None
                    try:
                        for _ in range(30):
                            frame, _e, _g = cam.capture()
                            if frame is not None:
                                embedding, _f = engine.embed(frame)
                                if embedding is not None:
                                    break
                    finally:
                        cam.close()
                if embedding is None:
                    raise RuntimeError("no face found — face the camera / pick a clearer photo")
                face_mod.save_embedding(slot, embedding)
                msg = f"Enrolled '{slot}' ✓ (photo itself was not saved)"
            except Exception as exc:
                msg = f"Enrollment failed: {exc}"
            GLib.idle_add(lambda: (self.face_status.set_label(msg),
                                   self._refresh_face_status()))

        self.face_status.set_label("Enrolling… look at the camera")
        threading.Thread(target=work, daemon=True).start()

    def _face_import(self, slot):
        chooser = Gtk.FileChooserNative(title="Choose a face photo",
                                        parent=self,
                                        action=Gtk.FileChooserAction.OPEN,
                                        accept_label="Import")
        filt = Gtk.FileFilter()
        filt.set_name("Images")
        filt.add_mime_type("image/*")
        chooser.add_filter(filt)

        def done(dialog, response):
            if response == Gtk.ResponseType.ACCEPT:
                f = dialog.get_file()
                if f:
                    self._face_enroll(slot, f.get_path())
            dialog.destroy()

        chooser.connect("response", done)
        chooser.show()

    def _face_test(self):
        def work():
            from . import face as face_mod

            result = face_mod.verify(camera_index=self.settings.camera_index,
                                     require_liveness=self.settings.face_liveness,
                                     record_attempt=False)
            msg = (f"Test: {'MATCH ✓' if result['match'] else 'no match'} "
                   f"(confidence {result['score']:.2f}, {result['reason']})")
            GLib.idle_add(lambda: self.face_status.set_label(msg))

        self.face_status.set_label("Testing… look at the camera and move slightly")
        threading.Thread(target=work, daemon=True).start()

    def _face_delete(self):
        from . import face as face_mod

        face_mod.delete_enrollment()
        self.face_status.set_label("Enrollment deleted.")
        self._refresh_face_status()

    def _on_face_toggle(self, active):
        if active:
            from . import face as face_mod

            if not face_mod.enrolled_slots():
                self.face_status.set_label(
                    "Enroll at least one photo and test it before enabling.")
                self.face_toggle.set_active(False)
                return
            dialog = Adw.AlertDialog(
                heading="Enable face unlock?",
                body="Luma will add one 'sufficient' PAM line before password "
                     "auth for the screensaver and login screen (config backed "
                     "up first). Face gets max 3 attempts, then password/PIN. "
                     "Any error falls through to password — you cannot be "
                     "locked out. Recovery: Ctrl+Alt+F3, log in, run "
                     "'sudo luma-pam-install disable'.")
            dialog.add_response("cancel", "Cancel")
            dialog.add_response("enable", "Enable")
            dialog.set_response_appearance("enable", Adw.ResponseAppearance.SUGGESTED)
            dialog.connect("response", lambda _d, r: self._face_pam(
                r == "enable"))
            dialog.present(self)
        else:
            self._face_pam(False)

    def _face_pam(self, enable):
        def work():
            import os

            cmd = ["pkexec", "luma-pam-install", "enable" if enable else "disable"]
            if os.environ.get("APPIMAGE"):
                msg = ("Face unlock PAM enabling needs the .deb install "
                       "(AppImage path isn't stable enough for login).")
                ok = False
            else:
                try:
                    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
                    ok = r.returncode == 0
                    msg = (r.stdout or r.stderr).strip() or "Done."
                except Exception as exc:
                    ok, msg = False, f"Failed: {exc}"
            if ok:
                self._set("face_unlock_enabled", enable)
            GLib.idle_add(lambda: (self.face_status.set_label(msg),
                                   self.face_toggle.set_active(
                                       self.settings.face_unlock_enabled)))

        threading.Thread(target=work, daemon=True).start()

    # -- actions -----------------------------------------------------------
    def _on_close(self, *_):
        self.set_visible(False)  # minimise to tray, keep running
        return True

    def _set(self, key, value):
        setattr(self.settings, key, value)
        self.controller.apply_settings()

    def _on_toggle(self, active):
        self.controller.set_enabled(active)

    def _on_camera(self, combo):
        active = combo.get_active_id()
        if active is not None:
            self._set("camera_index", int(active))

    def _on_preview(self, active):
        self._set("show_preview", active)
        self.preview.set_visible(active)

    def _on_autostart(self, active):
        autostart.set_autostart(active)
        self._set("launch_on_startup", active)

    def _calibrate(self, which):
        value = self.controller.calibrate(which)
        if value is None:
            self.status.set_label("Turn auto brightness on first, then calibrate.")
        self._refresh_calib_label()

    def _refresh_calib_label(self):
        s = self.settings
        self.calib_label.set_label(
            f"Dark {s.calib_dark:.0f} · Normal {s.calib_normal:.0f} · "
            f"Bright {s.calib_bright:.0f}")

    def _refresh(self):
        snap = self.controller.snapshot()
        if self.toggle.get_active() != snap["enabled"]:
            self.toggle.set_active(snap["enabled"])
        self.status.set_label(snap["status"])
        if snap["camera_active"]:
            self.cam_dot.set_label("● camera on")
            self.cam_dot.set_css_classes(["dot-on"])
        else:
            self.cam_dot.set_label("● camera off")
            self.cam_dot.set_css_classes(["dot-off"])
        ambient = snap["ambient"]
        self.light_bar.set_value(ambient or 0)
        self.light_label.set_label(
            f"Ambient {ambient:.0f} / 100" if ambient is not None else "No reading yet")
        cur, tgt = snap["current_brightness"], snap["target_brightness"]
        self.cur_label.set_label(f"{cur:.0f}%" if cur is not None else "—")
        self.tgt_label.set_label(f"{tgt:.0f}%" if tgt is not None else "—")
        if self.settings.show_preview and snap["camera_active"]:
            self._update_preview()
        app = self.get_application()
        if app is not None:
            app.push_tray_state(snap)
        return True

    def _update_preview(self):
        frame = self.controller.preview_frame()
        if frame is None:
            return
        try:
            import numpy as np
            from gi.repository import GdkPixbuf

            rgb = np.ascontiguousarray(frame[:, :, ::-1])  # BGR -> RGB
            h, w = rgb.shape[:2]
            pixbuf = GdkPixbuf.Pixbuf.new_from_bytes(
                GLib.Bytes.new(rgb.tobytes()), GdkPixbuf.Colorspace.RGB,
                False, 8, w, h, w * 3)
            self.preview.set_pixbuf(pixbuf)
        except Exception:
            pass


class LumaApp(Adw.Application):
    def __init__(self, minimized: bool = False):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.minimized = minimized
        self.settings = Settings.load()
        self.controller = Controller(self.settings)
        self.window: LumaWindow | None = None
        self.tray: subprocess.Popen | None = None

    def do_activate(self):
        if self.window is None:
            provider = Gtk.CssProvider()
            provider.load_from_data(CSS.encode())
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(), provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            Adw.StyleManager.get_default().set_color_scheme(
                Adw.ColorScheme.FORCE_DARK)
            self.window = LumaWindow(self, self.controller, self.settings)
            self.controller.start()
            if self.settings.start_enabled or self.settings.enabled:
                self.controller.set_enabled(True)
            self._start_tray()
            self.hold()  # keep running when window hidden in tray
        if not self.minimized:
            self.window.present()
        self.minimized = False

    # -- tray (separate GTK3 process) --------------------------------------
    def _start_tray(self):
        try:
            self.tray = subprocess.Popen(
                [sys.executable, "-m", "luma.tray_helper"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        except Exception:
            self.tray = None
            return
        threading.Thread(target=self._tray_reader, daemon=True).start()

    def _tray_reader(self):
        assert self.tray and self.tray.stdout
        for line in self.tray.stdout:
            try:
                action = json.loads(line).get("action")
            except Exception:
                continue
            if action == "toggle":
                GLib.idle_add(lambda: self.controller.set_enabled(
                    not self.controller.snapshot()["enabled"]))
            elif action == "show":
                GLib.idle_add(lambda: self.window and self.window.present())
            elif action == "quit":
                GLib.idle_add(self.quit_app)
            elif action == "unavailable":
                self.tray = None

    def push_tray_state(self, snap: dict):
        if self.tray and self.tray.stdin and self.tray.poll() is None:
            try:
                self.tray.stdin.write(json.dumps({
                    "enabled": snap["enabled"], "ambient": snap["ambient"],
                    "current_brightness": snap["current_brightness"]}) + "\n")
                self.tray.stdin.flush()
            except Exception:
                self.tray = None

    def quit_app(self):
        self.controller.shutdown()
        if self.tray:
            try:
                self.tray.terminate()
            except Exception:
                pass
        self.release()
        self.quit()
        return False


def run(minimized: bool = False) -> int:
    app = LumaApp(minimized=minimized)
    return app.run([])
