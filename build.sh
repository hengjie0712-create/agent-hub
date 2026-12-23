#!/bin/sh
# Builds Agent Hub and, on request, installs or runs it.
#   ./build.sh                       build only
#   ./build.sh --install             build, replace /Applications/AgentHub.app with it, open that copy
#   ./build.sh --run <arguments…>    build, then run the bare binary with the arguments, e.g.
#                                    ./build.sh --run --selfcheck
#
# No app bundle is kept in this folder. Merely running the executable inside a bundle makes the
# system register that bundle, and Launchpad lists every registered copy: a second AgentHub.app
# under dist/ showed up next to the installed one as a second icon.
set -eu
cd "$(dirname "$0")"

INSTALL="${AGENTHUB_INSTALL_DIR:-/Applications}/AgentHub.app"
ICON_SRC="packaging/make-icon.swift"
ICON_OUT="packaging/AppIcon.icns"

# Regenerate AppIcon.icns whenever it is missing or older than make-icon.swift.
if [ -f "$ICON_SRC" ] && { [ ! -f "$ICON_OUT" ] || [ "$ICON_SRC" -nt "$ICON_OUT" ]; }; then
  ICON_TMP="$(mktemp -d "${TMPDIR:-/tmp}/agenthub-icon.XXXXXX")"
  trap 'rm -rf "$ICON_TMP"' EXIT
  swift "$ICON_SRC" "$ICON_TMP/AppIcon.iconset"
  iconutil -c icns "$ICON_TMP/AppIcon.iconset" -o "$ICON_OUT"
  rm -rf "$ICON_TMP"
  trap - EXIT
fi

if [ -f "scripts/generate-provider-registry.py" ]; then
  python3 scripts/generate-provider-registry.py
fi

BUILD_DIR="${AGENTHUB_BUILD_DIR:-${TMPDIR:-/tmp}/agenthub-swift-build}"
ARCH_FLAGS=""
if [ "${AGENTHUB_UNIVERSAL:-0}" = "1" ]; then
  ARCH_FLAGS="--arch arm64 --arch x86_64"
fi
# shellcheck disable=SC2086
swift build -c release $ARCH_FLAGS --scratch-path "$BUILD_DIR"

BINARY="$(find "$BUILD_DIR" -type f -path '*Products/Release/AgentHub' -perm -111 | head -n 1)"
if [ -z "$BINARY" ]; then
  echo "built binary not found under $BUILD_DIR" >&2
  exit 1
fi

# Packages the binary as a signed app bundle at the given path.
bundle() {
  rm -rf "$1"
  mkdir -p "$1/Contents/MacOS" "$1/Contents/Resources"
  cp "$BINARY" "$1/Contents/MacOS/AgentHub"
  cp packaging/Info.plist "$1/Contents/Info.plist"
  if [ -f "$ICON_OUT" ]; then
    cp "$ICON_OUT" "$1/Contents/Resources/AppIcon.icns"
  fi
  if [ -d hub ]; then
    cp -R hub "$1/Contents/Resources/hub"
    find "$1/Contents/Resources/hub" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true
    find "$1/Contents/Resources/hub" -name "*.pyc" -delete 2>/dev/null || true
  fi
  if [ -d providers ]; then
    cp -R providers "$1/Contents/Resources/providers"
  fi
  printf 'APPL????' > "$1/Contents/PkgInfo"
  SIGN_ID="${AGENTHUB_SIGN_IDENTITY:--}"
  if [ "$SIGN_ID" = "-" ]; then
    codesign --force --sign - "$1" 2>/dev/null
  else
    codesign --force --deep --options runtime --timestamp --sign "$SIGN_ID" "$1"
  fi
}

case "${1:-}" in
  --run)
    [ $# -gt 1 ] || { echo "usage: ./build.sh --run <arguments…>, e.g. ./build.sh --run --selfcheck" >&2; exit 2; }
    shift
    exec "$BINARY" "$@"
    ;;
  --install)
    # The bundle is assembled in a temporary folder, which is removed on the way out. The running
    # copy has to quit before its bundle is replaced; the new one is copied in beside it first, so
    # a failure leaves the installed app untouched.
    STAGE="$(mktemp -d "${TMPDIR:-/tmp}/agenthub.XXXXXX")"
    trap 'rm -rf "$STAGE"' EXIT
    bundle "$STAGE/AgentHub.app"
    pkill -x AgentHub 2>/dev/null || true
    # The hub service the app starts does not exit with it. Left alone it keeps the port, and the new
    # app finds it healthy and uses it, so the previous build's code keeps answering. (The plugin's
    # `hub.mcp_server` belongs to Antigravity and is not touched.)
    pkill -f -- '-m hub serve --host 127.0.0.1 --port 17890' 2>/dev/null || true
    n=0
    while lsof -nP -iTCP:17890 -sTCP:LISTEN >/dev/null 2>&1 && [ "$n" -lt 25 ]; do
      sleep 0.2
      n=$((n + 1))
    done
    rm -rf "$INSTALL.new"
    cp -R "$STAGE/AgentHub.app" "$INSTALL.new"
    rm -rf "$INSTALL"
    mv "$INSTALL.new" "$INSTALL"
    if [ "${AGENTHUB_INSTALL_BACKGROUND:-0}" = "1" ]; then
      open -g "$INSTALL" --args --background
    else
      open "$INSTALL"
    fi
    echo "installed $INSTALL"
    ;;
  "")
    echo "built $BINARY"
    ;;
  *)
    echo "usage: ./build.sh [--install | --run <arguments…>]" >&2
    exit 2
    ;;
esac
