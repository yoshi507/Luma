"""Opt-in PAM integration for Face Unlock. NEVER runs on package install
for users who have not opted in. (The .deb postinst re-runs `enable`
ONLY if the marker is already present, to repair the v1.0.0-1.0.2
placement bug described below for users who already enabled it.)

Enabling inserts ONE line into the Cinnamon screensaver and LightDM PAM
services, marked with a comment so it can be removed cleanly:

  auth sufficient pam_exec.so seteuid quiet /usr/bin/luma-face-verify # luma-face-unlock

PLACEMENT IS EVERYTHING (v1.0.3 fix): the line must come BEFORE the
password stack. On Mint/Ubuntu neither lightdm nor cinnamon-screensaver
mentions pam_unix directly — they `@include common-auth`, and
common-auth is where pam_unix lives:

    auth [success=1 default=ignore] pam_unix.so nullok
    auth requisite pam_deny.so
    auth required pam_permit.so

v1.0.0-1.0.2 searched the service file for "pam_unix", found nothing,
and appended the face line at the END of the file — after common-auth,
after account/session includes. In that position it could NEVER unlock:
a correct password had already succeeded before it ran, and a wrong
password hit pam_deny (requisite) and terminated the stack before
reaching it. All it did was run pointlessly after password logins,
recording failed face attempts and burning the 3-attempt budget into
cooldown. `enable` now inserts before `@include common-auth` (or
before a direct pam_unix line, whichever comes first) and MOVES an
existing misplaced line to the correct position.

'sufficient' + helper design means: face match -> logged in; anything
else (no match, error, timeout, attempt limit) -> PAM simply continues
to the normal password/PIN prompt. Password auth is never removed or
blocked. Backups are kept next to each file as <file>.luma-backup
(first backup wins — it is the pre-Luma original).

Recovery if anything goes wrong: Ctrl+Alt+F3, log in with your password,
then:  sudo luma-pam-install disable
(or restore the .luma-backup files by hand).
"""
from __future__ import annotations

import argparse
import glob
import grp
import os
import pwd
import shutil
import stat
import sys
from pathlib import Path

MARKER = "# luma-face-unlock"
LINE = f"auth sufficient pam_exec.so seteuid quiet /usr/bin/luma-face-verify {MARKER}"
SERVICES = ["cinnamon-screensaver", "lightdm"]
PAM_DIR = Path("/etc/pam.d")


def _targets(pam_dir: Path) -> list[Path]:
    return [pam_dir / s for s in SERVICES if (pam_dir / s).exists()]


def _is_password_auth_line(line: str) -> bool:
    """True for the line that brings password auth into the stack:
    `@include common-auth`, `auth include common-auth`, or a direct
    `auth ... pam_unix` line."""
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return False
    if stripped.startswith("@include"):
        return "common-auth" in stripped
    parts = stripped.split()
    if parts and parts[0] == "auth":
        if "common-auth" in stripped:
            return True
        if "pam_unix" in stripped:
            return True
    return False


def insertion_index(lines: list[str]) -> int:
    """Where the face line belongs: immediately before password auth.

    Falls back to after leading auth pam_env/pam_nologin lines (never
    appends at end-of-file — that was the v1.0.2 bug)."""
    for i, ln in enumerate(lines):
        if _is_password_auth_line(ln):
            return i
    idx = 0
    for i, ln in enumerate(lines):
        parts = ln.strip().split()
        if parts and parts[0] == "auth" and any(
                m in ln for m in ("pam_env", "pam_nologin")):
            idx = i + 1
    if idx:
        return idx
    for i, ln in enumerate(lines):
        parts = ln.strip().split()
        if parts and parts[0] == "auth":
            return i
    return 0


def placement_ok(lines: list[str]) -> bool:
    """True if the marker line exists AND sits before password auth."""
    marker_at = next((i for i, ln in enumerate(lines) if MARKER in ln), None)
    if marker_at is None:
        return False
    password_at = next(
        (i for i, ln in enumerate(lines) if _is_password_auth_line(ln)), None)
    return password_at is None or marker_at < password_at


def _backup_once(path: Path) -> None:
    backup = Path(f"{path}.luma-backup")
    if not backup.exists():
        shutil.copy2(path, backup)


def enable(pam_dir: Path = PAM_DIR, dry_run: bool = False) -> list[str]:
    actions = []
    for path in _targets(pam_dir):
        lines = path.read_text().splitlines()
        if any(MARKER in ln for ln in lines):
            if placement_ok(lines):
                actions.append(f"{path}: already enabled (correct position)")
                continue
            # v1.0.0-1.0.2 misplaced line: remove and re-insert before
            # password auth. This is the "enrolls but never unlocks" fix.
            lines = [ln for ln in lines if MARKER not in ln]
            at = insertion_index(lines)
            new = lines[:at] + [LINE] + lines[at:]
            actions.append(
                f"{path}: moved face-unlock line before password auth "
                f"(it was after it and could never unlock; "
                f"backup: {path}.luma-backup)")
            if not dry_run:
                _backup_once(path)
                path.write_text("\n".join(new) + "\n")
            continue
        at = insertion_index(lines)
        new = lines[:at] + [LINE] + lines[at:]
        actions.append(f"{path}: insert face-unlock line before password auth "
                       f"(backup: {path}.luma-backup)")
        if not dry_run:
            _backup_once(path)
            path.write_text("\n".join(new) + "\n")
    if (pam_dir / "lightdm").exists():
        actions.extend(lightdm_camera_diagnostic())
    if not actions:
        actions.append("No supported PAM services found "
                       "(cinnamon-screensaver / lightdm). Nothing changed.")
    return actions


def disable(pam_dir: Path = PAM_DIR, dry_run: bool = False) -> list[str]:
    actions = []
    for path in _targets(pam_dir):
        text = path.read_text()
        if MARKER not in text:
            actions.append(f"{path}: not enabled")
            continue
        new = [ln for ln in text.splitlines() if MARKER not in ln]
        actions.append(f"{path}: remove face-unlock line")
        if not dry_run:
            path.write_text("\n".join(new) + "\n")
    return actions


def is_enabled(pam_dir: Path = PAM_DIR) -> bool:
    """Actual on-disk state: True if any supported service carries the
    luma marker. The UI toggle reflects this, not a cached setting."""
    for path in _targets(pam_dir):
        try:
            if MARKER in path.read_text():
                return True
        except OSError:
            continue
    return False


def misplaced(pam_dir: Path = PAM_DIR) -> bool:
    """True if the marker exists somewhere but after password auth
    (the v1.0.0-1.0.2 bug) — enabled on paper, can never unlock."""
    for path in _targets(pam_dir):
        try:
            lines = path.read_text().splitlines()
        except OSError:
            continue
        if any(MARKER in ln for ln in lines) and not placement_ok(lines):
            return True
    return False


# -- LightDM camera-permission diagnostic (v1.0.5) -------------------------
# At the greeter there is no logind session ACL on /dev/video*, and the
# pam_exec helper runs seteuid as the greeter user (lightdm) before the
# real user's session exists. If that user is not in the `video` group
# (and the device is not world-accessible) face verify at *login* can
# fail with a camera-permission error even though screensaver unlock
# works. Luma only ever WARNS about this and prints the optional fix;
# it never changes group membership silently.
def lightdm_camera_diagnostic(user: str = "lightdm",
                              video_group: str = "video",
                              device_paths=None,
                              getpwnam=pwd.getpwnam,
                              getgrall=grp.getgrall) -> list[str]:
    try:
        entry = getpwnam(user)
    except KeyError:
        return [f"lightdm camera: user '{user}' not found; "
                "login face unlock camera access not checked"]
    groups = {g.gr_name for g in getgrall()
              if user in g.gr_mem or g.gr_gid == entry.pw_gid}
    if device_paths is None:
        device_paths = sorted(glob.glob("/dev/video[0-9]*"))
    if video_group in groups:
        return [f"lightdm camera: '{user}' is in '{video_group}' group; "
                "greeter should be able to open the webcam"]
    world_rw = []
    for dev in device_paths:
        try:
            mode = stat.S_IMODE(os.stat(dev).st_mode)
        except OSError:
            continue
        if mode & 0o006 == 0o006:
            world_rw.append(dev)
    if world_rw:
        return [f"lightdm camera: '{user}' is not in '{video_group}' "
                f"group, but {', '.join(world_rw)} is world "
                "read/write, so greeter camera access may still work"]
    devices = ", ".join(device_paths) if device_paths else "no /dev/video* found"
    return [
        f"lightdm camera: WARNING '{user}' is not in '{video_group}' "
        f"group ({devices}); face unlock at the LightDM login screen "
        "may fail to open the webcam (screensaver unlock unaffected). "
        f"Optional fix, only if you want login face unlock: "
        f"sudo usermod -aG {video_group} {user}  then reboot. "
        "Luma never changes group membership automatically."]


def lightdm_camera_warning(**kwargs) -> str | None:
    """One-line warning for the UI, or None when access looks fine."""
    for line in lightdm_camera_diagnostic(**kwargs):
        if "WARNING" in line:
            return ("LightDM user is not in the 'video' group, so face "
                    "unlock at login may not open the webcam. Optional: "
                    "sudo usermod -aG video lightdm, then reboot "
                    "(see: luma-pam-install status)")
    return None


def status(pam_dir: Path = PAM_DIR) -> list[str]:
    out = []
    for svc in SERVICES:
        path = pam_dir / svc
        if not path.exists():
            out.append(f"{svc}: not present")
        else:
            lines = path.read_text().splitlines()
            if not any(MARKER in ln for ln in lines):
                state = "disabled"
            elif placement_ok(lines):
                state = "enabled (before password auth)"
            else:
                state = ("enabled but MISPLACED after password auth — "
                         "can never unlock; run: sudo luma-pam-install enable")
            out.append(f"{svc}: {state}")
    if (pam_dir / "lightdm").exists():
        out.extend(lightdm_camera_diagnostic())
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="luma-pam-install")
    parser.add_argument("action", choices=["enable", "disable", "status"])
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.action in ("enable", "disable") and not args.dry_run \
            and not Path("/etc/pam.d").exists():
        print("No /etc/pam.d — nothing to do.", file=sys.stderr)
        return 1
    fn = {"enable": enable, "disable": disable, "status": status}[args.action]
    try:
        lines = fn(dry_run=args.dry_run) if args.action != "status" else fn()
    except PermissionError:
        print("Permission denied — run with sudo / via the Luma UI toggle.",
              file=sys.stderr)
        return 1
    print("\n".join(lines))
    if args.action == "enable" and not args.dry_run and not is_enabled():
        print("Face unlock is NOT enabled (see above).", file=sys.stderr)
        return 1
    if args.action == "enable" and not args.dry_run:
        print("Face unlock enabled. Password/PIN still works as fallback. "
              "Recovery: Ctrl+Alt+F3 -> sudo luma-pam-install disable")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
