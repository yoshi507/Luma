"""PAM helper: exit 0 only on a positive face match, 1 on anything else.

Invoked by pam_exec with seteuid, so it runs as the authenticating user.
PAM_USER names that user; enrollment is read from their home. Hard alarm
timeout guarantees a login can never hang on this helper.
"""
from __future__ import annotations

import os
import pwd
import signal
import sys
import syslog
from pathlib import Path

from .face import ATTEMPT_TIMEOUT, verify
from .settings import Settings


def main() -> int:
    signal.alarm(int(ATTEMPT_TIMEOUT) + 3)  # absolute backstop
    try:
        user = os.environ.get("PAM_USER") or pwd.getpwuid(os.getuid()).pw_name
        home = Path(pwd.getpwnam(user).pw_dir)
        # Only verify for the user we are actually running as (seteuid);
        # if PAM_USER is someone else, fail through to password.
        if pwd.getpwuid(os.getuid()).pw_name != user:
            syslog.syslog(syslog.LOG_AUTH | syslog.LOG_WARNING,
                          "luma-face-verify: user mismatch, falling through")
            return 1
        settings_path = home / ".config" / "luma" / "settings.json"
        camera_index = Settings.load(settings_path).camera_index
        result = verify(camera_index=camera_index, home=home)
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
        return 1


if __name__ == "__main__":
    sys.exit(main())
