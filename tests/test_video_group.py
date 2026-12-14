"""v1.0.6 regression: lock-screen camera permission denied.

Acer evidence 2026-12-14: Test recognition MATCH 0.674 in-session,
but PAM at the lock screen failed "/dev/video0 permission denied
(mode crw-rw----, readable=False writable=False)". In-session
systemd-logind grants the active user an ACL on /dev/video0; on
lock the session goes inactive and logind revokes it, leaving the
raw root:video 0660 node. The user (screensaver) and lightdm
(login) must really be in the `video` group. Luma warns + offers
an explicit admin-approved fix, never changes groups silently,
falls back across /dev/video*, logs helper identity + device
owner/mode/ACL, and camera-permission failure never burns the
max-3 attempt budget.
"""
import collections
import os
import pathlib

import pytest

from luma import face, pam_install
from luma.camera import (camera_device_status, camera_failure_kind,
                         candidate_camera_indices,
                         describe_camera_failure, device_acl_summary,
                         identity_summary, process_identity)

Pw = collections.namedtuple("Pw", "pw_name pw_gid pw_uid pw_dir")
Gr = collections.namedtuple("Gr", "gr_name gr_gid gr_mem")

GIDS = {"oliver": 1000, "lightdm": 999}


def fake_getpwnam(name):
    if name not in GIDS:
        raise KeyError(name)
    return Pw(name, GIDS[name], GIDS[name], f"/home/{name}")


def groups_with_video(members):
    return [Gr("video", 44, list(members)),
            Gr("oliver", 1000, []), Gr("lightdm", 999, [])]


# -- group status / diagnostic / warning -----------------------------------

def test_both_user_and_lightdm_checked():
    status = pam_install.video_group_status(
        ["oliver", "lightdm"], getpwnam=fake_getpwnam,
        getgrall=lambda: groups_with_video([]))
    assert [(e["user"], e["exists"], e["in_video_group"])
            for e in status] == [("oliver", True, False),
                                 ("lightdm", True, False)]
    status = pam_install.video_group_status(
        ["oliver", "lightdm"], getpwnam=fake_getpwnam,
        getgrall=lambda: groups_with_video(["oliver", "lightdm"]))
    assert all(e["in_video_group"] for e in status)


def test_diagnostic_warns_with_exact_two_command_fix(tmp_path):
    dev = tmp_path / "video0"
    dev.write_bytes(b"")
    os.chmod(dev, 0o660)
    lines = pam_install.camera_group_diagnostic(
        users=["oliver", "lightdm"], device_paths=[str(dev)],
        getpwnam=fake_getpwnam, getgrall=lambda: groups_with_video([]))
    text = "\n".join(lines)
    assert text.count("WARNING") == 2
    assert "ACL is revoked" in text
    # usermod takes ONE login: the fix is two commands, never the
    # invalid `usermod -aG video oliver lightdm`.
    assert ("sudo usermod -aG video oliver && "
            "sudo usermod -aG video lightdm") in text
    assert "usermod -aG video oliver lightdm" not in text
    assert "never changes groups silently" in text
    assert "reboot" in text


def test_warning_none_when_both_in_group_and_text_when_not():
    assert pam_install.camera_group_warning(
        users=["oliver", "lightdm"], getpwnam=fake_getpwnam,
        getgrall=lambda: groups_with_video(["oliver", "lightdm"])) is None
    warning = pam_install.camera_group_warning(
        users=["oliver", "lightdm"], getpwnam=fake_getpwnam,
        getgrall=lambda: groups_with_video(["lightdm"]))
    assert "oliver not in the 'video' group" in warning
    assert "sudo usermod -aG video oliver" in warning
    assert "Fix camera group access" in warning


def test_invoking_user_under_sudo_and_pkexec():
    assert pam_install.invoking_user(
        {"SUDO_USER": "oliver", "USER": "root"}) == "oliver"
    assert pam_install.invoking_user(
        {"USER": "root", "LOGNAME": "root", "PKEXEC_UID": "1000"},
        getpwuid=lambda uid: Pw("oliver", 1000, 1000, "/home/oliver"),
    ) == "oliver"
    assert pam_install.default_camera_users(
        {"SUDO_USER": "oliver"}) == ["oliver", "lightdm"]


# -- explicit fix only ------------------------------------------------------

def test_fix_video_group_dry_run_and_nonroot_refusal():
    lines = pam_install.fix_video_group(
        users=["oliver", "lightdm"], dry_run=True,
        getpwnam=fake_getpwnam, getgrall=lambda: groups_with_video([]))
    assert "would run: usermod -aG video oliver" in "\n".join(lines)
    assert "would run: usermod -aG video lightdm" in "\n".join(lines)
    with pytest.raises(PermissionError):
        pam_install.fix_video_group(
            users=["oliver"], geteuid=lambda: 1000,
            getpwnam=fake_getpwnam,
            getgrall=lambda: groups_with_video([]))


def test_fix_video_group_root_runs_one_usermod_per_missing_user():
    calls = []

    class Result:
        returncode = 0
        stderr = ""

    lines = pam_install.fix_video_group(
        users=["oliver", "lightdm", "ghost", "bad;rm"],
        runner=lambda cmd: calls.append(cmd) or Result(),
        geteuid=lambda: 0, getpwnam=fake_getpwnam,
        getgrall=lambda: groups_with_video(["lightdm"]))
    # Only oliver was missing; lightdm already in group, ghost does
    # not exist, unsafe username refused. One login per usermod.
    assert calls == [["usermod", "-aG", "video", "oliver"]]
    text = "\n".join(lines)
    assert "added 'oliver'" in text and "reboot" in text
    assert "refusing unsafe username" in text


def test_no_silent_group_change_in_install_paths():
    root = pathlib.Path(pam_install.__file__).resolve().parent.parent
    deb = (root / "packaging" / "build-deb.sh").read_text()
    postinst = deb[deb.index("DEBIAN/postinst"):]
    assert "usermod" not in postinst  # warn only, never usermod
    assert "camera group" in postinst
    src = pathlib.Path(pam_install.__file__).read_text()
    # enable()/status() must not call the fix.
    for fn in ("def enable", "def status"):
        body = src[src.index(fn):]
        body = body[:body.index("\ndef ", 1)]
        assert "fix_video_group(" not in body


# -- camera identity / device diagnostics -----------------------------------

def test_process_identity_and_summary_mocked():
    ident = process_identity(
        getuid=lambda: 1000, geteuid=lambda: 1000,
        getgid=lambda: 1000, getegid=lambda: 1000,
        getgroups=lambda: [1000, 27],
        getpwuid=lambda uid: Pw("oliver", 1000, 1000, "/home/oliver"),
        getgrgid=lambda gid: Gr({1000: "oliver", 27: "sudo"}[gid],
                                gid, []))
    assert ident["user"] == "oliver"
    assert ident["groups"] == ["oliver", "sudo"]  # no `video`: the bug
    summary = identity_summary(ident)
    assert "uid=1000 euid=1000" in summary
    assert "groups=[oliver,sudo]" in summary


def test_device_acl_summary_parses_named_entries():
    class Out:
        returncode = 0
        stdout = ("user::rw-\nuser:oliver:rw-\ngroup::rw-\n"
                  "mask::rw-\nother::---\n")

    assert device_acl_summary(
        "/dev/video0", runner=lambda cmd: Out()) == "user:oliver:rw-"

    class Out2:
        returncode = 0
        stdout = "user::rw-\ngroup::rw-\nmask::rw-\nother::---\n"

    assert device_acl_summary(
        "/dev/video0", runner=lambda cmd: Out2()) == "none"
    assert device_acl_summary(
        "/dev/video0",
        runner=lambda cmd: (_ for _ in ()).throw(OSError())) == "unknown"


def test_device_status_owner_mode_acl_and_failure_kind(tmp_path):
    dev = tmp_path / "video0"
    dev.write_bytes(b"")
    os.chmod(dev, 0o660)
    st = camera_device_status(
        0, dev_root=str(tmp_path), acl_fn=lambda path: "none",
        access_fn=lambda path, mode: False)
    assert st["exists"] and st["mode_octal"] == "0660"
    assert st["owner"] and st["group"] and st["acl"] == "none"
    assert camera_failure_kind(st) == "permission"
    text = describe_camera_failure(0, status=st)
    assert "permission denied" in text
    assert "owner=" in text and "acl=none" in text
    assert "logind session ACL is revoked" in text
    missing = camera_device_status(7, dev_root=str(tmp_path))
    assert camera_failure_kind(missing) == "missing"


def test_candidate_indices_primary_first_then_others(tmp_path):
    for idx in (0, 1, 3):
        (tmp_path / f"video{idx}").write_bytes(b"")
    (tmp_path / "videoX").write_bytes(b"")
    assert candidate_camera_indices(0, str(tmp_path)) == [0, 1, 3]
    assert candidate_camera_indices(3, str(tmp_path)) == [3, 0, 1]
    assert candidate_camera_indices(2, str(tmp_path)) == [2, 0, 1, 3]


# -- verify(): fallback, logging, no-burn -----------------------------------

class FakeEngine:
    def embed(self, frame):
        return [1.0, 0.0], [0, 0, 100, 100, 30, 40, 70, 40,
                            50, 60, 35, 80, 65, 80]


class FakeCam:
    def __init__(self, index, opens=True, frames=True):
        self.index = index
        self.opens = opens
        self.frames = frames
        self.closed = False
        self.error = None

    def open(self):
        return self.opens

    def capture(self):
        return (object(), None, None) if self.frames else (None, None, None)

    def close(self):
        self.closed = True


def status_for(kind_by_index):
    def fn(idx):
        kind = kind_by_index.get(idx, "busy")
        return {"path": f"/dev/video{idx}",
                "exists": kind != "missing",
                "readable": kind == "busy", "writable": kind == "busy",
                "mode": "crw-rw----", "mode_octal": "0660",
                "owner": "root", "group": "video", "acl": "none",
                "holders": []}
    return fn


IDENTITY = {"uid": 1000, "euid": 1000, "gid": 1000, "egid": 1000,
            "user": "oliver", "groups": ["oliver", "sudo"]}


def make_dev_root(tmp_path, indices):
    dev = tmp_path / "dev"
    dev.mkdir()
    for idx in indices:
        (dev / f"video{idx}").write_bytes(b"")
    return str(dev)


def test_verify_permission_on_primary_falls_back_and_logs(tmp_path):
    face.save_embedding("glasses", [1.0, 0.0], home=tmp_path)
    cams = {0: FakeCam(0, opens=False), 1: FakeCam(1, opens=True)}
    r = face.verify(
        home=tmp_path, engine=FakeEngine(), timeout=4,
        require_liveness=False, source="pam",
        camera_factory=lambda idx: cams[idx],
        dev_root=make_dev_root(tmp_path, [0, 1]),
        device_status_fn=status_for({0: "permission", 1: "busy"}),
        identity_fn=lambda: dict(IDENTITY))
    assert r["match"] is True and r["camera_index"] == 1
    assert r["attempt_counted"] is True  # success resets limiter
    line = face.recent_log(tmp_path)[-1]
    # Success debug line: identity + device + fallback reason.
    assert "uid=1000" in line and "groups=[oliver,sudo]" in line
    assert "device=/dev/video1" in line and "owner=root:video" in line
    assert "acl=none" in line and "permission denied" in line
    assert cams[1].closed


def test_verify_permission_everywhere_does_not_burn_attempts(tmp_path):
    face.save_embedding("glasses", [1.0, 0.0], home=tmp_path)
    for _ in range(4):  # more than max-3: still no cooldown
        r = face.verify(
            home=tmp_path, engine=FakeEngine(), timeout=4,
            require_liveness=False, source="pam",
            camera_factory=lambda idx: FakeCam(idx, opens=False),
            dev_root=make_dev_root(tmp_path, [0, 1])
            if not (tmp_path / "dev").exists() else str(tmp_path / "dev"),
            device_status_fn=status_for({0: "permission",
                                         1: "permission"}),
            identity_fn=lambda: dict(IDENTITY))
        assert r["match"] is False
        assert r["infra_failure"] is True
        assert r["attempt_counted"] is False
        assert "permission denied" in r["reason"]
        assert "attempt not counted" in r["reason"]
        assert ("sudo usermod -aG video oliver && "
                "sudo usermod -aG video lightdm") in r["reason"]
    assert not (face.face_dir(tmp_path) / "attempts.json").exists()
    assert face.AttemptLimiter(home=tmp_path).check()[0] is True
    line = face.recent_log(tmp_path)[-1]
    assert "infra_failure=True" in line
    assert "attempt_counted=False" in line
    assert "uid=1000" in line and "owner=root:video" in line


def test_verify_missing_primary_falls_back(tmp_path):
    face.save_embedding("glasses", [1.0, 0.0], home=tmp_path)
    cams = {0: FakeCam(0, opens=False), 2: FakeCam(2, opens=True)}
    r = face.verify(
        home=tmp_path, engine=FakeEngine(), timeout=4,
        require_liveness=False,
        camera_factory=lambda idx: cams[idx],
        dev_root=make_dev_root(tmp_path, [2]),
        device_status_fn=status_for({0: "missing", 2: "busy"}),
        identity_fn=lambda: dict(IDENTITY))
    assert r["match"] is True and r["camera_index"] == 2
    assert "missing" in r["diagnostic"]


def test_verify_opened_but_no_frames_tries_next_device(tmp_path):
    face.save_embedding("glasses", [1.0, 0.0], home=tmp_path)
    cams = {0: FakeCam(0, opens=True, frames=False),
            1: FakeCam(1, opens=True, frames=True)}
    r = face.verify(
        home=tmp_path, engine=FakeEngine(), timeout=6,
        require_liveness=False,
        camera_factory=lambda idx: cams[idx],
        dev_root=make_dev_root(tmp_path, [0, 1]),
        device_status_fn=status_for({0: "busy", 1: "busy"}),
        identity_fn=lambda: dict(IDENTITY))
    assert r["match"] is True and r["camera_index"] == 1
    assert "no frames" in r["diagnostic"]


def test_verify_camera_read_failure_zero_frames_no_burn(tmp_path):
    face.save_embedding("glasses", [1.0, 0.0], home=tmp_path)
    r = face.verify(home=tmp_path, engine=FakeEngine(),
                    capture=lambda: None, timeout=2,
                    identity_fn=lambda: dict(IDENTITY))
    assert r["match"] is False and r["frames"] == 0
    assert r["infra_failure"] is True and r["attempt_counted"] is False
    assert not (face.face_dir(tmp_path) / "attempts.json").exists()


def test_verify_real_face_failure_still_burns_attempt(tmp_path):
    # Max-3 protection unchanged for actual face attempts.
    face.save_embedding("glasses", [1.0, 0.0], home=tmp_path)

    class WrongFace:
        def embed(self, frame):
            return [0.0, 1.0], [0, 0, 100, 100] + [0.0] * 10

    r = face.verify(home=tmp_path, engine=WrongFace(),
                    capture=lambda: object(), timeout=0.6,
                    identity_fn=lambda: dict(IDENTITY))
    assert r["match"] is False and r["infra_failure"] is False
    assert r["attempt_counted"] is True
    assert (face.face_dir(tmp_path) / "attempts.json").exists()
