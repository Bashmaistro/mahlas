#!/bin/sh
# Build dist/Mahlas.app: the desktop window as a normal macOS app (Dock, Launchpad, Spotlight).
# Needs macOS and uv. PyInstaller is pulled for the build only; it is not a project dependency.
#
#   sh packaging/macos/build_app.sh            # build
#   sh packaging/macos/build_app.sh --install  # build and copy to ~/Applications
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
VERSION="$(uv run python -c 'import mahlas; print(mahlas.__version__)')"

[ -f packaging/macos/Mahlas.icns ] || uv run python packaging/macos/make_icon.py

# A cache of our own: a broken shared one in ~/Library breaks builds.
export PYINSTALLER_CONFIG_DIR="$ROOT/build/pyinstaller-config"
uv run --with "pyinstaller>=6.10" pyinstaller --noconfirm --clean --log-level WARN \
  --windowed --name Mahlas \
  --icon "$ROOT/packaging/macos/Mahlas.icns" \
  --osx-bundle-identifier dev.mahlas.app \
  --collect-data mahlas --collect-submodules mahlas \
  --collect-all wordfreq --collect-data langcodes \
  --distpath "$ROOT/dist" --workpath "$ROOT/build/pyinstaller" --specpath "$ROOT/build/pyinstaller" \
  "$ROOT/packaging/macos/launcher.py"

PLIST="dist/Mahlas.app/Contents/Info.plist"
plist_set() {  # key type value: set it, or add it when missing
  /usr/libexec/PlistBuddy -c "Set :$1 $3" "$PLIST" 2>/dev/null \
    || /usr/libexec/PlistBuddy -c "Add :$1 $2 $3" "$PLIST"
}
plist_set CFBundleShortVersionString string "$VERSION"
plist_set CFBundleVersion string "$VERSION"
plist_set CFBundleDisplayName string Mahlas
plist_set LSApplicationCategoryType string public.app-category.developer-tools
plist_set NSHumanReadableCopyright string "mahlas contributors, MIT"
# Ad-hoc signature over the edited bundle (local use; not notarized).
codesign --force --deep --sign - dist/Mahlas.app >/dev/null 2>&1 || true

echo "built dist/Mahlas.app ($(du -sh dist/Mahlas.app | cut -f1))"
if [ "${1:-}" = "--install" ]; then
  mkdir -p "$HOME/Applications"
  rm -rf "$HOME/Applications/Mahlas.app"
  cp -R dist/Mahlas.app "$HOME/Applications/"
  echo "installed $HOME/Applications/Mahlas.app"
fi
