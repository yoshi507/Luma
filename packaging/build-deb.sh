#!/bin/sh
set -eux
cd "$(dirname "$0")/.."
VERSION="${1:-1.0.7}"
sh packaging/fetch-models.sh
ROOT="dist/deb-root"
rm -rf "$ROOT" dist/*.deb
mkdir -p "$ROOT/DEBIAN" "$ROOT/usr/lib/luma" "$ROOT/usr/bin" \
  "$ROOT/usr/share/applications" "$ROOT/usr/share/icons/hicolor/scalable/apps" \
  "$ROOT/usr/share/luma/models" "$ROOT/lib/udev/rules.d" "$ROOT/usr/share/doc/luma"
cp -r luma "$ROOT/usr/lib/luma/"
find "$ROOT/usr/lib/luma" -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true
cp models/*.onnx "$ROOT/usr/share/luma/models/"
cp data/luma.desktop "$ROOT/usr/share/applications/"
cp data/luma.svg "$ROOT/usr/share/icons/hicolor/scalable/apps/luma.svg"
cp data/90-luma-backlight.rules "$ROOT/lib/udev/rules.d/"
cp README.md CHANGELOG.md NOTICE "$ROOT/usr/share/doc/luma/"
for name in luma luma-face-verify luma-pam-install; do :; done
cat > "$ROOT/usr/bin/luma" <<'EOS'
#!/bin/sh
exec python3 -m luma "$@"
EOS
cat > "$ROOT/usr/bin/luma-face-verify" <<'EOS'
#!/bin/sh
PYTHONPATH=/usr/lib/luma${PYTHONPATH:+:$PYTHONPATH} exec python3 -m luma.face_verify "$@"
EOS
cat > "$ROOT/usr/bin/luma-pam-install" <<'EOS'
#!/bin/sh
PYTHONPATH=/usr/lib/luma${PYTHONPATH:+:$PYTHONPATH} exec python3 -m luma.pam_install "$@"
EOS
# main launcher needs PYTHONPATH too
cat > "$ROOT/usr/bin/luma" <<'EOS'
#!/bin/sh
PYTHONPATH=/usr/lib/luma${PYTHONPATH:+:$PYTHONPATH} exec python3 -m luma "$@"
EOS
chmod +x "$ROOT/usr/bin/"*
cat > "$ROOT/DEBIAN/control" <<EOC
Package: luma
Version: $VERSION
Section: utils
Priority: optional
Architecture: all
Depends: python3 (>= 3.10), python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1, python3-opencv, python3-numpy, libpam-modules
Recommends: gir1.2-ayatanaappindicator3-0.1, policykit-1
Maintainer: Oliver (yoshi507)
Description: Webcam-powered auto brightness with optional face unlock
 Luma uses your laptop webcam as an ambient light sensor and smoothly
 adjusts display backlight. Optional face unlock (max 3 attempts, then
 password/PIN) can be enabled from the app; it is never enabled by
 installing this package.
EOC
cat > "$ROOT/DEBIAN/postinst" <<'EOS'
#!/bin/sh
set -e
# Apply backlight udev rule to existing devices.
udevadm control --reload-rules 2>/dev/null || true
# v1.0.3: repair the misplaced PAM line for users who ALREADY opted
# into face unlock (marker present). v1.0.0-1.0.2 appended it after
# password auth, where it could never unlock. Never enables PAM for
# anyone who has not already enabled it; never fails the install.
if grep -qs "luma-face-unlock" /etc/pam.d/cinnamon-screensaver /etc/pam.d/lightdm 2>/dev/null; then
  /usr/bin/luma-pam-install enable >/dev/null 2>&1 || true
  # v1.0.6: WARN ONLY about the `video` group. On lock, logind
  # revokes its session ACL on /dev/video* (root:video 0660), so
  # face unlock needs the user + lightdm in `video`. Installing a
  # package must NEVER silently change group membership: print the
  # status/fix and let the user approve it in the app or terminal.
  /usr/bin/luma-pam-install status 2>/dev/null | grep -i "camera group" || true
fi
udevadm trigger --subsystem-match=backlight 2>/dev/null || true
gtk-update-icon-cache -q /usr/share/icons/hicolor 2>/dev/null || true
exit 0
EOS
chmod +x "$ROOT/DEBIAN/postinst"
mkdir -p dist
find "$ROOT" -type d -exec chmod 755 {} +
find "$ROOT" -type f -exec chmod 644 {} +
chmod 755 "$ROOT/usr/bin/"* "$ROOT/DEBIAN/postinst"
dpkg-deb --build --root-owner-group "$ROOT" "dist/luma_${VERSION}_all.deb"
ls -lh dist/*.deb
