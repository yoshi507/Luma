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
    assert not ok and why in ("attempt limit reached", "cooldown")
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
    assert not r["match"] and r["reason"] == "not enrolled"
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
    assert not r["match"] and r["reason"] in ("cooldown", "attempt limit reached")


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
