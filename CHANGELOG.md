# Changelog

## v1.0.7 — Linux ARM64 (Raspberry Pi) support

- Verified the `.deb` is `Architecture: all` (pure Python; it
  already was) and that its dependencies (`python3-gi`,
  GTK4/Libadwaita, `python3-opencv`, `python3-numpy`) exist as
  arm64 packages in Debian/Ubuntu/Raspberry Pi OS 64-bit. The same
  deb installs on x86_64 and ARM64.
- New `aarch64` AppImage alongside `x86_64` (bundled OpenCV/numpy
  wheels are fetched for the build architecture).
- CI and release builds now run on a native arm64 runner too:
  unit tests, GUI smoke, and the system-OpenCV YuNet/SFace forward
  passes + face-engine self-test all run on ARM64.
- Documented Pi limits honestly: auto-brightness needs a
  `/sys/class/backlight` device (official Pi touchscreen has one;
  most HDMI monitors expose none and Luma does not do DDC/CI);
  USB webcams (V4L2) work, Pi Camera Modules via libcamera may not
  appear as a plain V4L2 device OpenCV can open.
- No functional/behaviour changes; face unlock remains off by
  default, max 3 attempts then password/PIN, PAM never
  auto-enabled. Not yet hardware-tested on a physical Pi.

## v1.0.6 — lock-screen camera permission denied (video group)

Root cause (Acer, 2026-12-14): Test recognition matched in-session
(score 0.674, threshold 0.36) and PAM now runs hands-off after the
v1.0.5 wake fix, but the helper failed with
`/dev/video0 permission denied (mode crw-rw----, readable=False
writable=False)`. In the desktop session systemd-logind grants the
active user a POSIX ACL on `/dev/video0`, hiding that the user is
not in the `video` group. On lock the session becomes inactive and
logind revokes that ACL; the PAM helper then faces the raw device
node `root:video 0660` and cannot open the camera. The LightDM
greeter user has the same problem at the login screen. Both the
real user and `lightdm` need the `video` group.

- Helper diagnostics: every attempt (success and failure) logs the
  helper's uid/euid/gid/groups plus the camera device
  owner/mode/ACL and whether the attempt counted, to
  `~/.local/state/luma/face-unlock.log`. A `helper start` line
  records PAM_USER, the privilege action (ok/drop/mismatch) and
  the starting identity.
- Group check everywhere: app Face Unlock status, `luma-pam-install
  status`/`enable`, `luma --check`, and the .deb postinst (warn
  only) now check BOTH the invoking user and `lightdm` for `video`
  membership and print the exact one-time fix. Note `usermod`
  takes one login per invocation, so the fix is two commands:
  `sudo usermod -aG video oliver && sudo usermod -aG video lightdm`
  then reboot (relogin for the user; lightdm needs reboot/restart).
- Explicit fix only: new **Fix camera group access…** button in the
  app (confirmation dialog + pkexec admin prompt) and
  `sudo luma-pam-install fix-video-group`. Luma never changes group
  membership silently; installing the .deb never runs usermod.
- Camera fallback: if the configured `/dev/video*` is
  permission-denied or missing, the helper tries the other
  `/dev/video*` devices (each logged), including an opened device
  that produces no frames (metadata node).
- No burned attempts: camera permission/missing/busy/read failures
  (infrastructure — no face was tried) never count toward the
  max-3 attempt budget or cooldown. Real face failures still do.
- Unchanged: glasses/no-glasses enrollment, max 3 attempts then
  PIN/password, never loops or blocks password, off by default,
  PAM opt-in, embeddings local 0600, no password storage/typing.

## v1.0.5 — hands-off lock wake

Cinnamon `SimulateUserActivity` once per lock episode so PAM/face
verify runs without touching mouse/keyboard; LightDM video-group
diagnostic.

## v1.0.4 — camera busy at the lock screen

Periodic camera sampling (open/warmup/close per interval) so auto
brightness never holds the webcam; camera failure diagnostics;
camera failures do not burn attempts.

## v1.0.3 — PAM line placement

Face line inserted before `@include common-auth` (was appended
after password auth and could never unlock); unlock diagnostics
log; threshold 0.36; tray at login.

## v1.0.2 — OpenCV 4.6 model compatibility

fp32 SFace + YuNet 2022mar models, inference self-test.

## v1.0.1 — enrollment/toggle fixes

Enrollment pauses auto-brightness capture; photo import dialog;
toggle reflects real PAM state.
