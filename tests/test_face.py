import os
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luma import face, pam_install


def test_attempt_limiter_max3_then_cooldown(tmp_path):
    clock = [1000.0]
    lim = face.AttemptLimiter(home=tmp_path, now=lambda: clock[0])
    for _ in range(3):
        ok, _ = lim.check()
        assert ok
        lim.record(False)
    ok, why = lim.check()
    assert not ok and ("attempt limit" in why or "cooldown" in why)
    clock[0] += face.COOLDOWN + 1
    ok, _ = lim.check()
    assert ok
    # Success resets.
    lim.record(True)
    assert lim.check()[0]


def test_enrollment_permissions_and_delete(tmp_path):
    face.save_embedding("glasses", [0.1, 0.2, 0.3], home=tmp_path)
    face.save_embedding("no_glasses", [0.4, 0.5, 0.6], home=tmp_path)
    assert face.enrolled_slots(tmp_path) == ["glasses", "no_glasses"]
    path = face.face_dir(tmp_path) / "enrollment.json"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(path.parent).st_mode) == 0o700
    face.delete_enrollment(tmp_path)
    assert face.enrolled_slots(tmp_path) == []


def test_best_match_cosine(tmp_path):
    face.save_embedding("glasses", [1.0, 0.0], home=tmp_path)
    face.save_embedding("no_glasses", [0.0, 1.0], home=tmp_path)
    slot, score = face.best_match([0.99, 0.01], home=tmp_path)
    assert slot == "glasses" and score > 0.99
    slot, score = face.best_match([0.5, 0.5], home=tmp_path)
    assert score < face.MATCH_THRESHOLD + 0.35


class FakeEngine:
    def __init__(self, embedding, face_row=None):
        self.embedding = embedding
        self.face_row = face_row or [0, 0, 100, 100, 30, 40, 70, 40, 50, 60, 35, 80, 65, 80]
        self.calls = 0

    def embed(self, frame):
        self.calls += 1
        row = list(self.face_row)
        row[4] += self.calls * 2  # slight movement for liveness
        row[6] += self.calls * 2
        return self.embedding, row


def test_verify_match_and_no_match(tmp_path):
    face.save_embedding("glasses", [1.0, 0.0], home=tmp_path)
    ok = face.verify(home=tmp_path, engine=FakeEngine([1.0, 0.0]),
                     capture=lambda: object(), timeout=2)
    assert ok["match"] and ok["slot"] == "glasses"
    no = face.verify(home=tmp_path, engine=FakeEngine([0.0, 1.0]),
                     capture=lambda: object(), timeout=0.6)
    assert not no["match"]


def test_verify_fail_through_never_grants(tmp_path):
    # Not enrolled
    r = face.verify(home=tmp_path, engine=FakeEngine([1.0]), capture=lambda: object())
    assert not r["match"] and r["reason"].startswith("not enrolled")
    # Camera dead
    face.save_embedding("glasses", [1.0, 0.0], home=tmp_path)
    r = face.verify(home=tmp_path, engine=FakeEngine([1.0, 0.0]),
                    capture=lambda: None, timeout=1)
    assert not r["match"]
    # Engine explodes
    class Boom:
        def embed(self, frame):
            raise RuntimeError("model corrupt")
    r = face.verify(home=tmp_path, engine=Boom(), capture=lambda: object())
    assert not r["match"] and "error" in r["reason"]


def test_verify_attempt_limit_blocks(tmp_path):
    face.save_embedding("glasses", [1.0, 0.0], home=tmp_path)
    lim = face.AttemptLimiter(home=tmp_path)
    for _ in range(3):
        lim.record(False)
    r = face.verify(home=tmp_path, engine=FakeEngine([1.0, 0.0]),
                    capture=lambda: object())
    assert not r["match"] and ("cooldown" in r["reason"] or "attempt limit" in r["reason"])


def test_pam_enable_disable_roundtrip(tmp_path):
    pam = tmp_path / "pam.d"
    pam.mkdir()
    (pam / "cinnamon-screensaver").write_text(
        "auth required pam_env.so\nauth required pam_unix.so nullok\n")
    (pam / "lightdm").write_text("auth requisite pam_unix.so\n")
    # Dry run changes nothing.
    pam_install.enable(pam, dry_run=True)
    assert pam_install.MARKER not in (pam / "lightdm").read_text()
    pam_install.enable(pam)
    for svc in ("cinnamon-screensaver", "lightdm"):
        text = (pam / svc).read_text()
        assert pam_install.MARKER in text
        # Face line is BEFORE pam_unix and password auth is preserved.
        assert text.index(pam_install.MARKER) < text.index("pam_unix")
        assert (pam / f"{svc}.luma-backup").exists()
    # Idempotent.
    pam_install.enable(pam)
    assert (pam / "lightdm").read_text().count(pam_install.MARKER) == 1
    pam_install.disable(pam)
    assert pam_install.MARKER not in (pam / "lightdm").read_text()
    assert "pam_unix" in (pam / "lightdm").read_text()


def test_enroll_from_image_import(tmp_path):
    # Synthetic photo: fake reader + fake engine (no OpenCV needed).
    img = tmp_path / "me.jpg"
    img.write_bytes(b"not really a jpeg")
    emb = face.enroll_from_image(
        "glasses", img, engine=FakeEngine([0.3, 0.4]),
        home=tmp_path, imread=lambda _p: object())
    assert emb == [0.3, 0.4]
    assert face.enrolled_slots(tmp_path) == ["glasses"]
    # Unreadable file -> clear error, nothing enrolled.
    try:
        face.enroll_from_image("no_glasses", tmp_path / "missing.png",
                               engine=FakeEngine([1.0]), home=tmp_path,
                               imread=lambda _p: None)
        raise AssertionError("should have raised")
    except ValueError as exc:
        assert "could not read" in str(exc)
    # No face in photo -> clear error.
    class NoFace:
        def embed(self, frame):
            return None, None
    try:
        face.enroll_from_image("no_glasses", img, engine=NoFace(),
                               home=tmp_path, imread=lambda _p: object())
        raise AssertionError("should have raised")
    except ValueError as exc:
        assert "no face found" in str(exc)
    assert face.enrolled_slots(tmp_path) == ["glasses"]


def test_enroll_from_frames_retries_and_progress(tmp_path):
    calls = {"n": 0}

    class ThirdTime:
        def embed(self, frame):
            calls["n"] += 1
            return ([1.0, 0.0], [0] * 14) if calls["n"] >= 3 else (None, None)

    seen = []
    emb = face.enroll_from_frames(
        "no_glasses", [object(), None, object(), object()],
        engine=ThirdTime(), home=tmp_path, on_progress=seen.append)
    assert emb == [1.0, 0.0] and seen == [1, 2, 3]
    assert face.enrolled_slots(tmp_path) == ["no_glasses"]
    # No face in any frame -> clear error mentioning frame count.
    class NoFace:
        def embed(self, frame):
            return None, None
    try:
        face.enroll_from_frames("glasses", [object()] * 5,
                                engine=NoFace(), home=tmp_path)
        raise AssertionError("should have raised")
    except ValueError as exc:
        assert "no face found in 5" in str(exc)


def test_pam_is_enabled_reflects_marker(tmp_path):
    pam = tmp_path / "pam.d"
    pam.mkdir()
    (pam / "lightdm").write_text("auth requisite pam_unix.so\n")
    assert pam_install.is_enabled(pam) is False
    pam_install.enable(pam)
    assert pam_install.is_enabled(pam) is True
    pam_install.disable(pam)
    assert pam_install.is_enabled(pam) is False
    # No services at all -> False, enable reports nothing changed.
    empty = tmp_path / "empty"
    empty.mkdir()
    assert pam_install.is_enabled(empty) is False
    assert "Nothing changed" in pam_install.enable(empty)[0]


def test_controller_borrow_camera_pauses_and_resumes():
    from luma.controller import Controller
    from luma.settings import Settings

    c = Controller(Settings())
    c.state["enabled"] = True

    class FakeCam:
        index = 0
        closed = False

        def close(self):
            self.closed = True

    c.camera = FakeCam()
    with c.borrow_camera():
        assert c._camera_paused is True
        assert c.camera.closed is True
        assert c.state["camera_active"] is False
        # Tick while paused must not reopen/sample the camera.
        c._tick(0.25)
        assert c.camera.closed is True
    assert c._camera_paused is False
    # Resume even when the borrower raises.
    try:
        with c.borrow_camera():
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert c._camera_paused is False


def test_self_test_failure_is_clear_not_silent(tmp_path):
    # Regression: int8 SFace loaded on OpenCV 4.6 but feature() exploded
    # mid-enrollment (getLayerData id=-1). Self-test must surface clearly.
    class BrokenEngine(FakeEngine):
        def self_test(self):
            raise RuntimeError("face models cannot run on this system's "
                               "OpenCV 4.6.0 (getLayerData)")
    img = tmp_path / "me.jpg"
    img.write_bytes(b"x")
    try:
        face.enroll_from_image("glasses", img, engine=BrokenEngine([1.0]),
                               home=tmp_path, imread=lambda _p: object())
        raise AssertionError("should have raised")
    except ValueError as exc:
        assert "cannot run" in str(exc)
    assert face.enrolled_slots(tmp_path) == []
    # Test-recognition path: fails through, never grants, clear reason.
    face.save_embedding("glasses", [1.0, 0.0], home=tmp_path)
    r = face.verify(home=tmp_path, engine=BrokenEngine([1.0, 0.0]),
                    capture=lambda: object(), record_attempt=False,
                    run_self_test=True)
    assert not r["match"] and "cannot run" in r["reason"]


def test_detector_file_matches_opencv_era():
    assert face.detector_file("4.6.0") == "face_detection_yunet_2022mar.onnx"
    assert face.detector_file("4.7.0") == "face_detection_yunet_2022mar.onnx"
    assert face.detector_file("4.8.1") == "face_detection_yunet_2023mar.onnx"
    assert face.detector_file("5.1.0") == "face_detection_yunet_2023mar.onnx"
    assert face.detector_file("weird") == "face_detection_yunet_2022mar.onnx"


# -- v1.0.3: PAM placement (the "enrolls but never unlocks" bug) -------------
MINT_LIGHTDM = """#%PAM-1.0
auth\trequisite\t\t\tpam_nologin.so
auth\trequired\t\t\tpam_env.so readenv=1
auth\trequired\t\t\tpam_env.so readenv=1 envfile=/etc/default/locale
auth\tsufficient\t\t\tpam_succeed_if.so user ingroup nopasswdlogin
@include common-auth
auth\trequired\t\t\tpam_permit.so
auth\toptional\t\t\tpam_cap.so
account\trequired\t\t\tpam_unix.so
@include common-account
password\t@include common-password
session\trequired\t\t\tpam_limits.so
@include common-session
"""
MINT_SCREENSAVER = """#%PAM-1.0
auth\trequired\t\t\tpam_env.so
@include common-auth
auth\trequired\t\t\tpam_permit.so
@include common-account
@include common-session
"""


def test_pam_inserted_before_common_auth_on_mint_layout(tmp_path):
    # Regression: Mint service files have no pam_unix (it's in
    # common-auth); v1.0.2 appended the line at EOF, after password
    # auth, where it could never unlock.
    pam = tmp_path / "pam.d"
    pam.mkdir()
    (pam / "lightdm").write_text(MINT_LIGHTDM)
    (pam / "cinnamon-screensaver").write_text(MINT_SCREENSAVER)
    pam_install.enable(pam)
    for svc in ("lightdm", "cinnamon-screensaver"):
        lines = (pam / svc).read_text().splitlines()
        assert pam_install.placement_ok(lines)
        marker = next(i for i, ln in enumerate(lines)
                      if pam_install.MARKER in ln)
        include = next(i for i, ln in enumerate(lines)
                       if "common-auth" in ln)
        assert marker < include
    assert pam_install.misplaced(pam) is False
    # Idempotent, single line.
    pam_install.enable(pam)
    assert (pam / "lightdm").read_text().count(pam_install.MARKER) == 1


def test_pam_misplaced_line_is_moved_and_backup_preserved(tmp_path):
    pam = tmp_path / "pam.d"
    pam.mkdir()
    # Exactly what v1.0.2 produced: marker appended at end of file.
    (pam / "lightdm").write_text(MINT_LIGHTDM + pam_install.LINE + "\n")
    (pam / "cinnamon-screensaver").write_text(MINT_SCREENSAVER)
    (pam / "lightdm.luma-backup").write_text("ORIGINAL PRE-LUMA\n")
    assert pam_install.misplaced(pam) is True
    assert "MISPLACED" in pam_install.status(pam)[1]
    actions = pam_install.enable(pam)
    assert any("moved face-unlock line" in a for a in actions)
    lines = (pam / "lightdm").read_text().splitlines()
    assert pam_install.placement_ok(lines)
    assert (pam / "lightdm").read_text().count(pam_install.MARKER) == 1
    # First (pre-Luma) backup must not be overwritten by the repair.
    assert (pam / "lightdm.luma-backup").read_text() == "ORIGINAL PRE-LUMA\n"
    assert pam_install.misplaced(pam) is False


def test_verify_logs_attempt_with_score_and_reason(tmp_path):
    face.save_embedding("glasses", [1.0, 0.0], home=tmp_path)
    r = face.verify(home=tmp_path, engine=FakeEngine([0.0, 1.0]),
                    capture=lambda: object(), timeout=0.6, source="pam")
    assert not r["match"]
    assert "best score" in r["reason"] and "threshold" in r["reason"]
    assert r["faces"] > 0 and r["frames"] > 0
    log = face.log_path(tmp_path)
    assert log.exists()
    assert stat.S_IMODE(os.stat(log).st_mode) == 0o600
    line = face.recent_log(tmp_path)[-1]
    assert "source=pam" in line and "match=False" in line
    assert f"threshold={face.MATCH_THRESHOLD}" in line


def test_verify_no_face_reason_and_cooldown_reset(tmp_path):
    face.save_embedding("glasses", [1.0, 0.0], home=tmp_path)

    class NoFace:
        def embed(self, frame):
            return None, None
    r = face.verify(home=tmp_path, engine=NoFace(),
                    capture=lambda: object(), timeout=0.4, source="test")
    assert "no face seen" in r["reason"]
    # Cooldown from burned attempts can be reset (UI button path).
    lim = face.AttemptLimiter(home=tmp_path)
    for _ in range(3):
        lim.record(False)
    ok, why = lim.check()
    assert not ok and "cooldown" in why and "left" in why
    face.clear_attempts(tmp_path)
    assert face.AttemptLimiter(home=tmp_path).check()[0]


def test_face_verify_resolve_user_home_from_passwd_not_env(tmp_path, monkeypatch):
    from luma import face_verify
    import pwd as pwd_mod
    me = pwd_mod.getpwuid(os.getuid())
    # $HOME pointing at /root (typical under PAM) must be ignored.
    user, home, action = face_verify.resolve_user(
        environ={"PAM_USER": me.pw_name, "HOME": "/root"},
        euid=os.getuid())
    assert user == me.pw_name
    assert str(home) == me.pw_dir and action == "ok"
    # Root with PAM_USER set -> drop privileges to that user.
    _u, _h, action = face_verify.resolve_user(
        environ={"PAM_USER": me.pw_name}, euid=0)
    assert action == ("ok" if os.getuid() == 0 else "drop")
    assert face_verify.ALARM_SECONDS >= face.ATTEMPT_TIMEOUT + 5


def test_controller_lock_pause_releases_camera():
    from luma.controller import Controller
    from luma.settings import Settings

    c = Controller(Settings())
    c.state["enabled"] = True

    class FakeCam:
        index = 0
        closed = False

        def close(self):
            self.closed = True

    c.camera = FakeCam()
    c.set_lock_paused(True)
    assert c._lock_paused is True and c.camera.closed is True
    c._tick(0.25)  # must not reopen/sample while locked
    assert c.camera.closed is True
    c.set_lock_paused(False)
    assert c._lock_paused is False


def test_autostart_has_no_delay(tmp_path, monkeypatch):
    from luma import autostart
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    autostart.set_autostart(True)
    text = autostart.autostart_path().read_text()
    assert "Delay" not in text
    assert "--minimized" in text
