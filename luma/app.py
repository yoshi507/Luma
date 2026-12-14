"""Luma GTK4 + Libadwaita interface. Dark-first, electric blue, glassy."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback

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
    # Keep the handler id so programmatic set_active() can block it —
    # otherwise flipping a switch in code re-fires the handler (the
    # v1.0.0 face-toggle bug: set_active(False) ran pkexec disable).
    switch._luma_handler = switch.connect(
        "notify::active", lambda s, _p: on_change(s.get_active()))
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
        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_child(scroll)
        toolbar.set_content(self.toast_overlay)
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

    # -- helpers -----------------------------------------------------------
    @staticmethod
    def _set_switch(switch, value):
        """Set a switch without firing its notify::active handler."""
        handler = getattr(switch, "_luma_handler", None)
        if handler is not None:
            switch.handler_block(handler)
        try:
            switch.set_active(bool(value))
        finally:
            if handler is not None:
                switch.handler_unblock(handler)

    def _toast(self, msg):
        try:
            self.toast_overlay.add_toast(Adw.Toast(title=msg, timeout=6))
        except Exception:
            pass

    def _face_message(self, msg, toast=False):
        """Persistent face-unlock feedback. Kept in its own label so the
        enrollment summary refresh can never overwrite it (v1.0.0 bug)."""
        print(f"[luma] {msg}", flush=True)
        if hasattr(self, "face_message"):
            self.face_message.set_label(msg)
        if toast:
            self._toast(msg)

    def _guarded(self, fn):
        """Wrap a UI callback so exceptions surface in the UI + log
        instead of dying silently on stderr (v1.0.0 import bug)."""
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Exception as exc:
                traceback.print_exc()
                self._face_message(f"Error: {exc}", toast=True)
        return wrapper

    # -- face unlock -------------------------------------------------------
    def _face_card(self):
        from . import face as face_mod
        from . import pam_install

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
        self.face_message = _label("", "accent")
        for slot, label in (("glasses", "With glasses"), ("no_glasses", "Without glasses")):
            row = Gtk.Box(spacing=8)
            lab = _label(label)
            lab.set_hexpand(True)
            row.append(lab)
            cap = Gtk.Button(label="Capture")
            cap.add_css_class("pill")
            cap.connect("clicked", self._guarded(
                lambda _b, s=slot: self._face_enroll(s, None)))
            row.append(cap)
            imp = Gtk.Button(label="Import photo")
            imp.add_css_class("pill")
            imp.connect("clicked", self._guarded(
                lambda _b, s=slot: self._face_import(s)))
            row.append(imp)
            card.append(row)
        btns = Gtk.Box(spacing=8, homogeneous=True)
        test = Gtk.Button(label="Test recognition")
        test.add_css_class("pill")
        test.connect("clicked", self._guarded(lambda _b: self._face_test()))
        btns.append(test)
        delete = Gtk.Button(label="Delete enrollment")
        delete.add_css_class("pill")
        delete.add_css_class("destructive-action")
        delete.connect("clicked", self._guarded(lambda _b: self._face_delete()))
        btns.append(delete)
        card.append(btns)
        # Toggle reflects the actual PAM marker state on disk, not a
        # cached setting that can drift from reality.
        actual = pam_install.is_enabled()
        if actual != self.settings.face_unlock_enabled:
            self.settings.face_unlock_enabled = actual
            self.settings.save()
        row, self.face_toggle = _switch_row(
            "Enable face unlock for login & screensaver",
            "Off by default. Asks for admin password; backs up PAM config",
            actual, self._guarded(self._on_face_toggle))
        card.append(row)
        card.append(self.face_status)
        card.append(self.face_message)
        self.face_log = _label("", "dim")
        card.append(self.face_log)
        reset = Gtk.Button(label="Reset face attempts / cooldown")
        reset.add_css_class("pill")
        reset.connect("clicked", self._guarded(lambda _b: self._face_reset()))
        card.append(reset)
        # v1.0.6: explicit, admin-approved one-time fix for the
        # lock-screen camera permission failure (logind ACL revoked
        # on lock; user/lightdm not in `video` group). Only enabled
        # when the group check actually fails; never runs silently.
        self.face_group_fix = Gtk.Button(
            label="Fix camera group access…")
        self.face_group_fix.add_css_class("pill")
        self.face_group_fix.connect(
            "clicked", self._guarded(lambda _b: self._face_group_fix()))
        card.append(self.face_group_fix)
        self._refresh_face_status(face_mod)
        return card

    def _refresh_face_status(self, face_mod=None):
        """Enrollment summary only — never touches face_message."""
        from . import face as fm
        from . import pam_install

        face_mod = face_mod or fm
        slots = face_mod.enrolled_slots()
        names = {"glasses": "with glasses", "no_glasses": "without glasses"}
        enrolled = ", ".join(names.get(s, s) for s in slots) or "none yet"
        models = "models ready" if face_mod.models_available() else "models missing"
        pam = "PAM enabled" if pam_install.is_enabled() else "PAM not enabled"
        if pam_install.misplaced():
            pam += (" ⚠ MISPLACED after password auth (old-version bug, "
                    "can never unlock) — toggle off/on or run "
                    "sudo luma-pam-install enable")
        # v1.0.6: BOTH the user (screensaver) and lightdm (login)
        # need the `video` group — on lock, logind revokes its
        # session ACL on /dev/video* (root:video 0660), so Test
        # recognition can match in-session while PAM gets camera
        # permission denied. Warn with the exact fix; the button
        # below applies it only after explicit approval + pkexec.
        warning = None
        if slots or pam_install.is_enabled():
            warning = pam_install.camera_group_warning()
            if warning:
                pam += f" ⚠ {warning}"
        if hasattr(self, "face_group_fix"):
            self.face_group_fix.set_sensitive(warning is not None)
        self.face_status.set_label(f"Enrolled: {enrolled} · {models} · {pam} · "
                                   "attempts: max 3, then password/PIN")
        if hasattr(self, "face_log"):
            recent = face_mod.recent_log(lines=3)
            self.face_log.set_label(
                "Last unlock attempts (~/.local/state/luma/face-unlock.log):\n"
                + ("\n".join(recent) if recent else "none logged yet"))

    def _face_enroll(self, slot, image_path):
        label = "with glasses" if slot == "glasses" else "without glasses"
        self._face_message(
            f"Enrolling '{label}' from photo…" if image_path else
            f"Enrolling '{label}' — look at the camera, move closer if needed…")

        def work():
            from . import face as face_mod

            try:
                if image_path:
                    face_mod.enroll_from_image(slot, image_path)
                else:
                    from .camera import Camera

                    # Pause auto-brightness capture first: it holds the
                    # V4L2 device open, and a second open contends.
                    with self.controller.borrow_camera():
                        cam = Camera(self.settings.camera_index,
                                     width=640, height=480)
                        if not cam.open():
                            raise RuntimeError(
                                (cam.error or "camera unavailable") +
                                " — close other apps using the webcam and retry")
                        try:
                            def frames():
                                deadline = time.monotonic() + 10
                                warmed = 0
                                while time.monotonic() < deadline:
                                    frame, _e, _g = cam.capture()
                                    if frame is None:
                                        time.sleep(0.05)
                                        continue
                                    warmed += 1
                                    if warmed <= 8:
                                        continue  # exposure warmup
                                    yield frame
                                    time.sleep(0.08)

                            def progress(tried):
                                if tried % 10 == 0:
                                    GLib.idle_add(lambda t=tried: self._face_message(
                                        f"Looking for your face… ({t} frames, "
                                        "face the camera, good light helps)"))

                            face_mod.enroll_from_frames(
                                slot, frames(), on_progress=progress)
                        finally:
                            cam.close()
                msg = f"Enrolled '{label}' ✓ (photo itself was not saved)"
            except Exception as exc:
                traceback.print_exc()
                msg = f"Enrollment failed: {exc}"
            GLib.idle_add(lambda: (self._face_message(msg, toast=True),
                                   self._refresh_face_status()))

        threading.Thread(target=work, daemon=True).start()

    def _face_import(self, slot):
        dialog = Gtk.FileDialog(title="Choose a face photo", modal=True)
        filt = Gtk.FileFilter()
        filt.set_name("Images (JPEG, PNG, WebP)")
        for mime in ("image/jpeg", "image/png", "image/webp"):
            filt.add_mime_type(mime)
        for pattern in ("*.jpg", "*.jpeg", "*.png", "*.webp"):
            filt.add_pattern(pattern)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(filt)
        dialog.set_filters(filters)
        dialog.set_default_filter(filt)

        def done(dlg, result):
            try:
                gfile = dlg.open_finish(result)
            except GLib.Error as exc:
                if exc.code == Gtk.DialogError.DISMISSED:
                    self._face_message("Import cancelled — nothing changed.")
                else:
                    self._face_message(f"Import failed: {exc.message}", toast=True)
                return
            except Exception as exc:
                traceback.print_exc()
                self._face_message(f"Import failed: {exc}", toast=True)
                return
            path = gfile.get_path() if gfile else None
            if not path:
                self._face_message(
                    "Import failed: that file has no local path Luma can "
                    "read — copy it to your Pictures folder and retry.",
                    toast=True)
                return
            self._face_enroll(slot, path)

        dialog.open(self, None, done)

    def _face_test(self):
        self._face_message("Testing… look at the camera and move slightly")

        def work():
            from . import face as face_mod

            try:
                with self.controller.borrow_camera():
                    # Exact PAM code path/threshold (only the attempt
                    # counter is skipped): MATCH here = unlock would match.
                    result = face_mod.verify(
                        camera_index=self.settings.camera_index,
                        require_liveness=self.settings.face_liveness,
                        record_attempt=False,
                        run_self_test=True, source="test")
                msg = (f"Test: {'MATCH ✓' if result['match'] else 'no match'} "
                       f"(score {result['score']:.3f} vs threshold "
                       f"{result['threshold']}, {result['reason']})")
            except Exception as exc:
                traceback.print_exc()
                msg = f"Test failed: {exc}"
            GLib.idle_add(lambda: (self._face_message(msg, toast=True),
                                   self._refresh_face_status()))

        threading.Thread(target=work, daemon=True).start()

    def _face_reset(self):
        from . import face as face_mod

        face_mod.clear_attempts()
        self._face_message("Face attempts/cooldown reset ✓", toast=True)
        self._refresh_face_status()

    def _face_group_fix(self):
        from . import pam_install

        users = pam_install.default_camera_users()
        missing = [e["user"] for e in pam_install.video_group_status(users)
                   if e["exists"] and not e["in_video_group"]]
        if not missing:
            self._face_message(
                "Camera group access already looks fine ✓", toast=True)
            self._refresh_face_status()
            return
        dialog = Adw.AlertDialog(
            heading="Fix camera group access?",
            body="On lock, the system revokes its temporary camera "
                 "permission, so face unlock needs "
                 + " and ".join(missing)
                 + " in the 'video' group to open the webcam "
                 "(/dev/video0 is root:video 0660). Luma will ask "
                 "for your admin password and run: "
                 + pam_install.video_group_fix_command(missing)
                 + ". Then reboot (a group change needs a new "
                 "session; lightdm needs reboot/restart), reset "
                 "face attempts, and test Ctrl+Alt+L hands-off. "
                 "Nothing changes unless you approve here and in "
                 "the admin prompt.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("fix", "Fix it")
        dialog.set_response_appearance(
            "fix", Adw.ResponseAppearance.SUGGESTED)

        def on_response(_d, response):
            if response == "fix":
                self._face_group_fix_run(missing)
            else:
                self._face_message(
                    "Cancelled — group membership unchanged.")

        dialog.connect("response", self._guarded(on_response))
        dialog.present(self)

    def _face_group_fix_run(self, missing):
        from . import pam_install

        self.face_group_fix.set_sensitive(False)
        self._face_message(
            "Fixing camera group access — waiting for admin password…")

        def work():
            if os.environ.get("APPIMAGE"):
                msg = ("Camera group fix needs the .deb install, or "
                       "run in a terminal: "
                       + pam_install.video_group_fix_command(missing)
                       + " then reboot.")
            else:
                helper = (shutil.which("luma-pam-install")
                          or "/usr/bin/luma-pam-install")
                cmd = ["pkexec", helper, "fix-video-group"]
                for user in missing:
                    cmd += ["--user", user]
                try:
                    r = subprocess.run(cmd, capture_output=True,
                                       text=True, timeout=120)
                    out = "\n".join(
                        x for x in (r.stdout.strip(),
                                    r.stderr.strip()) if x)
                    if r.returncode == 0:
                        msg = ("Camera group access fixed ✓ Reboot "
                               "now, then Reset face attempts and "
                               "test Ctrl+Alt+L hands-off."
                               + (f"\n{out}" if out else ""))
                    elif r.returncode in (126, 127):
                        msg = ("Admin password cancelled or not "
                               "authorised — groups unchanged. "
                               "Terminal alternative: "
                               + pam_install.video_group_fix_command(
                                   missing) + " then reboot.")
                    else:
                        msg = (f"Group fix failed (exit "
                               f"{r.returncode}): {out or 'no output'}")
                except FileNotFoundError:
                    msg = ("pkexec not found — install policykit-1, "
                           "or run: "
                           + pam_install.video_group_fix_command(missing)
                           + " then reboot.")
                except Exception as exc:
                    traceback.print_exc()
                    msg = f"Failed: {exc}"
            GLib.idle_add(lambda: (self._face_message(msg, toast=True),
                                   self._refresh_face_status()))

        threading.Thread(target=work, daemon=True).start()

    def _face_delete(self):
        from . import face as face_mod
        from . import pam_install

        face_mod.delete_enrollment()
        msg = "Enrollment deleted."
        if pam_install.is_enabled():
            msg += (" Face unlock is still enabled in PAM, but with no "
                    "enrollment it falls straight through to password — "
                    "turn the toggle off to remove it fully.")
        self._face_message(msg, toast=True)
        self._refresh_face_status()

    def _on_face_toggle(self, active):
        from . import face as face_mod
        from . import pam_install

        if active:
            if pam_install.is_enabled():
                self._face_message("Face unlock is already enabled.")
                return
            if not face_mod.enrolled_slots():
                # Guarded set: must NOT re-fire this handler (that ran
                # pkexec disable and asked for a pointless password).
                self._set_switch(self.face_toggle, False)
                self._face_message(
                    "Enroll at least one photo (Capture or Import) and "
                    "Test recognition before enabling.", toast=True)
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

            def on_response(_d, response):
                if response == "enable":
                    self._face_pam(True)
                else:
                    # Cancel is a no-op: no pkexec, no password prompt.
                    self._set_switch(self.face_toggle, pam_install.is_enabled())
                    self._face_message("Cancelled — face unlock unchanged.")

            dialog.connect("response", self._guarded(on_response))
            dialog.present(self)
        else:
            if not pam_install.is_enabled():
                self._face_message("Face unlock is already off.")
                return
            self._face_pam(False)

    def _face_pam(self, enable):
        from . import pam_install

        self.face_toggle.set_sensitive(False)
        self._face_message(
            f"{'Enabling' if enable else 'Disabling'} face unlock — "
            "waiting for admin password…")

        def work():
            ok = False
            if os.environ.get("APPIMAGE"):
                msg = ("Face unlock PAM enabling needs the .deb install "
                       "(AppImage path isn't stable enough for login).")
            else:
                helper = shutil.which("luma-pam-install") or "/usr/bin/luma-pam-install"
                cmd = ["pkexec", helper, "enable" if enable else "disable"]
                try:
                    r = subprocess.run(cmd, capture_output=True, text=True,
                                       timeout=120)
                    out = "\n".join(x for x in (r.stdout.strip(),
                                                r.stderr.strip()) if x)
                    actual = pam_install.is_enabled()
                    ok = r.returncode == 0 and actual == enable
                    if ok:
                        msg = (f"Face unlock {'enabled ✓' if enable else 'disabled ✓'}"
                               + (f"\n{out}" if out else ""))
                    elif r.returncode in (126, 127):
                        msg = ("Admin password cancelled or not authorised — "
                               "face unlock unchanged.")
                    else:
                        msg = (f"{'Enable' if enable else 'Disable'} failed "
                               f"(exit {r.returncode}): {out or 'no output'}")
                except FileNotFoundError:
                    msg = "pkexec not found — install policykit-1, or run: " \
                          f"sudo luma-pam-install {'enable' if enable else 'disable'}"
                except Exception as exc:
                    traceback.print_exc()
                    msg = f"Failed: {exc}"

            def finish():
                actual = pam_install.is_enabled()
                self.settings.face_unlock_enabled = actual
                self.settings.save()
                self._set_switch(self.face_toggle, actual)
                self.face_toggle.set_sensitive(True)
                self._face_message(msg, toast=True)
                self._refresh_face_status()

            GLib.idle_add(finish)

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
            self._set_switch(self.toggle, snap["enabled"])
        self.status.set_label(snap["status"])
        if snap.get("camera_open"):
            self.cam_dot.set_label("● camera sampling")
            self.cam_dot.set_css_classes(["dot-on"])
        elif snap["camera_active"]:
            # Periodic capture (v1.0.4): device is released between
            # samples so face unlock can open it at the lock screen.
            self.cam_dot.set_label("● camera ready (released between samples)")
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
        # v1.0.5 PAM wake: session bus + once-per-lock-episode gate.
        from .lock_wake import LockEpisodeGate

        self._session_bus = None
        self._lock_wake_gate = LockEpisodeGate()
        self._lock_wake_source: int | None = None

    def do_activate(self):
        if self.window is None:
            # Tray FIRST (v1.0.3): building the window + starting the
            # controller took seconds on old hardware, and the tray
            # helper was only spawned after all of it — so at login
            # the icon appeared late. Spawn it before anything heavy.
            self._start_tray()
            self._watch_screen_lock()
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
            self.hold()  # keep running when window hidden in tray
        if not self.minimized:
            self.window.present()
        self.minimized = False

    def _watch_screen_lock(self):
        """Pause sampling while locked (v1.0.4) and wake PAM (v1.0.5).

        Periodic capture already releases the webcam between samples.
        v1.0.5: Cinnamon only starts the PAM conversation (face helper
        first) on wake activity, so a hands-off lock never ran face
        verify at all. On the lock signal we therefore call the
        screensaver's SimulateUserActivity once, ~1.2s later, if face
        unlock is enabled and enrolled — the same thing a mouse wiggle
        does. No password is stored or typed; failure falls through to
        the password prompt, and the max-3/cooldown limiter is
        untouched. Lock/unlock/wake events are logged."""
        from .face import log_event

        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except Exception as exc:
            log_event(None, "app",
                      f"screen-lock watch unavailable: {exc}")
            return
        self._session_bus = bus

        def make_handler(iface):
            def on_signal(_c, _s, _p, _i, _m, params):
                try:
                    locked = bool(params.unpack()[0])
                except Exception:
                    return
                if self.controller.set_lock_paused(locked):
                    log_event(None, "app",
                              f"screen {'locked' if locked else 'unlocked'} "
                              f"via {iface} ActiveChanged; "
                              f"sampling {'paused' if locked else 'resumed'}")
                self._on_lock_episode(locked, iface)
            return on_signal

        for iface in ("org.cinnamon.ScreenSaver",
                      "org.freedesktop.ScreenSaver",
                      "org.gnome.ScreenSaver"):
            try:
                bus.signal_subscribe(None, iface, "ActiveChanged", None,
                                     None, Gio.DBusSignalFlags.NONE,
                                     make_handler(iface))
            except Exception as exc:
                log_event(None, "app",
                          f"screen-lock subscribe failed for {iface}: {exc}")

    # -- v1.0.5: wake the unlock dialog so PAM/face verify runs -----------
    def _face_wake_eligible(self) -> tuple[bool, str]:
        from . import face as face_mod
        from . import pam_install

        if not self.settings.face_unlock_enabled:
            return False, "face unlock not enabled in settings"
        if not pam_install.is_enabled():
            return False, "face unlock PAM line not enabled"
        if not face_mod.enrolled_slots():
            return False, "no face enrolled"
        return True, "face unlock enabled and enrolled"

    def _on_lock_episode(self, locked: bool, iface: str):
        from .face import log_event
        from .lock_wake import WAKE_DELAY_MS

        action = self._lock_wake_gate.active_changed(locked)
        if action == "cancel":
            if self._lock_wake_source is not None:
                GLib.source_remove(self._lock_wake_source)
                self._lock_wake_source = None
            log_event(None, "app",
                      "unlocked before PAM wake fired; wake cancelled")
            return
        if action != "schedule":
            return
        eligible, reason = self._face_wake_eligible()
        if not eligible:
            self._lock_wake_gate.wake_skipped()
            log_event(None, "app",
                      f"PAM wake skipped on lock via {iface}: {reason}")
            return
        self._lock_wake_source = GLib.timeout_add(
            WAKE_DELAY_MS, self._fire_lock_wake)
        log_event(None, "app",
                  f"PAM wake scheduled in {WAKE_DELAY_MS}ms "
                  f"(lock via {iface}; {reason})")

    def _fire_lock_wake(self):
        from .face import log_event
        from .lock_wake import WAKE_TARGETS

        self._lock_wake_source = None
        if not self._lock_wake_gate.wake_fired():
            return False
        eligible, reason = self._face_wake_eligible()
        if not eligible:
            log_event(None, "app", f"PAM wake skipped at fire time: {reason}")
            return False
        if self._session_bus is None:
            log_event(None, "app", "PAM wake failed: no session bus")
            return False
        log_event(None, "app",
                  "PAM wake firing SimulateUserActivity "
                  "(starts PAM; face verify runs first)")
        self._call_simulate_user_activity(list(WAKE_TARGETS))
        return False

    def _call_simulate_user_activity(self, targets):
        from .face import log_event
        from .lock_wake import WAKE_METHOD

        if not targets:
            log_event(None, "app",
                      "PAM wake failed: no screensaver accepted "
                      "SimulateUserActivity; password prompt still "
                      "appears on mouse/key activity")
            return
        name, path, iface = targets[0]

        def done(bus, result):
            try:
                bus.call_finish(result)
            except Exception as exc:
                log_event(None, "app",
                          f"PAM wake SimulateUserActivity via {name} "
                          f"failed: {exc}")
                self._call_simulate_user_activity(targets[1:])
                return
            log_event(None, "app",
                      f"PAM wake SimulateUserActivity via {name} ok; "
                      "unlock dialog/PAM should now be running")

        try:
            self._session_bus.call(
                name, path, iface, WAKE_METHOD, None, None,
                Gio.DBusCallFlags.NO_AUTO_START, 3000, None, done)
        except Exception as exc:
            log_event(None, "app",
                      f"PAM wake SimulateUserActivity via {name} "
                      f"could not start: {exc}")
            self._call_simulate_user_activity(targets[1:])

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
        if self._lock_wake_source is not None:
            GLib.source_remove(self._lock_wake_source)
            self._lock_wake_source = None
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
