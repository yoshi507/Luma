"""PAM helper: exit 0 only on a positive face match, 1 on anything else.

Invoked by pam_exec with seteuid, so it should run as the authenticating
user. Enrollment/settings/log paths are resolved from PAM_USER's passwd
entry — never from $HOME, which under PAM may be /root or unset.
If seteuid did not take effect and we are root, we drop privileges to
PAM_USER ourselves before touching the camera or their files; if we are
some other user entirely, fail through to password.

Every outcome is logged to ~/.local/state/luma/face-unlock.log (and
syslog) with the reason — v1.0.2 failures were invisible to the user.
Hard alarm timeout guarantees a login can never hang on this helper:
15s covers cold OpenCV import + model load on a Pentium plus the 8s
capture loop.
"""
from __future__ import annotations

import os
import pwd
import signal
import sys
import syslog
import time
from pathlib import Path

from .camera import identity_summary
from .face import log_attempt, log_event, verify
from .settings import Settings

ALARM_SECONDS = 15


def resolve_user(environ=None, euid=None):
    """(user, home, action) where action is 'ok', 'drop' (root -> user)
    or 'mismatch' (fail through). Pure logic, unit-tested."""
    environ = os.environ if environ is None else environ
    euid = os.geteuid() if euid is None else euid
    user = environ.get("PAM_USER") or pwd.getpwuid(euid).pw_name
    home = Path(pwd.getpwnam(user).pw_dir)
    if pwd.getpwuid(euid).pw_name == user:
        return user, home, "ok"
    if euid == 0:
        return user, home, "drop"
    return user, home, "mismatch"


def _drop_privileges(user: str) -> None:
    pw = pwd.getpwnam(user)
    os.initgroups(user, pw.pw_gid)
    os.setgid(pw.pw_gid)
    os.setuid(pw.pw_uid)
    if os.geteuid() != pw.pw_uid:
        raise RuntimeError("privilege drop failed")


def main() -> int:
    signal.alarm(ALARM_SECONDS)  # absolute backstop, incl. cv2 import
    started = time.monotonic()
    user = home = None
    try:
        user, home, action = resolve_user()
        # v1.0.6 diagnosis: log who the helper actually runs as.
        # On lock, logind revokes its session ACL on /dev/video*, so
        # whether this process's groups include `video` (and whether
        # we start as root and drop, as PAM_USER, or as lightdm)
        # decides if the camera opens at all. verify() logs the
        # post-drop identity + device owner/mode/ACL on its line.
        log_event(home, "pam",
                  f"helper start PAM_USER={user} action={action} "
                  f"{identity_summary()}")
        if action == "mismatch":
            result = {"match": False, "score": 0.0, "slot": None,
                      "reason": f"user mismatch: PAM_USER={user} but "
                                f"euid={os.geteuid()}, falling through"}
            syslog.syslog(syslog.LOG_AUTH | syslog.LOG_WARNING,
                          f"luma-face-verify: {result['reason']}")
            result["diagnostic"] = identity_summary()
            result["infra_failure"] = True
            result["attempt_counted"] = False
            log_attempt(home, "pam", result,
                        time.monotonic() - started)
            return 1
        if action == "drop":
            _drop_privileges(user)
        settings_path = home / ".config" / "luma" / "settings.json"
        settings = Settings.load(settings_path)
        result = verify(camera_index=settings.camera_index, home=home,
                        require_liveness=settings.face_liveness,
                        source="pam")
        syslog.syslog(syslog.LOG_AUTH | syslog.LOG_INFO,
                      f"luma-face-verify: user={user} match={result['match']} "
                      f"score={result['score']} reason={result['reason']}")
        return 0 if result["match"] else 1
    except Exception as exc:  # never fail open, never block password
        try:
            syslog.syslog(syslog.LOG_AUTH | syslog.LOG_WARNING,
                          f"luma-face-verify: error {exc}, falling through")
        except Exception:
            pass
        if home is not None:
            log_attempt(home, "pam",
                        {"match": False, "score": 0.0, "slot": None,
                         "reason": f"helper error: {exc}"},
                        time.monotonic() - started)
        return 1


if __name__ == "__main__":
    sys.exit(main())
