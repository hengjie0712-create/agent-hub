#!/bin/sh
# Builds a Universal Binary (arm64 + x86_64) DMG for Agent Hub.
# Optional Developer ID signing & notarization:
#   AGENTHUB_SIGN_IDENTITY="Developer ID Application: ..." \
#   AGENTHUB_NOTARY_PROFILE="notarytool-profile" \
#   ./packaging/build-dmg.sh
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PLIST="packaging/Info.plist"
VERSION="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$PLIST" 2>/dev/null || echo '0.8.0')"
SIGN_ID="${AGENTHUB_SIGN_IDENTITY:--}"
NOTARY_PROFILE="${AGENTHUB_NOTARY_PROFILE:-}"

ICON_SRC="packaging/make-icon.swift"
ICON_OUT="packaging/AppIcon.icns"
if [ -f "$ICON_SRC" ] && { [ ! -f "$ICON_OUT" ] || [ "$ICON_SRC" -nt "$ICON_OUT" ]; }; then
  ICON_TMP="$(mktemp -d "${TMPDIR:-/tmp}/agenthub-icon.XXXXXX")"
  swift "$ICON_SRC" "$ICON_TMP/AppIcon.iconset"
  iconutil -c icns "$ICON_TMP/AppIcon.iconset" -o "$ICON_OUT"
  rm -rf "$ICON_TMP"
fi

if [ -f "scripts/generate-provider-registry.py" ]; then
  python3 scripts/generate-provider-registry.py
fi

WORK_TMP="$(mktemp -d "${TMPDIR:-/tmp}/agenthub-dmg.XXXXXX")"
trap 'rm -rf "$WORK_TMP"' EXIT
BUILD_DIR="$WORK_TMP/swift-build"
STAGE_DIR="$WORK_TMP/stage"
APP_BUNDLE="$STAGE_DIR/AgentHub.app"
DMG_ROOT="$WORK_TMP/dmg-root"
mkdir -p "$STAGE_DIR" "$DMG_ROOT" dist

echo "[1/4] Building Universal Binary (arm64 + x86_64) for v${VERSION}..."
swift build -c release --arch arm64 --arch x86_64 --scratch-path "$BUILD_DIR"

BIN_DIR="$(swift build -c release --arch arm64 --arch x86_64 --scratch-path "$BUILD_DIR" --show-bin-path 2>/dev/null | tail -n 1 || true)"
BINARY=""
if [ -n "$BIN_DIR" ] && [ -x "$BIN_DIR/AgentHub" ]; then
  BINARY="$BIN_DIR/AgentHub"
elif [ -x "$BUILD_DIR/release/AgentHub" ]; then
  BINARY="$BUILD_DIR/release/AgentHub"
else
  BINARY="$(find "$BUILD_DIR" -type f \( -path '*Products/Release/AgentHub' -o -path '*/release/AgentHub' \) -perm -111 | head -n 1)"
fi
if [ -z "$BINARY" ]; then
  echo "error: built Universal AgentHub binary not found under $BUILD_DIR" >&2
  exit 1
fi
ARCH_INFO="$(lipo -info "$BINARY")"
echo "  Binary: $ARCH_INFO"
case "$ARCH_INFO" in
  *arm64*x86_64*|*x86_64*arm64*) ;;
  *)
    echo "error: expected universal binary (arm64 + x86_64), got: $ARCH_INFO" >&2
    exit 1
    ;;
esac

echo "[2/4] Assembling and signing AgentHub.app..."
mkdir -p "$APP_BUNDLE/Contents/MacOS" "$APP_BUNDLE/Contents/Resources"
cp "$BINARY" "$APP_BUNDLE/Contents/MacOS/AgentHub"
cp "$PLIST" "$APP_BUNDLE/Contents/Info.plist"
if [ -f "$ICON_OUT" ]; then
  cp "$ICON_OUT" "$APP_BUNDLE/Contents/Resources/AppIcon.icns"
fi
if [ -f "packaging/pet-nest.png" ]; then
  cp "packaging/pet-nest.png" "$APP_BUNDLE/Contents/Resources/pet-nest.png"
fi
if [ -d hub ]; then
  cp -R hub "$APP_BUNDLE/Contents/Resources/hub"
  find "$APP_BUNDLE/Contents/Resources/hub" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true
  find "$APP_BUNDLE/Contents/Resources/hub" -name "*.pyc" -delete 2>/dev/null || true
fi
if [ -d providers ]; then
  cp -R providers "$APP_BUNDLE/Contents/Resources/providers"
fi
if [ -f VERSION ]; then
  cp VERSION "$APP_BUNDLE/Contents/Resources/VERSION"
fi
if [ -n "${AGENTHUB_BUNDLE_PYTHON_DIR:-}" ] && [ -x "${AGENTHUB_BUNDLE_PYTHON_DIR}/bin/python3" ]; then
  rm -rf "$APP_BUNDLE/Contents/Resources/python"
  cp -R "${AGENTHUB_BUNDLE_PYTHON_DIR}" "$APP_BUNDLE/Contents/Resources/python"
fi
printf 'APPL????' > "$APP_BUNDLE/Contents/PkgInfo"

case "$SIGN_ID" in
  "-")
    codesign --force --sign - "$APP_BUNDLE"
    ;;
  "Developer ID Application:"*)
    codesign --force --deep --options runtime --timestamp --sign "$SIGN_ID" "$APP_BUNDLE"
    ;;
  *)
    codesign --force --deep --sign "$SIGN_ID" "$APP_BUNDLE"
    ;;
esac

echo "[3/4] Staging DMG contents..."
cp -R "$APP_BUNDLE" "$DMG_ROOT/AgentHub.app"
ln -s /Applications "$DMG_ROOT/Applications"
cat > "$DMG_ROOT/INSTALL-README.txt" <<EOF
Agent Hub v${VERSION} (Universal Binary: Apple Silicon arm64 + Intel x86_64)
==========================================================================

1. Drag AgentHub.app into the Applications folder.
2. First launch on ad-hoc signed builds (if macOS Gatekeeper blocks opening):
     xattr -cr /Applications/AgentHub.app
3. Optional CLI & Antigravity plugin setup (requires repo checkout):
     ./install.sh

Requirements:
- macOS 14.0 (Sonoma) or later
- Python 3.9+ (stdlib only; no pip packages required)

Project & Documentation:
  https://github.com/hengjie0712-create/agent-hub
EOF

DMG_OUT="dist/AgentHub-${VERSION}-universal.dmg"
SHA_OUT="${DMG_OUT}.sha256"
rm -f "$DMG_OUT" "$SHA_OUT"

echo "[4/4] Creating ${DMG_OUT}..."
hdiutil create -volname "Agent Hub ${VERSION}" -srcfolder "$DMG_ROOT" -ov -format UDZO "$DMG_OUT" >/dev/null

if [ -n "$NOTARY_PROFILE" ] && [ "$SIGN_ID" != "-" ]; then
  echo "  Submitting for notarization (profile: ${NOTARY_PROFILE})..."
  xcrun notarytool submit "$DMG_OUT" --keychain-profile "$NOTARY_PROFILE" --wait
  xcrun stapler staple "$DMG_OUT"
fi

SHA256="$(shasum -a 256 "$DMG_OUT" | awk '{print $1}')"
DMG_BYTES="$(stat -f%z "$DMG_OUT" 2>/dev/null || wc -c < "$DMG_OUT" | tr -d ' ')"
echo "${SHA256}  $(basename "$DMG_OUT")" > "$SHA_OUT"

# Emit Sparkle-ready appcast item snippet for automated release publishing.
APPCAST_SNIPPET="dist/appcast-snippet.xml"
BUILD_NUM="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$PLIST" 2>/dev/null || echo '1')"
PUB_DATE="$(LC_ALL=C date -u '+%a, %d %b %Y %H:%M:%S +0000')"
cat > "$APPCAST_SNIPPET" <<APPCAST_EOF
<item>
  <title>Agent Hub v${VERSION}</title>
  <pubDate>${PUB_DATE}</pubDate>
  <sparkle:version>${BUILD_NUM}</sparkle:version>
  <sparkle:shortVersionString>${VERSION}</sparkle:shortVersionString>
  <sparkle:minimumSystemVersion>14.0</sparkle:minimumSystemVersion>
  <enclosure url="https://github.com/hengjie0712-create/agent-hub/releases/download/v${VERSION}/$(basename "$DMG_OUT")" length="${DMG_BYTES}" type="application/octet-stream" />
  <!-- sha256: ${SHA256} -->
</item>
APPCAST_EOF
echo ""
echo "Built DMG:   $DMG_OUT ($(du -h "$DMG_OUT" | awk '{print $1}'))"
echo "SHA256:      $SHA256"
echo "Checksum:    $SHA_OUT"
echo "Appcast:     $APPCAST_SNIPPET"
if [ "$SIGN_ID" = "-" ]; then
  echo "Signing:     ad-hoc (set AGENTHUB_SIGN_IDENTITY & AGENTHUB_NOTARY_PROFILE for Developer ID notarization)"
fi
