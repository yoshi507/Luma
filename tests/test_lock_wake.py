"""v1.0.5 regression: hands-off Cinnamon lock never started PAM.

The unlock widget is hidden until wake activity, so the pam_exec face
helper never ran. Luma now calls SimulateUserActivity once per lock
episode (debounced, logged, no password stored/typed). These tests pin
the episode gate and the LightDM video-group diagnostic.
"""
import collections
import os
import stat

from luma import pam_install
from luma.lock_wake import WAKE_DELAY_MS, WAKE_METHOD, WAKE_TARGETS, LockEpisodeGate


def test_wake_delay_and_cinnamon_target_first():
    assert WAKE_DELAY_MS == 1200
    assert WAKE_METHOD == "SimulateUserActivity"
    assert WAKE_TARGETS[0] == ("org.cinnamon.ScreenSaver",
                               "/org/cinnamon/ScreenSaver",
                               "org.cinnamon.ScreenSaver")


def test_gate_schedules_once_per_lock_episode_despite_duplicates():
    gate = LockEpisodeGate()
    assert gate.active_changed(True) == "schedule"
    # Same lock reported by the other interfaces: no extra wakes.
    assert gate.active_changed(True) is None
    assert gate.active_changed(True) is None
    assert gate.wake_fired() is True
    # Fired wake never refires within the same episode.
    assert gate.wake_fired() is False
    assert gate.active_changed(True) is None


def test_gate_unlock_before_fire_cancels_and_next_lock_reschedules():
    gate = LockEpisodeGate()
    assert gate.active_changed(True) == "schedule"
    assert gate.active_changed(False) == "cancel"
    assert gate.wake_fired() is False
    # Duplicate unlock signals are ignored.
    assert gate.active_changed(False) is None
    # A later lock is a new episode and may wake again.
    assert gate.active_changed(True) == "schedule"
    assert gate.wake_fired() is True
    assert gate.active_changed(False) is None  # nothing pending to cancel
    assert gate.active_changed(True) == "schedule"


def test_gate_skipped_wake_consumes_episode():
    gate = LockEpisodeGate()
    assert gate.active_changed(True) == "schedule"
    gate.wake_skipped()  # e.g. face unlock disabled / not enrolled
    assert gate.wake_fired() is False
    assert gate.active_changed(True) is None
    assert gate.active_changed(False) is None
    assert gate.active_changed(True) == "schedule"


# -- LightDM video-group diagnostic ---------------------------------------
Pw = collections.namedtuple("Pw", "pw_name pw_gid")
Gr = collections.namedtuple("Gr", "gr_name gr_gid gr_mem")


def _diag(tmp_path, groups, mode=0o660):
    dev = tmp_path / "video0"
    dev.write_bytes(b"")
    os.chmod(dev, mode)
    return pam_install.lightdm_camera_diagnostic(
        device_paths=[str(dev)],
        getpwnam=lambda name: Pw(name, 999),
        getgrall=lambda: groups)


def test_lightdm_in_video_group_is_ok(tmp_path):
    lines = _diag(tmp_path, [Gr("video", 44, ["lightdm"])])
    assert "is in 'video' group" in lines[0]
    assert "WARNING" not in lines[0]
    # Primary group counts too.
    lines = _diag(tmp_path, [Gr("video", 999, [])])
    assert "is in 'video' group" in lines[0]


def test_lightdm_not_in_video_group_warns_with_optional_fix(tmp_path):
    lines = _diag(tmp_path, [Gr("video", 44, ["oliver"]),
                             Gr("lightdm", 999, [])])
    text = "\n".join(lines)
    assert "WARNING" in text
    assert "sudo usermod -aG video lightdm" in text
    assert "never changes group membership automatically" in text


def test_lightdm_world_rw_device_softens_warning(tmp_path):
    lines = _diag(tmp_path, [Gr("video", 44, [])], mode=0o666)
    assert "world" in lines[0] and "WARNING" not in lines[0]


def test_lightdm_missing_user_is_reported_not_raised():
    def missing(name):
        raise KeyError(name)

    lines = pam_install.lightdm_camera_diagnostic(
        device_paths=[], getpwnam=missing, getgrall=lambda: [])
    assert "not found" in lines[0]


def test_status_appends_lightdm_diagnostic_after_service_lines(tmp_path):
    pam = tmp_path / "pam.d"
    pam.mkdir()
    (pam / "lightdm").write_text("#%PAM-1.0\n@include common-auth\n")
    (pam / "cinnamon-screensaver").write_text("#%PAM-1.0\n@include common-auth\n")
    lines = pam_install.status(pam)
    assert lines[0].startswith("cinnamon-screensaver:")
    assert lines[1].startswith("lightdm:")
    assert any(line.startswith("lightdm camera:") for line in lines[2:])


def test_no_password_storage_or_typing_in_wake_path():
    # Guard the design rule: the wake path must never grow password
    # handling. (Words in comments explaining the rule are fine; the
    # forbidden thing is code that stores/types a password.)
    import pathlib

    src = pathlib.Path(pam_install.__file__).with_name("lock_wake.py").read_text()
    code = "\n".join(ln for ln in src.splitlines()
                     if not ln.strip().startswith("#"))
    for forbidden in ("xdotool", "uinput", "type_password", "stored_password"):
        assert forbidden not in code
    assert stat.S_IMODE  # keep stat import honest if trimmed later
