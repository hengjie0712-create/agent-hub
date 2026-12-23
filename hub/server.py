"""Local HTTP API + SSE event stream + offline Cockpit Web UI bound to 127.0.0.1."""

from __future__ import annotations

import json
import mimetypes
import os
import plistlib
import queue
import subprocess
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from . import AGENT_META, AGENT_ORDER, DEFAULT_HOST, DEFAULT_PORT, VERSION, data_dir, get_agent_meta, get_agent_order, providers
from .adapters import get_agent_models_info, normalize_model_spec
from .db import clear_cooldown, get_run, init_db, list_budgets, list_runs, list_worktrees, update_budget
from .events import start_db_tailer, subscribe, unsubscribe
from .longrun import pause_run, resume_run, steer_run
from .orchestrator import cancel_run, quick_ping, start_followup, start_run
from .telemetry import compute_agent_quota, get_models_overview, get_overview
from .worktree import discard_worktree, get_worktree_diff, merge_worktree, prune_worktrees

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
    return compute_agent_quota(agent_id, usage, windows, budget)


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


def _is_localhost_host(host_header: str) -> bool:
    if not host_header:
        return True
    h = host_header.strip().lower()
    if h.startswith("["):
        hostname = h.split("]", 1)[0] + "]"
    else:
        hostname = h.split(":", 1)[0]
    return hostname in ("127.0.0.1", "localhost", "[::1]")


class HubHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: Any, RequestHandlerClass: Any) -> None:
        self._sse_stop = threading.Event()
        self._sse_lock = threading.Lock()
        self._sse_queues: Set["queue.Queue[Any]"] = set()
        super().__init__(server_address, RequestHandlerClass)
        self._event_tailer = start_db_tailer(stop_event=self._sse_stop, poll_interval=0.35)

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

    def _handle_sse(self) -> None:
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
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        force = (qs.get("force", ["0"])[0] or "0").lower() in ("1", "true", "yes")

        if path in ("/", "/index.html"):
            if _WEB_INDEX.is_file():
                self._send_html(_WEB_INDEX.read_text(encoding="utf-8"))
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
            self._send_json({"ok": True, "version": VERSION})
            return

        if path == "/api/events":
            self._handle_sse()
            return

        if path == "/api/overview":
            self._send_json(get_overview(force=force))
            return

        if path == "/api/providers":
            reg = providers.load_registry(force=force)
            self._send_json({
                "schemaVersion": providers.SCHEMA_VERSION,
                "providers": [providers.public_manifest_summary(m) for m in reg.values()],
            })
            return

        if path == "/v1/limits":
            if not _is_localhost_host(self.headers.get("Host") or ""):
                self._send_json({"error": "Forbidden host"}, status=403)
                return
            tier_f = qs.get("tier", [None])[0] or None
            agent_f = qs.get("agent", [None])[0] or None
            self._send_json(build_limits_payload(tier_filter=tier_f, agent_filter=agent_f, force=force))
            return

        if path == "/api/worktrees":
            run_f = qs.get("run_id", [None])[0] or None
            status_f = qs.get("status", [None])[0] or None
            proj_f = qs.get("project_path", [None])[0] or None
            self._send_json({"worktrees": list_worktrees(run_id=run_f, project_path=proj_f, status=status_f)})
            return

        if path.startswith("/api/worktrees/") and path.endswith("/diff"):
            wt_id = urllib.parse.unquote(path[len("/api/worktrees/") : -len("/diff")]).strip("/")
            try:
                self._send_json(get_worktree_diff(wt_id))
            except KeyError as exc:
                self._send_json({"error": str(exc)}, status=404)
            return

        if path == "/api/models":
            self._send_json(get_models_overview())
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
            limit = _safe_int(qs.get("limit", ["30"])[0], default=30, minimum=1, maximum=200)
            proj = qs.get("project_path", [None])[0]
            kind = qs.get("kind", [None])[0]
            self._send_json({"runs": list_runs(limit=limit, project_path=proj, kind=kind)})
            return

        if path.startswith("/api/runs/"):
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
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        body = self._read_json_body()

        try:
            if path == "/api/worktrees/prune":
                res = prune_worktrees(
                    project_path=body.get("project_path") or None,
                    dry_run=bool(body.get("dry_run", False)),
                )
                self._send_json(res)
                return

            if path.startswith("/api/worktrees/") and path.endswith("/merge"):
                wt_id = urllib.parse.unquote(path[len("/api/worktrees/") : -len("/merge")]).strip("/")
                res = merge_worktree(
                    wt_id,
                    strategy=str(body.get("strategy") or "merge"),
                    commit_message=body.get("commit_message") or None,
                    cleanup=bool(body.get("cleanup", True)),
                )
                self._send_json(res, status=(200 if res.get("ok") else 409 if res.get("conflict") else 400))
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

            if path.startswith("/api/budgets/"):
                aid = urllib.parse.unquote(path[len("/api/budgets/") :]).strip("/")
                if aid not in get_agent_meta():
                    self._send_json({"error": "无效的 agent_id"}, status=400)
                    return

                has_model_update = any(k in body for k in ("default_model", "model", "effort"))
                normalized_model = None
                if has_model_update:
                    effort = body.get("effort")
                    if "default_model" in body and body.get("default_model") is not None:
                        raw_spec = str(body.get("default_model"))
                    elif "model" in body and body.get("model") is not None:
                        raw_spec = str(body.get("model"))
                    else:
                        cur = (list_budgets().get(aid) or {}).get("default_model") or ""
                        raw_spec = get_agent_models_info(aid, cur).get("currentModel") or ""
                    normalized_model = normalize_model_spec(aid, raw_spec, effort=effort)

                kwargs: Dict[str, Any] = {}
                for field in ("daily_token_limit", "weekly_token_limit", "monthly_credit_limit", "role_hint", "enabled"):
                    if field in body and body.get(field) is not None:
                        kwargs[field] = body.get(field)
                if "dormant" in body and body.get("dormant") is not None:
                    kwargs["dormant"] = bool(body.get("dormant"))
                if "quota_preset" in body and body.get("quota_preset") is not None:
                    kwargs["quota_preset"] = str(body.get("quota_preset")).strip()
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
                    "idle_timeout_sec": _safe_int(body.get("idle_timeout_sec"), default=(600 if exec_profile in ("long", "loop") else 75), minimum=15, maximum=3600),
                    "max_timeout_sec": _safe_int(body.get("max_timeout_sec"), default=(7200 if exec_profile in ("long", "loop") else 300), minimum=30, maximum=43200),
                    "execution_profile": exec_profile,
                    "loop_interval_sec": _safe_int(body.get("loop_interval_sec"), default=15, minimum=0, maximum=3600),
                    "stop_marker": str(body.get("stop_marker") or "").strip(),
                    "min_quota_pct": max(0.0, min(float(body.get("min_quota_pct") if body.get("min_quota_pct") is not None else 10.0), 95.0)),
                    "background": bool(body.get("background", True)),
                    "detach": bool(body.get("detach", exec_profile in ("long", "loop"))),
                }
                if exclude_agents is not None:
                    run_kwargs["exclude_agents"] = exclude_agents
                if "include_dormant" in body:
                    run_kwargs["include_dormant"] = bool(body.get("include_dormant", False))
                run = start_run(**run_kwargs)
                self._send_json({"ok": True, "run": run}, status=201)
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

            if path.startswith("/api/runs/") and path.endswith("/cancel"):
                rid = urllib.parse.unquote(path[len("/api/runs/") : -len("/cancel")]).strip("/")
                self._send_json(cancel_run(rid))
                return

            self._send_json({"error": "Not found"}, status=404)
        except Exception as exc:
            self._send_json({"error": str(exc)}, status=500)


def run_server(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> None:
    init_db()
    server = HubHTTPServer((host, int(port)), HubHandler)
    print(f"Agent Hub Studio listening on http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
