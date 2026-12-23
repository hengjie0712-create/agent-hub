#!/bin/sh
# One-command network & Clash Verge health checker for Antigravity / AI agents.
set -eu

CLASH_DIR="$HOME/Library/Application Support/io.github.clash-verge-rev.clash-verge-rev"
PROXY="http://127.0.0.1:7897"

echo "=== 1. Interface & Gateway ==="
IFACE="$(route -n get default 2>/dev/null | awk '/interface:/{print $2}')"
GW="$(route -n get default 2>/dev/null | awk '/gateway:/{print $2}')"
echo "interface=${IFACE:-unknown} gateway=${GW:-unknown}"
if [ -n "$GW" ]; then
  ping -c 5 -i 0.2 -W 1000 "$GW" 2>&1 | tail -n 2 || true
fi

echo "=== 2. Clash Config Sanity ==="
if [ -f "$CLASH_DIR/clash-verge.yaml" ]; then
  python3 - "$CLASH_DIR/clash-verge.yaml" <<'PY'
import re, sys
txt = open(sys.argv[1], "r", encoding="utf-8", errors="ignore").read()
md = re.search(r"^dns:\s*\n(.*?)(?=^\S|\Z)", txt, re.M | re.S)
dns = md.group(1) if md else ""
loop = "udp://127.0.0.1:7874" in dns
ai_fb = "🛡️ AI-稳健容灾" in txt
auto_fb = "🚀 节点-自动容灾" in txt
ipv6_off = bool(re.search(r"(?m)^ipv6:\s*false\s*$", txt))
print(f"dns_self_loop={loop} ai_fallback={ai_fb} auto_fallback={auto_fb} ipv6_false={ipv6_off}")
if loop:
    sys.exit(1)
PY
fi

echo "=== 3. Domestic Direct & Proxy Endpoints ==="
curl -sS -o /dev/null --noproxy '*' --max-time 5 \
  -w "direct  open.bigmodel.cn: code=%{http_code} total=%{time_total}s err=%{errormsg}\n" \
  "https://open.bigmodel.cn/" 2>&1 || true
curl -sS -o /dev/null -x "$PROXY" --max-time 6 \
  -w "proxy   open.bigmodel.cn (rule->DIRECT): code=%{http_code} total=%{time_total}s err=%{errormsg}\n" \
  "https://open.bigmodel.cn/" 2>&1 || true
curl -sS -o /dev/null -x "$PROXY" --max-time 6 \
  -w "proxy   google/generate_204: code=%{http_code} tls=%{time_appconnect}s total=%{time_total}s err=%{errormsg}\n" \
  "https://www.google.com/generate_204" 2>&1 || true
curl -sS -o /dev/null -x "$PROXY" --max-time 6 \
  -w "proxy   api.openai.com: code=%{http_code} tls=%{time_appconnect}s total=%{time_total}s err=%{errormsg}\n" \
  "https://api.openai.com/" 2>&1 || true

echo "=== 4. 5-way Concurrent Antigravity Cloud Code Probe ==="
TMPDIR_P="$(mktemp -d)"
trap 'rm -rf "$TMPDIR_P"' EXIT
for i in 1 2 3 4 5; do
  (
    curl -sS -o /dev/null -x "$PROXY" --max-time 8 \
      -w "slot $i: code=%{http_code} http=%{http_version} tls=%{time_appconnect}s total=%{time_total}s err=%{errormsg}\n" \
      "https://daily-cloudcode-pa.googleapis.com/" > "$TMPDIR_P/$i" 2>&1 || true
  ) &
done
wait
cat "$TMPDIR_P"/* | sort
