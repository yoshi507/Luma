"""Opt-in PAM integration for Face Unlock. NEVER runs on package install.

Enabling inserts ONE line into the Cinnamon screensaver and LightDM PAM
services, before pam_unix, marked with a comment so it can be removed
cleanly:

  auth sufficient pam_exec.so seteuid quiet /usr/bin/luma-face-verify # luma-face-unlock

'sufficient' + helper design means: face match -> logged in; anything
else (no match, error, timeout, attempt limit) -> PAM simply continues
to the normal password/PIN prompt. Password auth is never removed or
blocked. Backups are kept next to each file as <file>.luma-backup.

Recovery if anything goes wrong: Ctrl+Alt+F3, log in with your password,
then:  sudo luma-pam-install disable
(or restore the .luma-backup files by hand).
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

MARKER = "# luma-face-unlock"
LINE = f"auth sufficient pam_exec.so seteuid quiet /usr/bin/luma-face-verify {MARKER}"
SERVICES = ["cinnamon-screensaver", "lightdm"]
PAM_DIR = Path("/etc/pam.d")


def _targets(pam_dir: Path) -> list[Path]:
    return [pam_dir / s for s in SERVICES if (pam_dir / s).exists()]


def enable(pam_dir: Path = PAM_DIR, dry_run: bool = False) -> list[str]:
    actions = []
    for path in _targets(pam_dir):
        text = path.read_text()
        if MARKER in text:
            actions.append(f"{path}: already enabled")
            continue
        lines = text.splitlines()
        insert_at = next(
            (i for i, ln in enumerate(lines)
             if ln.strip().startswith("auth") and "pam_unix" in ln),
            len(lines))
        new = lines[:insert_at] + [LINE] + lines[insert_at:]
        actions.append(f"{path}: insert face-unlock line before pam_unix "
                       f"(backup: {path}.luma-backup)")
        if not dry_run:
            shutil.copy2(path, f"{path}.luma-backup")
            path.write_text("\n".join(new) + "\n")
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


def status(pam_dir: Path = PAM_DIR) -> list[str]:
    out = []
    for svc in SERVICES:
        path = pam_dir / svc
        if not path.exists():
            out.append(f"{svc}: not present")
        else:
            out.append(f"{svc}: {'enabled' if MARKER in path.read_text() else 'disabled'}")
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
