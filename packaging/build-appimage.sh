#!/bin/sh
# Best-effort AppImage: bundles Luma + OpenCV/numpy wheels + face models.
# GTK4/Libadwaita/PyGObject come from the host (they are tied to the
# system Python/GTK stack and cannot be reliably bundled); AppRun checks
# and explains if they are missing. The .deb is the primary Mint package.
set -eux
cd "$(dirname "$0")/.."
VERSION="${1:-1.0.7}"
sh packaging/fetch-models.sh
APPDIR="dist/Luma.AppDir"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/lib" "$APPDIR/usr/share/luma/models" \
  "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/scalable/apps"
cp -r luma "$APPDIR/usr/lib/"
find "$APPDIR/usr/lib" -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true
cp models/*.onnx "$APPDIR/usr/share/luma/models/"
cp data/luma.desktop "$APPDIR/usr/share/applications/"
cp data/luma.desktop "$APPDIR/luma.desktop"
cp data/luma.svg "$APPDIR/usr/share/icons/hicolor/scalable/apps/luma.svg"
cp data/luma.svg "$APPDIR/luma.svg"
# Bundle OpenCV + numpy wheels for the host python3 (best effort).
python3 -m pip install --quiet --target "$APPDIR/usr/lib/python-packages" \
  opencv-python-headless numpy 2>/dev/null || \
  echo "WARNING: could not bundle OpenCV wheels; host python3-opencv will be used"
cat > "$APPDIR/AppRun" <<'EOS'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
export PYTHONPATH="$HERE/usr/lib:$HERE/usr/lib/python-packages${PYTHONPATH:+:$PYTHONPATH}"
export LUMA_MODEL_DIR="$HERE/usr/share/luma/models"
if ! python3 -c "import gi; gi.require_version('Gtk','4.0'); gi.require_version('Adw','1')" 2>/dev/null; then
  echo "Luma needs GTK4 + Libadwaita + PyGObject from your distro, e.g.:" >&2
  echo "  sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1" >&2
  echo "(The .deb package installs these automatically on Mint/Ubuntu.)" >&2
  # Diagnostics still work without GTK:
  if [ "$1" = "--check" ] || [ "$1" = "--version" ] || [ "$1" = "--daemon" ]; then
    exec python3 -m luma "$@"
  fi
  exit 1
fi
exec python3 -m luma "$@"
EOS
chmod +x "$APPDIR/AppRun"
mkdir -p dist
chmod -R a+rX "$APPDIR"
chmod +x "$APPDIR/AppRun"
# Native architecture (x86_64 or aarch64/ARM64). The bundled
# OpenCV/numpy wheels above are also fetched for this architecture.
APPIMAGE_ARCH="$(uname -m)"
case "$APPIMAGE_ARCH" in
  x86_64|aarch64) ;;
  *) echo "unsupported architecture: $APPIMAGE_ARCH" >&2; exit 1 ;;
esac
if command -v appimagetool >/dev/null 2>&1; then
  ARCH="$APPIMAGE_ARCH" appimagetool "$APPDIR" "dist/Luma-${VERSION}-${APPIMAGE_ARCH}.AppImage"
else
  curl -fL --retry 3 -o /tmp/appimagetool \
    "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-${APPIMAGE_ARCH}.AppImage"
  chmod +x /tmp/appimagetool
  ARCH="$APPIMAGE_ARCH" /tmp/appimagetool --appimage-extract-and-run \
    "$APPDIR" "dist/Luma-${VERSION}-${APPIMAGE_ARCH}.AppImage"
fi
chmod +x "dist/Luma-${VERSION}-${APPIMAGE_ARCH}.AppImage"
ls -lh dist/*.AppImage
