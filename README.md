# Luma — See the light. Match the light.

Webcam-powered auto brightness for Linux (built for Linux Mint / Cinnamon),
with optional face unlock.

Luma uses your laptop's webcam as a virtual ambient light sensor: it samples
a small frame every couple of seconds, measures the room's brightness
robustly (median/percentile luminance with exposure/gain compensation — not
a naive whole-image average), and smoothly adjusts your real display
backlight. Dark room → dim screen. Bright daylight → bright screen. No
sudden jumps, no bouncing.

## Features

- **Auto brightness toggle** with live light level, current and target
  brightness, optional camera preview, and a clear camera-on indicator
- **Smart engine**: log-scale ambient sensing, flash/exposure-jump
  rejection, temporal smoothing, hysteresis deadband, rate-limited
  transitions, configurable min/max, sensitivity, update interval and
  transition speed
- **Calibration**: set what counts as dark / normal / bright in your room
- **Failsafe**: auto mode never turns the screen black (5% floor)
- **Manual override**: change brightness with the Mint slider or Fn keys
  and automation pauses for 2 minutes, remembering your setting
- **Hardware fallback**: camera unplugged → adjusting stops, brightness
  is preserved; backlight detected dynamically (`intel_backlight`
  preferred, nothing hardcoded)
- **System tray**: closing the window minimises to the tray
  (Cinnamon-compatible AppIndicator); launch-on-startup optional
- **Privacy first**: frames are analysed in memory only — never recorded,
  saved, or sent anywhere. Camera capture stops when disabled.

## Face Unlock (optional, off by default)

Register two photos — e.g. **with glasses** and **without glasses** — by
webcam capture or photo import, test recognition in the app, then
explicitly enable face unlock for the login screen and screensaver.

Designed specifically to not repeat the Howdy login-spam disaster:

- **Max 3 face attempts**, then it falls back to password/PIN, with a
  cooldown. The counter is persisted, so restarting the greeter doesn't
  reset it. It never loops.
- **Fail-through, never fail-open**: no camera, no model, any error, or a
  timeout → normal password prompt, immediately. Password auth is never
  removed or blocked, so you cannot be locked out.
- **Strict timeout** per attempt (8s capture loop, 15s hard alarm
  backstop including OpenCV import on slow hardware).
- **Opt-in only**: installing Luma changes no PAM config. Enabling asks
  for your admin password, backs up `/etc/pam.d/cinnamon-screensaver`
  and `/etc/pam.d/lightdm` (`.luma-backup`), and inserts one marked
  `sufficient` line **before password auth** (`@include common-auth`).
- **Local only**: enrollment stores face *embeddings* (not photos) in
  `~/.config/luma/face/` (0700 dir, 0600 files). Deletable in the UI.
- Basic movement liveness check. **Honest security note:** a good photo
  or video of you may still fool this. It is a convenience feature, not
  a security boundary — keep a strong password.

### Face unlock recovery

If anything misbehaves: `Ctrl+Alt+F3`, log in with your password, then

```bash
sudo luma-pam-install disable
```

**v1.0.6 fix — lock-screen camera permission denied (video group):**
Test recognition matched in-session (0.674) but PAM at the lock screen
failed with `/dev/video0 permission denied (mode crw-rw----)`. Cause:
in your desktop session systemd-logind grants you a temporary ACL on
`/dev/video0`, hiding that you are not in the `video` group; on lock
the session goes inactive and logind **revokes** that ACL, leaving the
raw device node `root:video 0660`, which the PAM helper (running as
you for the screensaver, via LightDM for login) cannot open. Both
your user **and** the `lightdm` greeter user need the `video` group.
Luma now checks both (app status, `luma-pam-install status`,
`luma --check`, deb install warning) and offers an explicit
**Fix camera group access…** button in the app (confirmation +
admin-password prompt, then it runs the usermod commands) — it never
changes group membership silently, and the .deb postinst only warns.
Terminal equivalent (note: `usermod` takes one user per command, so
this is two commands):

```bash
sudo usermod -aG video oliver && sudo usermod -aG video lightdm
# then reboot (group change needs a new session: relogin fixes your
# user, lightdm needs a reboot/restart)
```

(Replace `oliver` with your username.) The PAM helper also logs its
uid/euid/gid/groups plus the device owner/mode/ACL on every attempt,
falls back to other `/dev/video*` devices if the configured one is
permission-denied/missing, and camera-permission (and other camera
infrastructure) failures never count toward the max-3 attempt budget.

**v1.0.5 fix — hands-off lock never started PAM:** Cinnamon keeps the
unlock widget hidden until mouse/key activity, and the PAM conversation
(face helper first) only starts on that wake activity — so locking and
touching nothing meant face verify never ran. Luma now calls the
screensaver's own `SimulateUserActivity` D-Bus method once, ~1.2s after
the lock signal, when face unlock is enabled and enrolled (debounced to
once per lock episode, logged to `face-unlock.log`). That is exactly
what a mouse wiggle does: dialog shows, PAM starts, face match unlocks,
any failure falls through to the password prompt. No password is stored
or typed, and the max-3-attempts + cooldown limiter is unchanged.
`luma-pam-install status` also warns if the LightDM greeter user is not
in the `video` group (login-screen camera access; optional
`sudo usermod -aG video lightdm` + reboot — Luma never changes groups
automatically).

**v1.0.4 fix — camera busy at the lock screen:** recognition matched
in the app (score 0.736) but PAM attempts logged `frames=0 camera
could not be opened` — auto brightness held the webcam open
continuously and the screen-lock release signal was racy/not
delivered. Auto brightness now samples periodically (open → warmup
frames → close immediately, per update interval) and never holds the
device between samples; the preview is a per-interval snapshot. The
PAM helper retries opening for most of its budget, logs *which*
failure it hit (missing device / permission / busy + holder), and
camera failures no longer burn the 3-attempt budget. Lock/unlock
signal events are logged to `face-unlock.log` for diagnosis.

**v1.0.3 fix — "enrolls but never unlocks":** the PAM line was being
appended at the *end* of `/etc/pam.d/lightdm` /
`cinnamon-screensaver`. Mint's files don't mention `pam_unix` (it lives
in `common-auth`, which they `@include`), so the old installer searched
for `pam_unix`, found nothing, and appended after password auth — where
a correct password had already succeeded and a wrong one hit
`pam_deny` before ever reaching face verify. It could never unlock.
v1.0.3 inserts before `@include common-auth`, the .deb postinst repairs
the line in place for anyone who already enabled it, auto brightness
releases the webcam when the screen locks (so the PAM helper can open
it at the screensaver), the match threshold is the SFace authors'
0.36 (was 0.40, too strict for old webcams), and every attempt is
logged with score/reason to `~/.local/state/luma/face-unlock.log`
(`tail -20 ~/.local/state/luma/face-unlock.log`) and shown in the app.
Tray icon also appears immediately at login now (tray starts before
the window/controller, no autostart delay, re-registers with the
panel while it settles).

**v1.0.2 fix:** face enrollment failed on Mint/noble with an OpenCV
`getLayerData` error — the int8 SFace model uses quantized ops that
distro OpenCV 4.6 cannot run, and YuNet 2023mar needs OpenCV ≥4.8.
Luma now ships the fp32 SFace model + YuNet 2022mar detector
(deb is bigger, ~35 MB) and self-tests both models with a real forward
pass before enrollment/Test recognition, so a broken inference stack
says so clearly instead of failing mid-enrollment.

**v1.0.1 fixes:** enrollment capture now pauses auto-brightness capture
instead of fighting it for the webcam (640×480, gentler face detection,
live feedback); photo import uses a proper GTK4 file dialog with error
reporting; the enable toggle no longer asks for your admin password and
then silently does nothing — it reflects the real PAM state and shows
the exact result.

Safe test order: enroll → **Test recognition** in the app until it
matches reliably → enable the toggle → lock the screen and test the
screensaver unlock first (password still works) → only then reboot and
test login.

## Install

### Linux Mint / Ubuntu (.deb — recommended)

```bash
curl -LO https://github.com/yoshi507/Luma/releases/download/v1.0.7/luma_1.0.7_all.deb
sudo apt install ./luma_1.0.7_all.deb
luma --check   # diagnostics: camera, backlight, models
luma
```

The .deb installs a udev rule granting the `video` group backlight write
access. Face unlock also needs your user and `lightdm` in `video`
(see the v1.0.6 note above; the app checks and offers the explicit
fix). Without it, Luma falls back to systemd-logind's
`SetBrightness`, which works for the active local session.

### AppImage (other Linux)

```bash
curl -LO https://github.com/yoshi507/Luma/releases/download/v1.0.7/Luma-1.0.7-x86_64.AppImage
chmod +x Luma-1.0.7-x86_64.AppImage
./Luma-1.0.7-x86_64.AppImage
# ARM64 / Raspberry Pi: use Luma-1.0.7-aarch64.AppImage instead
```

The AppImage bundles Luma, OpenCV and the face models. GTK4 + Libadwaita +
PyGObject come from your distro (`sudo apt install python3-gi
gir1.2-gtk-4.0 gir1.2-adw-1` on Debian/Ubuntu) because they are tied to
the system Python/GTK stack. Face-unlock PAM enabling requires the .deb
(AppImage paths aren't stable enough for login config).

### Raspberry Pi / ARM64

Luma is pure Python, so the `.deb` is `Architecture: all` — the same
file installs on x86_64 and ARM64, and its dependencies
(`python3-gi`, GTK4/Libadwaita, `python3-opencv`, `python3-numpy`)
are arm64 packages in Debian/Ubuntu/Raspberry Pi OS (64-bit). There
is also an `aarch64` AppImage. Tests, the GUI smoke test and the
OpenCV face-model forward passes run in CI on a native arm64
runner. Two honest Pi limits:

- **Backlight:** auto-brightness writes to a device under
  `/sys/class/backlight` (detected dynamically — the official Pi
  touchscreen exposes one). Most HDMI monitors expose **no**
  backlight device, and Luma does not speak DDC/CI, so on a plain
  HDMI setup it can measure light but cannot change the monitor's
  brightness. `luma --check` tells you what it found.
- **Camera:** a USB webcam (V4L2, `/dev/video*`) works as on a
  laptop. A Pi Camera Module goes through libcamera and may not
  appear as a plain V4L2 capture device OpenCV can open; face
  unlock also still needs the `video`-group setup described above
  and a LightDM/PAM stack like Mint's.

Not yet hardware-tested on a physical Pi.

## How it works

```
webcam frame (320×240, memory only)
  → median/p75/p90 luminance blend (robust to windows & dark corners)
  → exposure/gain compensation (undo auto-exposure)
  → ambient level 0–100, log scale
  → flash rejection (jumps must persist) + EMA smoothing
  → calibration curve (dark/normal/bright) + sensitivity
  → hysteresis + rate-limited transition
  → /sys/class/backlight/<detected device> (or logind fallback)
```

Headless mode: `luma --daemon`. Diagnostics: `luma --check`.

## Development

```bash
sh packaging/fetch-models.sh   # YuNet + SFace ONNX, SHA-pinned
python3 -m pytest tests -q
sh packaging/build-deb.sh 1.0.7
sh packaging/build-appimage.sh 1.0.7
```

Python 3.10+, GTK4 + Libadwaita, OpenCV (V4L2). MIT licensed; face models
from OpenCV Zoo under Apache-2.0 (see NOTICE).
