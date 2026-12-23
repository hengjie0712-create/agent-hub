#!/bin/sh
# One-command public installer for Agent Hub v0.7 (macOS).
# Builds & installs /Applications/AgentHub.app, writes ~/.local/bin/agenthub,
# syncs the Antigravity plugin, and runs `agenthub doctor`.
set -eu
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

INSTALL_APP="${AGENTHUB_INSTALL_DIR:-/Applications}/AgentHub.app"
LAUNCHER_DIR="${HOME}/.local/bin"
LAUNCHER="${LAUNCHER_DIR}/agenthub"

echo "[1/4] Building and installing Agent Hub app bundle..."
AGENTHUB_INSTALL_BACKGROUND="${AGENTHUB_INSTALL_BACKGROUND:-1}" ./build.sh --install

echo "[2/4] Writing dynamic CLI launcher -> ${LAUNCHER}..."
mkdir -p "$LAUNCHER_DIR"
cat > "$LAUNCHER" <<'EOF'
#!/bin/sh
set -eu
HUB_HOME="${AGENTHUB_HOME:-${AGENTHUB_INSTALL_DIR:-/Applications}/AgentHub.app/Contents/Resources}"
if [ ! -d "$HUB_HOME/hub" ]; then
  HUB_HOME="${AGENTHUB_HOME:-$HOME/.agenthub}"
fi

# Prefer AGENTHUB_PYTHON, then newest uv-managed Python 3.x, then Homebrew/system python3.
PYTHON=""
if [ -n "${AGENTHUB_PYTHON:-}" ] && [ -x "$AGENTHUB_PYTHON" ]; then
  PYTHON="$AGENTHUB_PYTHON"
fi
if [ -z "$PYTHON" ] && [ -d "$HOME/.local/share/uv/python" ]; then
  for dir in $(ls -1r "$HOME/.local/share/uv/python" 2>/dev/null | grep '^cpython-3\.'); do
    cand="$(ls -1r "$HOME/.local/share/uv/python/$dir/bin"/python3* 2>/dev/null | grep -v -- '-config$' | head -n 1 || true)"
    if [ -n "$cand" ] && [ -x "$cand" ]; then
      PYTHON="$cand"
      break
    fi
  done
fi
if [ -z "$PYTHON" ]; then
  for cand in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
    if [ -x "$cand" ]; then
      PYTHON="$cand"
      break
    fi
  done
fi
if [ -z "$PYTHON" ]; then
  echo "agenthub: python3 not found" >&2
  exit 1
fi

if [ -n "${PYTHONPATH:-}" ]; then
  export PYTHONPATH="$HUB_HOME:$PYTHONPATH"
else
  export PYTHONPATH="$HUB_HOME"
fi
export AGENTHUB_BIN="${AGENTHUB_BIN:-${AGENTHUB_INSTALL_DIR:-/Applications}/AgentHub.app/Contents/MacOS/AgentHub}"
exec "$PYTHON" -m hub "$@"
EOF
chmod 0755 "$LAUNCHER"

echo "[3/4] Installing Antigravity plugin..."
if [ -x "$ROOT/scripts/install-plugin.sh" ]; then
  "$ROOT/scripts/install-plugin.sh"
else
  echo "warning: scripts/install-plugin.sh not found or not executable" >&2
fi

echo "[4/4] Running onboarding diagnostics..."
"$LAUNCHER" doctor || true

echo ""
echo "Agent Hub v0.7 installed:"
echo "  App:      $INSTALL_APP"
echo "  CLI:      $LAUNCHER"
echo "  Tip:      Ensure $LAUNCHER_DIR is on your PATH, then run 'agenthub doctor'."
