#!/bin/sh
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$ROOT/antigravity-plugin"
DEST="$HOME/.gemini/config/plugins/agent-hub"

if [ ! -d "$SRC" ]; then
  echo "Plugin source directory missing: $SRC" >&2
  exit 1
fi

mkdir -p "$HOME/.gemini/config/plugins"
rm -rf "$DEST.new"
mkdir -p "$DEST.new"
tar -C "$SRC" --exclude='.DS_Store' -cf - . | tar -C "$DEST.new" -xf -
chmod 0755 "$DEST.new/bin/agenthub-mcp"
rm -rf "$DEST"
mv "$DEST.new" "$DEST"
echo "installed Antigravity plugin -> $DEST"
if pgrep -f 'hub\.mcp_server' >/dev/null 2>&1; then
  echo "note: running hub.mcp_server detected; reload Antigravity MCP or restart Antigravity to refresh updated tool schemas."
fi
