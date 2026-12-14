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
import re
import shutil
import stat
import subprocess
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
    if not actions:
        actions.append("No supported PAM services found "
                       "(cinnamon-screensaver / lightdm). Nothing changed.")
        return actions
    actions.extend(camera_group_diagnostic())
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


# -- Camera 'video' group diagnostic + explicit fix (v1.0.5/v1.0.6) -------
# Root cause (Acer, 2026-12-14): Test recognition matched (0.674) in the
# desktop session, but at the lock screen the PAM helper got
# "/dev/video0 permission denied (mode crw-rw----, readable=False
# writable=False)". In-session, systemd-logind grants the active user a
# POSIX ACL on /dev/video0, hiding the fact that the user is not in the
# `video` group. On lock the session goes inactive, logind REVOKES the
# ACL, and the helper (pam_exec seteuid -> PAM_USER) faces the raw node:
# root:video 0660. Without `video` membership it cannot open the camera.
# The LightDM greeter user has the same problem at the login screen
# (no session ACL there at all). So BOTH the real user and `lightdm`
# need the group. Luma only ever WARNS automatically (status / enable /
# app / deb postinst) and offers an explicit, admin-approved fix
# (app button via pkexec, or `luma-pam-install fix-video-group` run
# with sudo); it NEVER changes group membership silently.
VIDEO_GROUP = "video"
GREETER_USER = "lightdm"
_USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]*[$]?$")


def user_groups(user: str, getpwnam=pwd.getpwnam,
                getgrall=grp.getgrall) -> set[str] | None:
    """Group names for `user` (primary + supplementary), or None if the
    user does not exist. Reads /etc/group, so it reflects membership
    that will apply to NEW sessions (current session groups may lag)."""
    try:
        entry = getpwnam(user)
    except KeyError:
        return None
    return {g.gr_name for g in getgrall()
            if user in g.gr_mem or g.gr_gid == entry.pw_gid}


def invoking_user(environ=None, getpwuid=pwd.getpwuid,
                  geteuid=os.geteuid) -> str | None:
    """The human who invoked us, even under sudo/pkexec (where $USER is
    root): SUDO_USER, then PKEXEC_UID, then $USER/$LOGNAME, then euid."""
    environ = os.environ if environ is None else environ
    for var in ("SUDO_USER", "USER", "LOGNAME"):
        name = (environ.get(var) or "").strip()
        if name and name != "root":
            return name
    pkexec_uid = environ.get("PKEXEC_UID")
    if pkexec_uid:
        try:
            return getpwuid(int(pkexec_uid)).pw_name
        except Exception:
            pass
    try:
        name = getpwuid(geteuid()).pw_name
        return name if name != "root" else None
    except Exception:
        return None


def default_camera_users(environ=None, **kwargs) -> list[str]:
    """Users who need `video` for face unlock: the invoking user
    (screensaver unlock runs as them) + the LightDM greeter user
    (login-screen unlock). Deduped, order preserved."""
    users = []
    me = invoking_user(environ, **kwargs)
    if me:
        users.append(me)
    if GREETER_USER not in users:
        users.append(GREETER_USER)
    return users


def video_group_status(users=None, video_group: str = VIDEO_GROUP,
                       getpwnam=pwd.getpwnam,
                       getgrall=grp.getgrall) -> list[dict]:
    """[{user, exists, in_video_group, groups}] for each user."""
    if users is None:
        users = default_camera_users()
    out = []
    for user in users:
        groups = user_groups(user, getpwnam=getpwnam, getgrall=getgrall)
        out.append({"user": user, "exists": groups is not None,
                    "in_video_group": bool(groups and video_group in groups),
                    "groups": sorted(groups or [])})
    return out


def video_group_fix_command(users) -> str:
    """Exact one-time terminal fix. NOTE: usermod takes ONE login per
    invocation (`usermod -aG video oliver lightdm` is invalid and
    fails), so this is one command per user joined with &&."""
    return " && ".join(f"sudo usermod -aG {VIDEO_GROUP} {u}" for u in users)


def camera_group_diagnostic(users=None, video_group: str = VIDEO_GROUP,
                            device_paths=None, getpwnam=pwd.getpwnam,
                            getgrall=grp.getgrall) -> list[str]:
    """Status lines for BOTH the invoking user and lightdm."""
    if device_paths is None:
        device_paths = sorted(glob.glob("/dev/video[0-9]*"))
    devices = ", ".join(device_paths) if device_paths else "no /dev/video* found"
    lines = []
    missing = []
    for entry in video_group_status(users, video_group,
                                    getpwnam=getpwnam, getgrall=getgrall):
        user = entry["user"]
        if not entry["exists"]:
            lines.append(f"camera group: user '{user}' not found; "
                         "camera access for them not checked")
        elif entry["in_video_group"]:
            lines.append(f"camera group: '{user}' is in '{video_group}' "
                         "group; lock/login camera access should work")
        else:
            # World-rw device would still work without the group.
            world_rw = []
            for dev in device_paths:
                try:
                    if stat.S_IMODE(os.stat(dev).st_mode) & 0o006 == 0o006:
                        world_rw.append(dev)
                except OSError:
                    continue
            if world_rw:
                lines.append(
                    f"camera group: '{user}' is not in '{video_group}' "
                    f"group, but {', '.join(world_rw)} is world "
                    "read/write, so camera access may still work")
            else:
                missing.append(user)
                lines.append(
                    f"camera group: WARNING '{user}' is not in "
                    f"'{video_group}' group ({devices}); in-session the "
                    "logind ACL hides this, but on lock the ACL is "
                    "revoked and face unlock will fail with camera "
                    "permission denied (root:video 0660).")
    if missing:
        lines.append(
            "camera group: one-time fix (explicit, Luma never changes "
            "groups silently): click 'Fix camera group access' in the "
            "Luma app and approve the admin prompt, or run: "
            f"{video_group_fix_command(missing)}  then reboot "
            "(a group change needs a new session: relogin for your "
            "user, reboot/restart for lightdm).")
    return lines


def camera_group_warning(users=None, **kwargs) -> str | None:
    """One-line warning for the UI, or None when access looks fine."""
    status = video_group_status(users, **{
        k: v for k, v in kwargs.items()
        if k in ("video_group", "getpwnam", "getgrall")})
    missing = [e["user"] for e in status
               if e["exists"] and not e["in_video_group"]]
    if not missing:
        return None
    return (f"{' and '.join(missing)} not in the 'video' group — on "
            "lock the logind camera ACL is revoked and /dev/video0 "
            "(root:video 0660) becomes permission-denied, so face "
            "unlock cannot open the webcam. One-time fix: "
            f"{video_group_fix_command(missing)} then reboot "
            "(relogin for your user; lightdm needs reboot/restart), "
            "or use the 'Fix camera group access' button below and "
            "approve the admin prompt. Luma never changes groups "
            "silently.")


def fix_video_group(users=None, dry_run: bool = False, runner=None,
                    geteuid=os.geteuid, getpwnam=pwd.getpwnam,
                    getgrall=grp.getgrall) -> list[str]:
    """EXPLICIT fix only: add missing users to the `video` group.

    Called solely from the app button (pkexec, admin-approved click)
    or `sudo luma-pam-install fix-video-group`. Never called from
    enable/status/postinst. Requires root; validates usernames;
    skips users already in the group or not existing; one
    `usermod -aG video <user>` per user (usermod takes one login).
    """
    if users is None:
        users = default_camera_users()
    if runner is None:
        def runner(cmd):
            return subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=30)
    lines = []
    todo = []
    for entry in video_group_status(users, getpwnam=getpwnam,
                                    getgrall=getgrall):
        user = entry["user"]
        if not _USERNAME_RE.match(user):
            lines.append(f"camera group: refusing unsafe username {user!r}")
        elif not entry["exists"]:
            lines.append(f"camera group: user '{user}' not found, skipped")
        elif entry["in_video_group"]:
            lines.append(f"camera group: '{user}' already in "
                         f"'{VIDEO_GROUP}' group, nothing to do")
        else:
            todo.append(user)
    if not todo:
        lines.append("camera group: no changes needed")
        return lines
    if dry_run:
        for user in todo:
            lines.append(f"camera group: would run: "
                         f"usermod -aG {VIDEO_GROUP} {user}")
        return lines
    if geteuid() != 0:
        raise PermissionError(
            "fix-video-group must run as root (sudo / pkexec from the "
            "Luma app button) — or run manually: "
            + video_group_fix_command(todo))
    for user in todo:
        result = runner(["usermod", "-aG", VIDEO_GROUP, user])
        if getattr(result, "returncode", 1) != 0:
            err = (getattr(result, "stderr", "") or "").strip()
            raise RuntimeError(
                f"usermod -aG {VIDEO_GROUP} {user} failed: {err}")
        lines.append(f"camera group: added '{user}' to '{VIDEO_GROUP}' "
                     "group")
    lines.append("camera group: reboot now so the new group applies "
                 "everywhere (relogin would fix your user, but "
                 "lightdm needs a reboot/restart), then reset face "
                 "attempts in the Luma app and test Ctrl+Alt+L "
                 "hands-off.")
    return lines


# Back-compat names (v1.0.5): lightdm-only views of the above.
def lightdm_camera_diagnostic(user: str = GREETER_USER, **kwargs) -> list[str]:
    return camera_group_diagnostic(users=[user], **kwargs)


def lightdm_camera_warning(**kwargs) -> str | None:
    return camera_group_warning(users=[GREETER_USER], **kwargs)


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
    out.extend(camera_group_diagnostic())
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="luma-pam-install")
    parser.add_argument("action", choices=["enable", "disable", "status",
                                           "fix-video-group"],
                        help="fix-video-group: EXPLICIT one-time fix, "
                             "adds you + lightdm to the 'video' group "
                             "(run with sudo; never runs automatically)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--user", action="append", dest="users",
                        help="user for fix-video-group (repeatable; "
                             "default: invoking user + lightdm)")
    args = parser.parse_args(argv)
    if args.action in ("enable", "disable") and not args.dry_run \
            and not Path("/etc/pam.d").exists():
        print("No /etc/pam.d — nothing to do.", file=sys.stderr)
        return 1
    try:
        if args.action == "status":
            lines = status()
        elif args.action == "fix-video-group":
            lines = fix_video_group(users=args.users, dry_run=args.dry_run)
        else:
            fn = {"enable": enable, "disable": disable}[args.action]
            lines = fn(dry_run=args.dry_run)
    except PermissionError as exc:
        print(f"Permission denied — {exc} "
              "(run with sudo / via the Luma UI).", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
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
