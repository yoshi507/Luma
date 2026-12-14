"""Webcam capture via OpenCV + V4L2. Privacy: frames live in memory only,
are downscaled for analysis, and are never written to disk or sent anywhere.
Degrades gracefully when OpenCV or a camera is missing."""
from __future__ import annotations

import glob
import grp
import os
import pwd
import stat
import subprocess


def camera_holders(index: int, proc_root: str = "/proc") -> list[str]:
    """Best-effort list of processes holding /dev/video<index> open.

    Scans /proc/*/fd symlinks (readable for our own processes; other
    users' may be hidden). Used only for diagnostics in the unlock log
    so "camera busy" can name the holder instead of guessing.
    """
    target = f"/dev/video{index}"
    holders = []
    try:
        pids = [p for p in os.listdir(proc_root) if p.isdigit()]
    except Exception:
        return holders
    for pid in pids:
        fd_dir = os.path.join(proc_root, pid, "fd")
        try:
            fds = os.listdir(fd_dir)
        except Exception:
            continue
        for fd in fds:
            try:
                if os.readlink(os.path.join(fd_dir, fd)) != target:
                    continue
            except Exception:
                continue
            name = ""
            try:
                with open(os.path.join(proc_root, pid, "comm")) as fh:
                    name = fh.read().strip()
            except Exception:
                pass
            holders.append(f"{name or 'pid'}[{pid}]")
            break
    return holders


def process_identity(getuid=os.getuid, geteuid=os.geteuid,
                     getgid=os.getgid, getegid=os.getegid,
                     getgroups=os.getgroups,
                     getpwuid=pwd.getpwuid, getgrgid=grp.getgrgid) -> dict:
    """Who this process actually is, for the unlock log (v1.0.6).

    Root cause of the Acer lock-screen failure: in the desktop session
    systemd-logind grants the active user an ACL on /dev/video0, so
    Test recognition works even when the user is not in the `video`
    group. On lock the session becomes inactive and logind REVOKES
    that ACL; the PAM helper (pam_exec seteuid -> PAM_USER) then faces
    the raw device node, typically root:video 0660 (crw-rw----), and
    gets permission denied unless PAM_USER is really in `video`.
    Logging uid/euid/gid/groups next to the device owner/mode/ACL
    makes that visible in one line instead of another guessing round.
    Never raises — this runs on the PAM auth path.
    """
    def _name(fn, ident):
        try:
            rec = fn(ident)
            return getattr(rec, "pw_name", None) or getattr(rec, "gr_name", str(ident))
        except Exception:
            return str(ident)
    try:
        uid, euid = getuid(), geteuid()
        gid, egid = getgid(), getegid()
        group_ids = list(getgroups())
    except Exception:
        return {"uid": None, "euid": None, "gid": None, "egid": None,
                "user": "?", "groups": []}
    all_gids = list(dict.fromkeys([egid, gid, *group_ids]))
    return {"uid": uid, "euid": euid, "gid": gid, "egid": egid,
            "user": _name(getpwuid, euid),
            "groups": [_name(getgrgid, g) for g in all_gids]}


def identity_summary(identity: dict | None = None) -> str:
    ident = identity if identity is not None else process_identity()
    groups = ",".join(ident.get("groups") or []) or "none"
    return (f"uid={ident.get('uid')} euid={ident.get('euid')} "
            f"gid={ident.get('gid')} egid={ident.get('egid')} "
            f"user={ident.get('user')} groups=[{groups}]")


def device_acl_summary(path: str, runner=None) -> str:
    """POSIX ACL entries on the device, e.g. 'user:oliver:rw-'.

    This is how the logind session ACL shows up; its absence at the
    lock screen (with mode 0660 root:video) is the v1.0.6 diagnosis.
    Best-effort via getfacl with a short timeout; 'unknown' if the
    tool is missing/fails, 'none' if there are no named-user/group
    ACL entries. Never raises.
    """
    if runner is None:
        def runner(cmd):
            return subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=2)
    try:
        out = runner(["getfacl", "-cp", path])
        text = getattr(out, "stdout", "") or ""
        if getattr(out, "returncode", 1) != 0:
            return "unknown"
    except Exception:
        return "unknown"
    entries = []
    for line in text.splitlines():
        line = line.strip()
        # Named entries only: user:<name>:<perms> / group:<name>:<perms>
        # (the unnamed user::/group::/other::/mask:: lines just restate
        # the mode bits already logged).
        parts = line.split(":")
        if len(parts) == 3 and parts[0] in ("user", "group") and parts[1]:
            entries.append(line)
    return ",".join(entries) if entries else "none"


def camera_device_status(index: int, dev_root: str = "/dev",
                         proc_root: str = "/proc", acl_fn=None,
                         access_fn=os.access) -> dict:
    """Distinguish missing vs permission-denied vs busy for diagnostics.

    Returns {path, exists, readable, writable, mode, mode_octal,
    owner, group, acl, holders}. Never raises — PAM auth path.
    """
    path = os.path.join(dev_root, f"video{index}")
    status = {"path": path, "exists": False, "readable": False,
              "writable": False, "mode": None, "mode_octal": None,
              "owner": None, "group": None, "acl": None, "holders": []}
    try:
        st = os.stat(path)
        status["exists"] = True
        status["mode"] = stat.filemode(st.st_mode)
        status["mode_octal"] = format(stat.S_IMODE(st.st_mode), "04o")
        try:
            status["owner"] = pwd.getpwuid(st.st_uid).pw_name
        except Exception:
            status["owner"] = str(st.st_uid)
        try:
            status["group"] = grp.getgrgid(st.st_gid).gr_name
        except Exception:
            status["group"] = str(st.st_gid)
        status["readable"] = access_fn(path, os.R_OK)
        status["writable"] = access_fn(path, os.W_OK)
        status["acl"] = (acl_fn or device_acl_summary)(path)
    except Exception:
        return status
    if dev_root == "/dev":
        status["holders"] = camera_holders(index, proc_root)
    return status


def camera_failure_kind(status: dict) -> str:
    """'missing' | 'permission' | 'busy' for a device-status dict.

    'busy' means the node looks accessible but the open still failed
    (another process holds it, driver hiccup, metadata node, ...).
    """
    if not status.get("exists"):
        return "missing"
    if not (status.get("readable") and status.get("writable")):
        return "permission"
    return "busy"


def describe_camera_failure(index: int, dev_root: str = "/dev",
                            proc_root: str = "/proc",
                            status: dict | None = None) -> str:
    """Human reason a camera open failed: missing / permission / busy,
    with device owner/mode/ACL so the log line is self-diagnosing."""
    st = status if status is not None else camera_device_status(
        index, dev_root, proc_root)
    if not st["exists"]:
        return (f"camera device {st['path']} missing "
                f"(no such device — wrong camera index or unplugged?)")
    detail = (f"mode {st['mode']} ({st.get('mode_octal')}) "
              f"owner={st.get('owner')}:{st.get('group')} "
              f"acl={st.get('acl')} readable={st['readable']} "
              f"writable={st['writable']}")
    if camera_failure_kind(st) == "permission":
        return (f"camera device {st['path']} permission denied "
                f"({detail} — the logind session ACL is revoked on "
                f"lock, so the user must be in the 'video' group)")
    holders = ", ".join(st["holders"]) or "holder not visible"
    return (f"camera {st['path']} busy (open failed after retries; "
            f"{detail}; held by: {holders})")


def candidate_camera_indices(primary: int, dev_root: str = "/dev") -> list[int]:
    """[primary, *other /dev/videoN sorted] for fallback opens (v1.0.6).

    If the configured device is permission-denied or missing at the
    lock screen, another node (second camera, different numbering
    after reboot) may still be openable. Primary always first so the
    normal path is unchanged.
    """
    others = []
    for dev in glob.glob(os.path.join(dev_root, "video[0-9]*")):
        try:
            idx = int(os.path.basename(dev).removeprefix("video"))
        except ValueError:
            continue
        if idx != primary:
            others.append(idx)
    return [primary] + sorted(others)


def list_cameras() -> list[tuple[int, str]]:
    """[(index, label)] from /dev/video* (capture-capable nodes first)."""
    cams = []
    for dev in sorted(glob.glob("/dev/video*")):
        try:
            idx = int(dev.removeprefix("/dev/video"))
        except ValueError:
            continue
        name = ""
        try:
            name = open(f"/sys/class/video4linux/video{idx}/name").read().strip()
        except Exception:
            pass
        cams.append((idx, name or f"Camera {idx}"))
    return cams


class Camera:
    def __init__(self, index: int = 0, width: int = 320, height: int = 240):
        self.index = index
        self.width = width
        self.height = height
        self._cap = None
        self.error: str | None = None

    @property
    def is_open(self) -> bool:
        return self._cap is not None

    def open(self) -> bool:
        try:
            import cv2
        except ImportError:
            self.error = "OpenCV (python3-opencv) is not installed."
            return False
        cap = cv2.VideoCapture(self.index, cv2.CAP_V4L2)
        if not cap.isOpened():
            cap.release()
            self.error = f"Camera {self.index} could not be opened."
            return False
        # Small frames are plenty for ambient sensing and keep CPU/RAM low
        # on old hardware. Ask for manual-ish exposure where supported so
        # readings are steadier; compensation handles the rest.
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        self._cap = cap
        self.error = None
        return True

    def capture(self):
        """Return (frame, exposure, gain) or (None, None, None) on failure."""
        if self._cap is None:
            return None, None, None
        import cv2

        ok, frame = self._cap.read()
        if not ok or frame is None:
            return None, None, None
        exposure = self._cap.get(cv2.CAP_PROP_EXPOSURE) or None
        gain = self._cap.get(cv2.CAP_PROP_GAIN) or None
        # Many webcams report exposure in odd units / -1 when auto; only
        # trust plausible positive values, engine clamps the rest.
        if exposure is not None and not (0 < exposure < 100000):
            exposure = None
        if gain is not None and not (0 < gain < 1000):
            gain = None
        return frame, exposure, gain

    def close(self) -> None:
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None
