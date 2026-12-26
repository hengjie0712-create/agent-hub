"""Local HTTP API + SSE event stream + offline Cockpit Web UI bound to 127.0.0.1."""

from __future__ import annotations

import hmac
import json
import mimetypes
import os
import plistlib
import queue
import secrets
import subprocess
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from . import AGENT_META, AGENT_ORDER, DEFAULT_HOST, DEFAULT_PORT, VERSION, data_dir, get_agent_meta, get_agent_order, providers
from .adapters import get_agent_models_info, merge_model_spec_update, normalize_model_spec
from .companion import (
    delete_thread as delete_companion_thread,
    get_companion_config,
    get_thread as get_companion_thread,
    list_threads as list_companion_threads,
    pick_economy_target,
    send_message as send_companion_message,
    update_companion_config,
)
from .db import clear_cooldown, get_run, init_db, list_budgets, list_runs, list_worktrees, read_events_since, set_project_pinned, update_budget, update_watchdog_config
from .events import start_db_tailer, subscribe, unsubscribe
from .handoff import compress_session, enqueue_compression, launch_handoff_to_antigravity, read_handoff_bundle
from .logging_util import collect_diagnostics, export_diagnostics_file, get_logger
from .longrun import pause_run, resume_run, steer_run
from .memory import clear_all_memories, delete_memory, index_all_memories, memory_stats, search_memories
from .orchestrator import cancel_run, quick_ping, retry_missing_run, start_followup, start_run
from .proactive import act_on_insight, generate_proactive_insights, list_insights, start_proactive_scheduler
from .projects import browse_directory_osascript, discover_project_directories
from .telemetry import compute_agent_quota, compute_effective_tokens, get_models_overview, get_overview, _resolve_weights, _parse_iso_utc, _calibration_window_duration_sec
from .watchdog import link_session_parent, list_watchdog_payload, mute_session, poll_once, start_watchdog
from .worktree import discard_worktree, get_worktree_diff, merge_worktree, prune_worktrees, verify_worktree

_LOG = get_logger("server")

_WEB_DIR = Path(__file__).resolve().parent / "web"
_WEB_INDEX = _WEB_DIR / "index.html"
_WEB_ASSETS = (_WEB_DIR / "assets").resolve()
_SSE_PING_INTERVAL = 15.0
_SSE_POLL_TIMEOUT = 1.0
_ASSET_MIME = {
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml; charset=utf-8",
    ".png": "image/png",
    ".json": "application/json; charset=utf-8",
}


def _json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, ensure_ascii=False, indent=None).encode("utf-8")


def _safe_int(value: Any, default: int, minimum: int = 1, maximum: int = 500) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def _compute_quota_snapshot(agent_id: str, budget: Dict[str, Any]) -> Dict[str, Any]:
    usage: Dict[str, Any] = {}
    windows: List[Dict[str, Any]] = []
    try:
        ov = get_overview(force=False)
        for a in ov.get("agents") or []:
            if a.get("id") == agent_id:
                usage = a.get("usage") or {}
                windows = usage.get("windows") or []
                break
    except Exception:
        pass
    from . import quota_signals
    sig = quota_signals.collect_local_quota_signals(agent_id, usage=usage)
    return compute_agent_quota(agent_id, usage, windows, budget, signals=sig)


def apply_quota_calibration(agent_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Shared helper for HTTP POST /api/budgets/<id>/calibrate and MCP calibrate_quota."""
    from datetime import datetime, timezone
    from .telemetry import PLAN_QUOTA_PRESETS

    if payload.get("clear"):
        updated = update_budget(agent_id, calibration={})
        return {"ok": True, "budget": updated, "quota": _compute_quota_snapshot(agent_id, updated)}

    cur_budget = (list_budgets().get(agent_id) or {})
    usage: Dict[str, Any] = {}
    try:
        ov = get_overview(force=False)
        for a in ov.get("agents") or []:
            if a.get("id") == agent_id:
                usage = a.get("usage") or {}
                break
    except Exception:
        pass

    presets_map = providers.get_quota_presets_map()
    presets = presets_map.get(agent_id, PLAN_QUOTA_PRESETS.get(agent_id, []))
    selected_id = str(cur_budget.get("quota_preset") or "").strip()
    matched_preset = next((p for p in presets if p["id"] == selected_id), None)
    if matched_preset is None and presets:
        matched_preset = next((p for p in presets if p.get("default")), presets[0])

    is_credit = agent_id in ("workbuddy", "qoder")
    mode = str(payload.get("mode") or ("credits" if is_credit else "percent")).strip().lower()
    if mode not in ("credits", "percent"):
        raise ValueError(f"不支持的校准模式: {mode}")

    now_utc = datetime.now(timezone.utc)
    now_iso = now_utc.isoformat(timespec="seconds").replace("+00:00", "Z")
    reset_at_raw = str(payload.get("reset_at") or "").strip()
    reset_at: Optional[str] = None
    if reset_at_raw:
        dt = _parse_iso_utc(reset_at_raw)
        if dt is not None:
            reset_at = dt.isoformat(timespec="seconds").replace("+00:00", "Z")

    all_b = usage.get("all") or {}
    if mode == "credits":
        if payload.get("remaining") is None:
            raise ValueError("积分校准必须提供 remaining")
        rem_val = max(0.0, float(payload["remaining"]))
        lim_raw = payload.get("limit")
        preset_lim = float((matched_preset or {}).get("limit") or 0.0)
        lim_val = float(lim_raw) if (lim_raw is not None and float(lim_raw) > 0) else preset_lim
        if lim_val < rem_val:
            lim_val = rem_val
        cal_obj: Dict[str, Any] = {
            "mode": "credits",
            "anchor_at": now_iso,
            "anchor_remaining": round(rem_val, 2),
            "anchor_limit": round(lim_val, 2),
            "baseline_all_credits": round(float(all_b.get("credits") or 0.0), 4),
            "reset_at": reset_at,
        }
    else:
        if payload.get("remaining_percent") is None:
            raise ValueError("比例校准必须提供 remaining_percent (0-100)")
        rem_pct = max(0.0, min(100.0, float(payload["remaining_percent"])))
        win_name = str(payload.get("window") or "fiveHour").strip()
        if win_name not in ("fiveHour", "day", "week", "month"):
            win_name = "fiveHour"
        weights = _resolve_weights(matched_preset)
        all_eff = compute_effective_tokens(all_b, weights)
        preset_cap = float(
            (matched_preset or {}).get("five_hour_limit")
            if win_name == "fiveHour"
            else (matched_preset or {}).get("limit")
            or 50_000_000.0
        )

        # Implied capacity auto-learning when recalibrating inside the same active window
        learned_cap = 0.0
        prev_cal = cur_budget.get("calibration") if isinstance(cur_budget.get("calibration"), dict) else {}
        if prev_cal.get("mode") == "percent" and prev_cal.get("window") == win_name:
            prev_dt = _parse_iso_utc(prev_cal.get("anchor_at"))
            win_dur = _calibration_window_duration_sec(win_name)
            if prev_dt is not None and (now_utc - prev_dt).total_seconds() < win_dur:
                prev_rem = float(prev_cal.get("anchor_remaining") or 0.0)
                prev_eff = float(prev_cal.get("baseline_all_effective") or 0.0)
                delta_eff = all_eff - prev_eff
                delta_rem = prev_rem - rem_pct
                if delta_rem >= 10.0 and delta_eff >= 500_000.0:
                    implied = delta_eff / (delta_rem / 100.0)
                    lo = preset_cap * 0.2 if preset_cap > 0 else 1_000_000.0
                    hi = preset_cap * 5.0 if preset_cap > 0 else 5_000_000_000.0
                    learned_cap = round(max(lo, min(hi, implied)), 0)
                elif float(prev_cal.get("learned_window_capacity") or 0.0) > 0:
                    learned_cap = float(prev_cal["learned_window_capacity"])

        cal_obj = {
            "mode": "percent",
            "window": win_name,
            "anchor_at": now_iso,
            "anchor_remaining": round(rem_pct, 1),
            "baseline_all_effective": round(all_eff, 2),
            "baseline_all_calls": int(all_b.get("calls") or 0),
            "reset_at": reset_at,
        }
        if learned_cap > 0:
            cal_obj["learned_window_capacity"] = learned_cap

    updated = update_budget(agent_id, calibration=cal_obj)
    # Valid non-zero calibration means quota is available again — lift stale cooldown
    cal_positive = (
        (mode == "credits" and float(cal_obj.get("anchor_remaining") or 0.0) > 0.0)
        or (mode == "percent" and float(cal_obj.get("anchor_remaining") or 0.0) > 0.0)
    )
    if cal_positive and cur_budget.get("cooldown_until"):
        clear_cooldown(agent_id)
        updated = list_budgets().get(agent_id) or updated
    quota_info = _compute_quota_snapshot(agent_id, updated)
    return {"ok": True, "budget": updated, "quota": quota_info}


def _format_sse_frame(evt: Dict[str, Any]) -> bytes:
    eid = evt.get("id")
    etype = str(evt.get("event") or "message")
    data_str = json.dumps(evt.get("data") or {}, ensure_ascii=False)
    lines: List[str] = []
    if eid is not None:
        lines.append(f"id: {eid}")
    lines.append(f"event: {etype}")
    lines.append(f"data: {data_str}")
    return ("\n".join(lines) + "\n\n").encode("utf-8")


def _brand_fallback_svg(agent_id: str) -> bytes:
    if agent_id == "claude":
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
            '<rect width="64" height="64" rx="14" fill="#D97757"/>'
            '<g stroke="#FFFFFF" stroke-width="4.2" stroke-linecap="round">'
            '<line x1="32" y1="14" x2="32" y2="50"/>'
            '<line x1="15.5" y1="25" x2="48.5" y2="39"/>'
            '<line x1="15.5" y1="39" x2="48.5" y2="25"/>'
            '<line x1="21.5" y1="18" x2="42.5" y2="46"/>'
            '<line x1="42.5" y1="18" x2="21.5" y2="46"/>'
            '</g>'
            '<circle cx="32" cy="32" r="4.5" fill="#FFFFFF"/>'
            '</svg>'
        )
        return svg.encode("utf-8")
    meta = get_agent_meta().get(agent_id) or {}
    color = str(meta.get("color") or "#475569")
    short = str(meta.get("short") or agent_id)[:2]
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        f'<rect width="64" height="64" rx="14" fill="{color}"/>'
        f'<text x="32" y="39" font-family="-apple-system,sans-serif" font-size="22" '
        f'font-weight="700" fill="#FFFFFF" text-anchor="middle">{short}</text>'
        f'</svg>'
    )
    return svg.encode("utf-8")


def _find_app_icns(bundle_id: str) -> Optional[Path]:
    search_dirs = [Path("/Applications"), Path.home() / "Applications"]
    for root in search_dirs:
        if not root.is_dir():
            continue
        for app in root.glob("*.app"):
            plist_path = app / "Contents" / "Info.plist"
            if not plist_path.is_file():
                continue
            try:
                with open(plist_path, "rb") as f:
                    pl = plistlib.load(f)
            except Exception:
                continue
            if pl.get("CFBundleIdentifier") != bundle_id:
                continue
            res = app / "Contents" / "Resources"
            ic = str(pl.get("CFBundleIconFile") or pl.get("CFBundleIconName") or "").strip()
            for cand in (res / ic, res / f"{ic}.icns", res / "AppIcon.icns", res / "icon.icns", res / "electron.icns"):
                if cand.name and cand.is_file() and cand.suffix.lower() == ".icns":
                    return cand
            icns_files = sorted(res.glob("*.icns"))
            if icns_files:
                return icns_files[0]
    return None


def _resolve_agent_icon(agent_id: str) -> tuple:
    cache_dir = data_dir() / "icon-cache"
    png_path = cache_dir / f"{agent_id}.png"
    if png_path.is_file() and png_path.stat().st_size > 0:
        return (png_path.read_bytes(), "image/png", "public, max-age=3600")

    bundle_id = str((get_agent_meta().get(agent_id) or {}).get("bundle_id") or "")
    if bundle_id:
        icns = _find_app_icns(bundle_id)
        if icns is not None:
            try:
                cache_dir.mkdir(parents=True, exist_ok=True)
                proc = subprocess.run(
                    ["sips", "-s", "format", "png", str(icns), "-Z", "128", "--out", str(png_path)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
                if proc.returncode == 0 and png_path.is_file() and png_path.stat().st_size > 0:
                    return (png_path.read_bytes(), "image/png", "public, max-age=3600")
            except Exception:
                pass
    return (_brand_fallback_svg(agent_id), "image/svg+xml; charset=utf-8", "public, max-age=300")


def build_limits_payload(*, tier_filter: Optional[str] = None, agent_filter: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
    """Builds the public read-only /v1/limits schema (shared between HTTP and CLI)."""
    ov = get_overview(force=force)
    items: List[Dict[str, Any]] = []
    for a in ov.get("agents") or []:
        if tier_filter and a.get("tier") != tier_filter:
            continue
        if agent_filter and a.get("id") != agent_filter:
            continue
        items.append({
            "id": a["id"],
            "name": a["name"],
            "tier": a["tier"],
            "health": a["health"]["status"],
            "score": a["health"]["score"],
            "activeRuns": a["activeRunCount"],
            "quota": a["quota"],
            "pace": a.get("pace") or {},
            "costEstimate": a.get("costEstimate") or {},
            "windows": (a.get("usage") or {}).get("windows") or [],
            "todayTokens": int(((a.get("usage") or {}).get("today") or {}).get("total") or 0),
            "weekTokens": int(((a.get("usage") or {}).get("week") or {}).get("total") or 0),
        })
    return {
        "schemaVersion": "1",
        "service": "agent-hub",
        "version": VERSION,
        "generatedAt": ov.get("generatedAt"),
        "summary": {
            "readyExternalCount": ov.get("readyExternalCount", 0),
            "activeRunsCount": ov.get("activeRunsCount", 0),
            "cooldownCount": ov.get("cooldownCount", 0),
            "lowestQuotaPercent": ov.get("lowestQuotaPercent"),
            "estimatedTodayUSD": ov.get("estimatedTodayUSD", 0.0),
            "estimatedWeekUSD": ov.get("estimatedWeekUSD", 0.0),
        },
        "providers": items,
    }


def auth_token_path() -> Path:
    return data_dir() / "auth.token"


def get_or_create_auth_token() -> str:
    p = auth_token_path()
    try:
        if p.is_file():
            tok = p.read_text(encoding="utf-8", errors="replace").strip()
            if len(tok) >= 32:
                try:
                    os.chmod(p, 0o600)
                except OSError:
                    pass
                return tok
    except OSError:
        pass
    tok = secrets.token_hex(32)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".auth_", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(tok + "\n")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, str(p))
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise
    return tok


def _inject_auth_token_meta(html: str, token: str) -> str:
    meta_tag = f'<meta name="agenthub-token" content="{token}" />'
    if 'name="agenthub-token"' in html:
        return html
    lines = html.splitlines(keepends=True)
    for i, ln in enumerate(lines):
        if 'name="viewport"' in ln:
            lines.insert(i + 1, meta_tag + "\n")
            return "".join(lines)
    if "</head>" in html:
        return html.replace("</head>", meta_tag + "\n</head>", 1)
    return meta_tag + "\n" + html


def _is_localhost_host(host_header: str) -> bool:
    if not host_header:
        return True
    h = host_header.strip().lower()
    if h.startswith("["):
        hostname = h.split("]", 1)[0] + "]"
    else:
        hostname = h.split(":", 1)[0]
    return hostname in ("127.0.0.1", "localhost", "[::1]")


def runtime_info_path() -> Path:
    return data_dir() / "runtime.json"


def _write_runtime_info(host: str, port: int) -> None:
    p = runtime_info_path()
    payload = {
        "service": "agent-hub",
        "version": VERSION,
        "pid": os.getpid(),
        "host": str(host),
        "port": int(port),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".rt_", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, str(p))
    except Exception as exc:
        _LOG.warning("failed writing runtime.json: %s", exc)
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _cleanup_runtime_info() -> None:
    p = runtime_info_path()
    try:
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
            if isinstance(data, dict) and int(data.get("pid") or -1) == os.getpid():
                p.unlink()
    except Exception:
        pass


class HubHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: Any, RequestHandlerClass: Any) -> None:
        self._sse_stop = threading.Event()
        self._sse_lock = threading.Lock()
        self._sse_queues: Set["queue.Queue[Any]"] = set()
        super().__init__(server_address, RequestHandlerClass)
        get_or_create_auth_token()
        _write_runtime_info(self.server_address[0], int(self.server_address[1]))
        _LOG.info("HubHTTPServer started on %s:%s (v%s)", self.server_address[0], self.server_address[1], VERSION)
        self._event_tailer_ready = threading.Event()
        self._event_tailer = start_db_tailer(
            stop_event=self._sse_stop,
            poll_interval=0.35,
            ready_event=self._event_tailer_ready,
        )
        self._event_tailer_ready.wait(timeout=2.0)
        self._watchdog_thread = None
        self._proactive_thread = None
        if os.environ.get("AGENTHUB_DISABLE_WATCHDOG") != "1":
            self._watchdog_thread = start_watchdog(stop_event=self._sse_stop)
            self._proactive_thread = start_proactive_scheduler(stop_event=self._sse_stop)

    def register_sse_queue(self, q: "queue.Queue[Any]") -> None:
        with self._sse_lock:
            self._sse_queues.add(q)

    def unregister_sse_queue(self, q: "queue.Queue[Any]") -> None:
        with self._sse_lock:
            self._sse_queues.discard(q)

    def _wake_sse_clients(self) -> None:
        self._sse_stop.set()
        with self._sse_lock:
            queues = list(self._sse_queues)
        for q in queues:
            try:
                q.put_nowait(None)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(None)
                except queue.Full:
                    pass

    def shutdown(self) -> None:
        self._wake_sse_clients()
        super().shutdown()

    def server_close(self) -> None:
        self._wake_sse_clients()
        _cleanup_runtime_info()
        super().server_close()


class HubHandler(BaseHTTPRequestHandler):
    server_version = f"AgentHub/{VERSION}"

    def log_message(self, format: str, *args: Any) -> None:
        if os.environ.get("AGENTHUB_VERBOSE"):
            super().log_message(format, *args)

    def _send_json(self, payload: Any, status: int = 200) -> None:
        raw = _json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_html(self, html: str, status: int = 200) -> None:
        raw = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _is_allowed_origin(self, origin: str) -> bool:
        if not origin:
            return True
        if origin.strip().lower() == "null":
            return False
        try:
            parsed = urllib.parse.urlparse(origin.strip())
        except Exception:
            return False
        if parsed.scheme not in ("http", "https"):
            return False
        host = (parsed.hostname or "").lower()
        if host not in ("127.0.0.1", "localhost", "::1"):
            return False
        if parsed.port is not None:
            try:
                server_port = int(self.server.server_address[1])
            except Exception:
                server_port = DEFAULT_PORT
            if parsed.port != server_port:
                return False
        return True

    def _check_localhost_and_origin(self) -> bool:
        if not _is_localhost_host(self.headers.get("Host") or ""):
            self._send_json({"error": "Forbidden host"}, status=403)
            return False
        sec_fetch = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch == "cross-site":
            self._send_json({"error": "Cross-site request blocked"}, status=403)
            return False
        origin = (self.headers.get("Origin") or "").strip()
        if origin and not self._is_allowed_origin(origin):
            self._send_json({"error": "Forbidden origin"}, status=403)
            return False
        return True

    def _extract_supplied_token(
        self,
        qs: Optional[Dict[str, List[str]]] = None,
        allow_query: bool = False,
    ) -> str:
        tok = (self.headers.get("X-AgentHub-Token") or "").strip()
        if tok:
            return tok
        auth = (self.headers.get("Authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        if allow_query and qs:
            return str((qs.get("token") or [""])[0] or "").strip()
        return ""

    def _require_auth(
        self,
        qs: Optional[Dict[str, List[str]]] = None,
        allow_query: bool = False,
    ) -> bool:
        supplied = self._extract_supplied_token(qs=qs, allow_query=allow_query)
        expected = get_or_create_auth_token()
        if not supplied or not hmac.compare_digest(supplied, expected):
            self._send_json({"error": "Unauthorized: missing or invalid X-AgentHub-Token"}, status=401)
            return False
        return True

    def _check_json_content_type(self) -> bool:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if length > 0:
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                self._send_json({"error": "Content-Type must be application/json"}, status=415)
                return False
        return True

    def _handle_sse(self, last_event_id: Optional[str] = None) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        stop_event: Optional[threading.Event] = getattr(self.server, "_sse_stop", None)
        reg_fn = getattr(self.server, "register_sse_queue", None)
        unreg_fn = getattr(self.server, "unregister_sse_queue", None)
        sub_q = subscribe()
        if callable(reg_fn):
            reg_fn(sub_q)
        try:
            self.wfile.write(b'event: hello\ndata: {"ok":true}\n\n')
            self.wfile.flush()
            replayed_max_seq = -1
            if last_event_id is not None and str(last_event_id).strip() != "":
                try:
                    last_id = int(str(last_event_id).strip())
                except (TypeError, ValueError):
                    last_id = -1
                if last_id >= 0:
                    try:
                        missed = read_events_since(last_id, limit=100)
                    except Exception:
                        missed = []
                    for row in missed:
                        seq = int(row.get("seq") or 0)
                        if seq > replayed_max_seq:
                            replayed_max_seq = seq
                        frame = _format_sse_frame({
                            "id": seq,
                            "event": row.get("event") or "message",
                            "data": row.get("data") or {},
                        })
                        self.wfile.write(frame)
                    if missed:
                        self.wfile.flush()
            last_ping = time.monotonic()

            while True:
                if stop_event is not None and stop_event.is_set():
                    break
                try:
                    evt = sub_q.get(timeout=_SSE_POLL_TIMEOUT)
                except queue.Empty:
                    if stop_event is not None and stop_event.is_set():
                        break
                    now = time.monotonic()
                    if now - last_ping >= _SSE_PING_INTERVAL:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        last_ping = now
                    continue

                if evt is None:
                    break
                eid = evt.get("id")
                if replayed_max_seq >= 0 and isinstance(eid, int) and eid <= replayed_max_seq:
                    continue
                self.wfile.write(_format_sse_frame(evt))
                self.wfile.flush()
                last_ping = time.monotonic()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            if callable(unreg_fn):
                unreg_fn(sub_q)
            unsubscribe(sub_q)

    def _read_json_body(self) -> Dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return {}
        if length <= 0:
            return {}
        raw = self.rfile.read(min(length, 2 * 1024 * 1024))
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def do_GET(self) -> None:
        if not self._check_localhost_and_origin():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        force = (qs.get("force", ["0"])[0] or "0").lower() in ("1", "true", "yes")

        if path in ("/", "/index.html"):
            if _WEB_INDEX.is_file():
                html = _inject_auth_token_meta(
                    _WEB_INDEX.read_text(encoding="utf-8"),
                    get_or_create_auth_token(),
                )
                self._send_html(html)
            else:
                self._send_html("<h1>Agent Hub Studio UI missing</h1>", status=500)
            return

        if path.startswith("/assets/"):
            rel = urllib.parse.unquote(path[len("/assets/"):]).lstrip("/")
            if not rel or ".." in rel.split("/"):
                self._send_json({"error": "Forbidden"}, status=403)
                return
            try:
                target = (_WEB_ASSETS / rel).resolve()
            except Exception:
                self._send_json({"error": "Not found"}, status=404)
                return
            if not str(target).startswith(str(_WEB_ASSETS) + os.sep) or not target.is_file():
                self._send_json({"error": "Not found"}, status=404)
                return
            ctype = _ASSET_MIME.get(target.suffix.lower()) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            raw = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
            return

        if path == "/api/health":
            self._send_json({
                "ok": True,
                "service": "agent-hub",
                "version": VERSION,
                "pid": os.getpid(),
                "port": int(self.server.server_address[1]),
            })
            return

        if path == "/api/diagnostics":
            if not self._require_auth():
                return
            self._send_json(collect_diagnostics())
            return

        if path == "/api/companion/config":
            if not self._require_auth():
                return
            self._send_json({"ok": True, "config": get_companion_config()})
            return

        if path == "/api/companion/economy_preview":
            if not self._require_auth():
                return
            self._send_json({"ok": True, "economy": pick_economy_target()})
            return

        if path == "/api/companion/threads":
            if not self._require_auth():
                return
            limit = _safe_int(qs.get("limit", ["30"])[0], default=30, minimum=1, maximum=100)
            self._send_json({"ok": True, "threads": list_companion_threads(limit=limit)})
            return

        if path.startswith("/api/companion/threads/"):
            if not self._require_auth():
                return
            tid = urllib.parse.unquote(path[len("/api/companion/threads/") :]).strip("/")
            th = get_companion_thread(tid)
            if not th:
                self._send_json({"error": "未找到对话记录"}, status=404)
                return
            self._send_json({"ok": True, "thread": th})
            return

        if path == "/api/memory/list":
            if not self._require_auth():
                return
            q = (qs.get("q", [""])[0] or "").strip()
            ag = (qs.get("agent", [None])[0] or None)
            proj = (qs.get("project", [None])[0] or None)
            limit = _safe_int(qs.get("limit", ["20"])[0], default=20, minimum=1, maximum=100)
            items = search_memories(q, agent=ag, project=proj, limit=limit)
            self._send_json({"ok": True, "items": items, "stats": memory_stats()})
            return

        if path == "/api/proactive/insights":
            if not self._require_auth():
                return
            limit = _safe_int(qs.get("limit", ["30"])[0], default=30, minimum=1, maximum=100)
            incl_dis = (qs.get("include_dismissed", ["0"])[0] or "0").lower() in ("1", "true", "yes")
            self._send_json({"ok": True, **list_insights(limit=limit, include_dismissed=incl_dis)})
            return

        if path == "/api/events":
            if not self._require_auth(qs=qs, allow_query=True):
                return
            last_id = self.headers.get("Last-Event-ID")
            if last_id is None:
                last_id = (qs.get("last_event_id") or [None])[0]
            self._handle_sse(last_event_id=last_id)
            return

        if path == "/api/overview":
            if not self._require_auth():
                return
            self._send_json(get_overview(force=force))
            return

        if path == "/api/providers":
            if not self._require_auth():
                return
            reg = providers.load_registry(force=force)
            self._send_json({
                "schemaVersion": providers.SCHEMA_VERSION,
                "providers": [providers.public_manifest_summary(m) for m in reg.values()],
            })
            return

        if path == "/v1/limits":
            tier_f = qs.get("tier", [None])[0] or None
            agent_f = qs.get("agent", [None])[0] or None
            self._send_json(build_limits_payload(tier_filter=tier_f, agent_filter=agent_f, force=force))
            return

        if path == "/api/worktrees":
            if not self._require_auth():
                return
            run_f = qs.get("run_id", [None])[0] or None
            status_f = qs.get("status", [None])[0] or None
            proj_f = qs.get("project_path", [None])[0] or None
            self._send_json({"worktrees": list_worktrees(run_id=run_f, project_path=proj_f, status=status_f)})
            return

        if path.startswith("/api/worktrees/") and path.endswith("/diff"):
            if not self._require_auth():
                return
            wt_id = urllib.parse.unquote(path[len("/api/worktrees/") : -len("/diff")]).strip("/")
            try:
                self._send_json(get_worktree_diff(wt_id))
            except KeyError as exc:
                self._send_json({"error": str(exc)}, status=404)
            return

        if path == "/api/models":
            if not self._require_auth():
                return
            self._send_json(get_models_overview())
            return

        if path == "/api/projects":
            if not self._require_auth():
                return
            self._send_json(discover_project_directories())
            return

        if path == "/api/watchdog/sessions":
            if not self._require_auth():
                return
            proj_id = qs.get("project_id", [None])[0] or None
            ws_path = qs.get("workspace_path", [None])[0] or None
            refresh = (qs.get("refresh", ["0"])[0] or "0").lower() in ("1", "true", "yes")
            self._send_json(list_watchdog_payload(project_id=proj_id, workspace_path=ws_path, refresh=refresh))
            return

        if path.startswith("/api/watchdog/sessions/") and path.endswith("/handoff"):
            if not self._require_auth():
                return
            cid = urllib.parse.unquote(path[len("/api/watchdog/sessions/") : -len("/handoff")]).strip("/")
            bundle = read_handoff_bundle(cid)
            self._send_json(bundle, status=(200 if bundle.get("ok") else 404))
            return

        if path.startswith("/api/icon/"):
            aid = urllib.parse.unquote(path[len("/api/icon/") :]).strip("/")
            if aid not in get_agent_order():
                self._send_json({"error": "Not found"}, status=404)
                return
            raw, ctype, cache_ctl = _resolve_agent_icon(aid)
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", cache_ctl)
            self.end_headers()
            self.wfile.write(raw)
            return

        if path == "/api/runs":
            if not self._require_auth():
                return
            limit = _safe_int(qs.get("limit", ["30"])[0], default=30, minimum=1, maximum=200)
            proj = qs.get("project_path", [None])[0]
            kind = qs.get("kind", [None])[0]
            self._send_json({"runs": list_runs(limit=limit, project_path=proj, kind=kind)})
            return

        if path.startswith("/api/runs/"):
            if not self._require_auth():
                return
            rid = urllib.parse.unquote(path[len("/api/runs/") :]).strip("/")
            run = get_run(rid)
            if not run:
                self._send_json({"error": "未找到该任务记录"}, status=404)
                return
            run["worktrees"] = list_worktrees(run_id=rid)
            self._send_json({"run": run})
            return

        self._send_json({"error": "Not found"}, status=404)

    def do_POST(self) -> None:
        if not self._check_localhost_and_origin():
            return
        if not self._require_auth():
            return
        if not self._check_json_content_type():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        body = self._read_json_body()

        try:
            if path == "/api/watchdog/config":
                cfg_kwargs: Dict[str, Any] = {}
                for field in (
                    "enabled", "poll_interval_sec", "yellow_tokens", "red_tokens",
                    "yellow_avg_latency_sec", "red_step_latency_sec",
                    "yellow_inflight_sec", "red_inflight_sec",
                    "auto_compress", "compressor_agent",
                    "notify_enabled", "notify_yellow", "notify_red", "notify_cooldown_min",
                    "archive_after_days",
                ):
                    if field in body and body.get(field) is not None:
                        cfg_kwargs[field] = body.get(field)
                if "compressor_model" in body and body.get("compressor_model") is not None:
                    raw_m = str(body.get("compressor_model") or "").strip()
                    agent_sel = str(body.get("compressor_agent") or cfg_kwargs.get("compressor_agent") or "").strip().lower()
                    if raw_m and agent_sel and agent_sel != "auto" and agent_sel in get_agent_meta():
                        cfg_kwargs["compressor_model"] = normalize_model_spec(
                            agent_sel, raw_m, effort=(body.get("compressor_effort") or None)
                        )
                    else:
                        cfg_kwargs["compressor_model"] = raw_m
                elif "compressor_effort" in body and body.get("compressor_effort") is not None:
                    pass
                updated_cfg = update_watchdog_config(**cfg_kwargs)
                try:
                    poll_once(allow_compress=False)
                except Exception:
                    pass
                self._send_json({"ok": True, "config": updated_cfg})
                return

            if path == "/api/watchdog/scan":
                self._send_json(poll_once())
                return

            if path.startswith("/api/watchdog/sessions/") and path.endswith("/compress"):
                cid = urllib.parse.unquote(path[len("/api/watchdog/sessions/") : -len("/compress")]).strip("/")
                force_full = bool(body.get("force_full", False))
                run_async = bool(body.get("async", True))
                if run_async:
                    enqueue_compression(cid, force_full=force_full, manual=True)
                    self._send_json({"ok": True, "queued": True, "conversation_id": cid})
                else:
                    res = compress_session(cid, force_full=force_full, manual=True)
                    status_code = 200 if res.get("ok") else (409 if res.get("busy") else 400)
                    self._send_json(res, status=status_code)
                return

            if path.startswith("/api/watchdog/sessions/") and path.endswith("/mute"):
                cid = urllib.parse.unquote(path[len("/api/watchdog/sessions/") : -len("/mute")]).strip("/")
                res = mute_session(
                    cid,
                    minutes=_safe_int(body.get("minutes"), default=120, minimum=1, maximum=1440),
                    until_checkpoint=bool(body.get("until_checkpoint", False)),
                    unmute=bool(body.get("unmute", False)),
                )
                self._send_json(res, status=(200 if res.get("ok") else 404))
                return

            if path.startswith("/api/watchdog/sessions/") and path.endswith("/link"):
                cid = urllib.parse.unquote(path[len("/api/watchdog/sessions/") : -len("/link")]).strip("/")
                res = link_session_parent(cid, str(body.get("parent_conv_id") or ""))
                self._send_json(res, status=(200 if res.get("ok") else 400))
                return

            if path.startswith("/api/watchdog/sessions/") and path.endswith("/launch_handoff"):
                cid = urllib.parse.unquote(path[len("/api/watchdog/sessions/") : -len("/launch_handoff")]).strip("/")
                res = launch_handoff_to_antigravity(
                    cid,
                    open_app=bool(body.get("open_app", True)),
                    copy_prompt=bool(body.get("copy_prompt", True)),
                )
                self._send_json(res, status=(200 if res.get("ok") else 400))
                return

            if path == "/api/projects/pin":
                raw_path = str(body.get("path") or "").strip()
                if not raw_path:
                    self._send_json({"error": "请提供项目目录 path"}, status=400)
                    return
                pinned = bool(body.get("pinned", True))
                resolved = str(Path(raw_path).expanduser().resolve()).rstrip("/") or "/"
                if pinned and not os.path.isdir(resolved):
                    self._send_json({"error": f"目录不存在：{resolved}"}, status=400)
                    return
                set_project_pinned(resolved, pinned, name=(body.get("name") or None))
                self._send_json({"ok": True, **discover_project_directories()})
                return

            if path == "/api/projects/browse":
                res = browse_directory_osascript(body.get("initial_path") or None)
                self._send_json(res, status=(200 if (res.get("ok") or res.get("cancelled")) else 500))
                return

            if path == "/api/worktrees/prune":
                res = prune_worktrees(
                    project_path=body.get("project_path") or None,
                    dry_run=bool(body.get("dry_run", False)),
                )
                self._send_json(res)
                return

            if path.startswith("/api/worktrees/") and path.endswith("/verify"):
                wt_id = urllib.parse.unquote(path[len("/api/worktrees/") : -len("/verify")]).strip("/")
                res = verify_worktree(
                    wt_id,
                    verify_cmd=(str(body["verify_cmd"]) if body.get("verify_cmd") is not None else None),
                    verify_agent=(str(body["verify_agent"]) if body.get("verify_agent") is not None else None),
                    timeout_sec=_safe_int(body.get("timeout_sec"), default=180, minimum=15, maximum=1800),
                )
                self._send_json(res, status=(200 if res.get("ok") else 422 if res.get("verification") else 400))
                return

            if path.startswith("/api/worktrees/") and path.endswith("/merge"):
                wt_id = urllib.parse.unquote(path[len("/api/worktrees/") : -len("/merge")]).strip("/")
                res = merge_worktree(
                    wt_id,
                    strategy=str(body.get("strategy") or "merge"),
                    commit_message=body.get("commit_message") or None,
                    cleanup=bool(body.get("cleanup", True)),
                    verify_cmd=(str(body["verify_cmd"]) if body.get("verify_cmd") is not None else None),
                    verify_agent=(str(body["verify_agent"]) if body.get("verify_agent") is not None else None),
                    require_verified=bool(body.get("require_verified", False)),
                )
                status_code = 200 if res.get("ok") else (409 if res.get("conflict") else (422 if res.get("verification_failed") else 400))
                self._send_json(res, status=status_code)
                return

            if path.startswith("/api/worktrees/") and path.endswith("/discard"):
                wt_id = urllib.parse.unquote(path[len("/api/worktrees/") : -len("/discard")]).strip("/")
                res = discard_worktree(wt_id)
                self._send_json(res, status=(200 if res.get("ok") else 404))
                return

            if path.startswith("/api/budgets/") and path.endswith("/clear_cooldown"):
                aid = urllib.parse.unquote(path[len("/api/budgets/") : -len("/clear_cooldown")]).strip("/")
                if aid not in get_agent_meta():
                    self._send_json({"error": "无效的 agent_id"}, status=400)
                    return
                clear_cooldown(aid)
                self._send_json({"ok": True})
                return

            if path.startswith("/api/budgets/") and path.endswith("/calibrate"):
                aid = urllib.parse.unquote(path[len("/api/budgets/") : -len("/calibrate")]).strip("/")
                if aid not in get_agent_meta():
                    self._send_json({"error": "无效的 agent_id"}, status=400)
                    return
                try:
                    res = apply_quota_calibration(aid, body)
                except (ValueError, TypeError) as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=400)
                    return
                self._send_json(res)
                return

            if path.startswith("/api/budgets/"):
                aid = urllib.parse.unquote(path[len("/api/budgets/") :]).strip("/")
                if aid not in get_agent_meta():
                    self._send_json({"error": "无效的 agent_id"}, status=400)
                    return

                has_model_update = any(k in body for k in ("default_model", "model", "effort", "advisor"))
                normalized_model = None
                if has_model_update:
                    cur_default = str((list_budgets().get(aid) or {}).get("default_model") or "")
                    has_adv = "advisor" in body and body.get("advisor") is not None
                    normalized_model = merge_model_spec_update(
                        aid,
                        cur_default,
                        default_model=str(body["default_model"]) if ("default_model" in body and body.get("default_model") is not None) else None,
                        model=str(body["model"]) if ("model" in body and body.get("model") is not None) else None,
                        effort=str(body["effort"]) if ("effort" in body and body.get("effort") is not None) else None,
                        advisor=str(body["advisor"]) if has_adv else None,
                        has_advisor=has_adv,
                    )

                kwargs: Dict[str, Any] = {}
                for field in ("daily_token_limit", "weekly_token_limit", "monthly_credit_limit", "role_hint", "system_prompt", "enabled"):
                    if field in body and body.get(field) is not None:
                        kwargs[field] = body.get(field)
                if "dormant" in body and body.get("dormant") is not None:
                    kwargs["dormant"] = bool(body.get("dormant"))
                if "priority_dispatch" in body and body.get("priority_dispatch") is not None:
                    kwargs["priority_dispatch"] = bool(body.get("priority_dispatch"))
                if "quota_preset" in body and body.get("quota_preset") is not None:
                    preset_val = str(body.get("quota_preset")).strip()
                    kwargs["quota_preset"] = preset_val
                    # Pure preset switch clears stale custom limits so the selected preset takes effect immediately
                    if preset_val and set(body.keys()) == {"quota_preset"}:
                        kwargs["daily_token_limit"] = 0
                        kwargs["weekly_token_limit"] = 0
                        kwargs["monthly_credit_limit"] = 0
                if normalized_model is not None:
                    kwargs["default_model"] = normalized_model

                updated = update_budget(aid, **kwargs)
                models_info = get_agent_models_info(aid, updated.get("default_model") or "")
                quota_info = _compute_quota_snapshot(aid, updated)
                self._send_json({"ok": True, "budget": updated, "models": models_info, "quota": quota_info})
                return

            if path.startswith("/api/agents/") and path.endswith("/test"):
                aid = urllib.parse.unquote(path[len("/api/agents/") : -len("/test")]).strip("/")
                if aid not in get_agent_meta():
                    self._send_json({"error": "无效的 agent_id"}, status=400)
                    return
                self._send_json(quick_ping(aid))
                return

            if path == "/api/runs/start":
                prompt = str(body.get("prompt") or body.get("topic") or "").strip()
                if not prompt:
                    self._send_json({"error": "请填写任务指令或议题"}, status=400)
                    return
                raw_kind = str(body.get("kind") or "delegate").strip().lower()
                mode = str(body.get("mode") or "").strip().lower()
                if raw_kind == "worktree":
                    kind, mode = "dispatch", "worktree"
                elif raw_kind == "write":
                    kind, mode = "dispatch", "write"
                elif raw_kind in ("delegate", "review", "roundtable", "dispatch"):
                    kind = raw_kind
                    if not mode:
                        mode = "readonly"
                else:
                    self._send_json({"error": f"不支持的任务类型: {raw_kind}"}, status=400)
                    return

                models = body.get("models") if isinstance(body.get("models"), dict) else None
                files = body.get("files") if isinstance(body.get("files"), list) else None
                agents = body.get("agents") if isinstance(body.get("agents"), list) else None
                exclude_agents = body.get("exclude_agents") if isinstance(body.get("exclude_agents"), list) else None
                exec_profile = str(body.get("execution_profile") or "standard").strip().lower()
                if exec_profile not in ("standard", "long", "loop"):
                    exec_profile = "standard"
                default_rounds = (
                    10 if exec_profile == "loop"
                    else 2 if kind == "roundtable"
                    else 1
                )
                max_rounds_cap = 100 if exec_profile == "loop" else 3
                req_rounds = body.get("max_rounds") if body.get("max_rounds") is not None else body.get("rounds")
                timeout_preset = str(body.get("timeout_preset") or "auto").strip().lower()
                if timeout_preset not in ("auto", "fast", "relaxed"):
                    timeout_preset = "auto"
                exp_idle = (
                    _safe_int(body.get("idle_timeout_sec"), default=600, minimum=15, maximum=3600)
                    if body.get("idle_timeout_sec") is not None
                    else (600 if exec_profile in ("long", "loop") else None)
                )
                exp_max = (
                    _safe_int(body.get("max_timeout_sec"), default=7200, minimum=30, maximum=43200)
                    if body.get("max_timeout_sec") is not None
                    else (7200 if exec_profile in ("long", "loop") else None)
                )
                default_enforce_prio = not bool(agents)
                enforce_prio = bool(body["enforce_priority"]) if "enforce_priority" in body and body.get("enforce_priority") is not None else default_enforce_prio
                run_kwargs: Dict[str, Any] = {
                    "kind": kind,
                    "title": str(body.get("title") or prompt[:42]),
                    "prompt": prompt,
                    "agents": agents,
                    "models": models,
                    "mode": mode,
                    "rounds": _safe_int(req_rounds, default=default_rounds, minimum=1, maximum=max_rounds_cap),
                    "project_path": body.get("project_path") or None,
                    "files": files,
                    "avoid_zcode_financial": bool(body.get("avoid_zcode_financial", False)),
                    "auto_fallback": bool(body.get("auto_fallback", exec_profile == "standard")),
                    "idle_timeout_sec": exp_idle,
                    "max_timeout_sec": exp_max,
                    "timeout_preset": timeout_preset,
                    "enforce_priority": enforce_prio,
                    "execution_profile": exec_profile,
                    "loop_interval_sec": _safe_int(body.get("loop_interval_sec"), default=15, minimum=0, maximum=3600),
                    "stop_marker": str(body.get("stop_marker") or "").strip(),
                    "min_quota_pct": max(0.0, min(float(body.get("min_quota_pct") if body.get("min_quota_pct") is not None else 10.0), 95.0)),
                    "verify_cmd": str(body.get("verify_cmd") or "").strip() or None,
                    "verify_agent": str(body.get("verify_agent") or "").strip().lower() or None,
                    "background": bool(body.get("background", True)),
                    "detach": bool(body.get("detach", exec_profile in ("long", "loop"))),
                }
                if exclude_agents is not None:
                    run_kwargs["exclude_agents"] = exclude_agents
                if body.get("selection") in ("strict", "prefer", "auto"):
                    run_kwargs["selection"] = str(body["selection"])
                if "include_dormant" in body:
                    run_kwargs["include_dormant"] = bool(body.get("include_dormant", False))
                run = start_run(**run_kwargs)
                self._send_json({"ok": True, "run": run}, status=201)
                return

            if path.startswith("/api/runs/") and path.endswith("/retry-missing"):
                rid = urllib.parse.unquote(path[len("/api/runs/") : -len("/retry-missing")]).strip("/")
                try:
                    res = retry_missing_run(rid, background=bool(body.get("background", True)))
                    self._send_json(res, status=200)
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=404)
                return

            if path.startswith("/api/runs/") and path.endswith("/followup"):
                rid = urllib.parse.unquote(path[len("/api/runs/") : -len("/followup")]).strip("/")
                feedback = str(body.get("feedback") or "").strip()
                if not feedback:
                    self._send_json({"error": "请填写追问或修改意见"}, status=400)
                    return
                updated = start_followup(
                    run_id=rid,
                    feedback=feedback,
                    agents=body.get("agents") if isinstance(body.get("agents"), list) else None,
                    background=bool(body.get("background", True)),
                )
                if not updated:
                    self._send_json({"error": "未找到该任务"}, status=404)
                    return
                self._send_json({"ok": True, "run": updated})
                return

            if path.startswith("/api/runs/") and path.endswith("/pause"):
                rid = urllib.parse.unquote(path[len("/api/runs/") : -len("/pause")]).strip("/")
                res = pause_run(rid, reason=str(body.get("reason") or "用户手动暂停"))
                self._send_json(res, status=(200 if res.get("ok") else 400))
                return

            if path.startswith("/api/runs/") and path.endswith("/resume"):
                rid = urllib.parse.unquote(path[len("/api/runs/") : -len("/resume")]).strip("/")
                res = resume_run(rid, feedback=body.get("feedback"), detach=True)
                self._send_json(res, status=(200 if res.get("ok") else 400))
                return

            if path.startswith("/api/runs/") and path.endswith("/steer"):
                rid = urllib.parse.unquote(path[len("/api/runs/") : -len("/steer")]).strip("/")
                instruction = str(body.get("instruction") or body.get("feedback") or "").strip()
                res = steer_run(rid, instruction, auto_resume=bool(body.get("auto_resume", False)))
                self._send_json(res, status=(200 if res.get("ok") else 400))
                return

            if path == "/api/daemon/shutdown":
                self._send_json({"ok": True, "stopping": True})
                threading.Thread(
                    target=lambda srv=self.server: (time.sleep(0.1), srv.shutdown()),
                    daemon=True,
                ).start()
                return

            if path == "/api/diagnostics/export":
                self._send_json(export_diagnostics_file())
                return

            if path == "/api/companion/config":
                updated_cfg = update_companion_config(**body)
                self._send_json({"ok": True, "config": updated_cfg, "economy": pick_economy_target(updated_cfg)})
                return

            if path == "/api/companion/send":
                res = send_companion_message(
                    str(body.get("message") or ""),
                    thread_id=body.get("thread_id") or None,
                    mode=str(body.get("mode") or "auto"),
                    routing_mode=body.get("routing_mode") or None,
                    agent_id=body.get("agent_id") or None,
                    model_spec=body.get("model_spec"),
                    project_path=body.get("project_path") or None,
                    max_rounds=_safe_int(body.get("max_rounds"), default=5, minimum=1, maximum=20),
                    ignore_budget=bool(body.get("ignore_budget", False)),
                    sync=bool(body.get("sync", False)),
                )
                code = 200 if res.get("ok") else (429 if res.get("budget_exceeded") else 400)
                self._send_json(res, status=code)
                return

            if path == "/api/memory/index":
                res = index_all_memories(
                    limit_per_agent=_safe_int(body.get("limit_per_agent"), default=25, minimum=1, maximum=100),
                    force=bool(body.get("force", False)),
                )
                self._send_json(res)
                return

            if path == "/api/memory/clear":
                self._send_json(clear_all_memories())
                return

            if path == "/api/proactive/run":
                use_llm = bool(body.get("use_llm", True))
                res = generate_proactive_insights(manual=True, use_llm=use_llm)
                self._send_json(res)
                return

            if path.startswith("/api/proactive/insights/") and path.endswith("/action"):
                iid = urllib.parse.unquote(path[len("/api/proactive/insights/") : -len("/action")]).strip("/")
                action = str(body.get("action") or "").strip()
                res = act_on_insight(iid, action)
                self._send_json(res, status=(200 if res.get("ok") else 400))
                return

            if path.startswith("/api/runs/") and path.endswith("/cancel"):
                rid = urllib.parse.unquote(path[len("/api/runs/") : -len("/cancel")]).strip("/")
                self._send_json(cancel_run(rid))
                return

            self._send_json({"error": "Not found"}, status=404)
        except Exception as exc:
            _LOG.warning("POST %s failed: %s", path, exc)
            self._send_json({"error": str(exc)}, status=500)

    def do_DELETE(self) -> None:
        if not self._check_localhost_and_origin():
            return
        if not self._require_auth():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path.startswith("/api/companion/threads/"):
                tid = urllib.parse.unquote(path[len("/api/companion/threads/") :]).strip("/")
                res = delete_companion_thread(tid)
                self._send_json(res, status=(200 if res.get("ok") else 404))
                return
            if path.startswith("/api/memory/"):
                mid = urllib.parse.unquote(path[len("/api/memory/") :]).strip("/")
                res = delete_memory(mid)
                self._send_json(res, status=(200 if res.get("ok") else 404))
                return
            self._send_json({"error": "Not found"}, status=404)
        except Exception as exc:
            _LOG.warning("DELETE %s failed: %s", path, exc)
            self._send_json({"error": str(exc)}, status=500)


def run_server(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> None:
    init_db()
    target_port = int(port)
    allow_fallback = os.environ.get("AGENTHUB_ALLOW_PORT_FALLBACK") == "1"
    server: Optional[HubHTTPServer] = None
    try:
        server = HubHTTPServer((host, target_port), HubHandler)
    except OSError as exc:
        if allow_fallback and target_port == DEFAULT_PORT:
            for cand in range(target_port + 1, target_port + 21):
                try:
                    server = HubHTTPServer((host, cand), HubHandler)
                    target_port = cand
                    _LOG.warning("port %s busy, fell back to %s", port, cand)
                    break
                except OSError:
                    continue
        if server is None:
            _LOG.error("failed to bind %s:%s: %s", host, port, exc)
            raise
    print(f"Agent Hub Studio listening on http://{host}:{target_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
