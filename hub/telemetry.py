"""Fast telemetry layer: async SWR agy quota, parallel overview, model overview, and zero-block ranking."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import AGENT_META, AGENT_ORDER, data_dir, get_agent_meta, get_agent_order, pricing, providers, resolve_agenthub_bin, strip_ansi
from .adapters import (
    _zcode_is_ready,
    build_env,
    get_agent_models_info,
    locate_cli,
    probe_all_clis,
)
from .db import active_step_counts, list_budgets, list_runs

_CACHE_LOCK = threading.Lock()
_NATIVE_CACHE: Tuple[str, float, Optional[Dict[str, Any]]] = ("", 0.0, None)
_AGY_CACHE: Tuple[float, List[Dict[str, Any]]] = (0.0, [])
_AGY_NEXT_RETRY_AT = 0.0
_AGY_INFLIGHT = False

_NATIVE_TTL = 15.0
_NATIVE_SNAPSHOT_MAX_AGE = 20.0
_AGY_TTL = 120.0
_AGY_BACKOFF_TTL = 60.0

_SPECIALTY_ORDER: Dict[str, List[str]] = {
    "code": ["zcode", "workbuddy", "claude", "minimax", "codex"],
    "code_review": ["zcode", "workbuddy", "claude", "minimax", "codex"],
    "verify": ["zcode", "workbuddy", "claude", "codex", "minimax"],
    "analysis": ["zcode", "workbuddy", "claude", "minimax", "codex"],
    "research": ["zcode", "workbuddy", "claude", "minimax", "codex"],
    "plan": ["zcode", "workbuddy", "claude", "minimax", "codex"],
    "doc": ["zcode", "workbuddy", "claude", "minimax", "codex"],
    "frontend": ["minimax", "zcode", "workbuddy", "claude", "codex"],
    "ui": ["minimax", "zcode", "workbuddy", "claude", "codex"],
    "design": ["minimax", "zcode", "workbuddy", "claude", "codex"],
    "ideation": ["minimax", "zcode", "workbuddy", "claude", "codex"],
    "draft": ["minimax", "zcode", "workbuddy", "claude", "codex"],
    "general": ["zcode", "workbuddy", "claude", "minimax", "codex"],
}

PLAN_QUOTA_PRESETS: Dict[str, List[Dict[str, Any]]] = providers.get_quota_presets_map()

_TIER_ORDER = {"core": 0, "active": 1, "dormant": 2, "uninstalled": 3}


def _parse_iso_utc(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _native_snapshot_path() -> Path:
    return data_dir() / "native-snapshot.json"


def _read_native_snapshot(snap_path: Path, max_age: float = _NATIVE_SNAPSHOT_MAX_AGE) -> Optional[Dict[str, Any]]:
    try:
        st = os.stat(snap_path)
    except OSError:
        return None
    age = time.time() - st.st_mtime
    if age >= max_age:
        return None
    try:
        data = json.loads(snap_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _write_native_snapshot(snap_path: Path, data: Dict[str, Any]) -> None:
    tmp_path: Optional[str] = None
    try:
        snap_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix="native_snap_", suffix=".tmp", dir=str(snap_path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp_path, str(snap_path))
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


def collect_native_status(force: bool = False) -> Optional[Dict[str, Any]]:
    global _NATIVE_CACHE
    now = time.time()
    snap_path = _native_snapshot_path()
    snap_key = str(snap_path)

    with _CACHE_LOCK:
        cached_key, cached_ts, cached_data = _NATIVE_CACHE
        same_dir = cached_key == snap_key
        if not force and same_dir and cached_data is not None and (now - cached_ts) < _NATIVE_TTL:
            return cached_data

    # Cross-process fast-path (<1ms)
    if not force:
        snap_data = _read_native_snapshot(snap_path, max_age=_NATIVE_SNAPSHOT_MAX_AGE)
        if snap_data is not None:
            with _CACHE_LOCK:
                _NATIVE_CACHE = (snap_key, time.time(), snap_data)
            return snap_data

    bin_path = resolve_agenthub_bin()
    if not bin_path:
        return cached_data if same_dir else None
    try:
        proc = subprocess.run(
            [bin_path, "--status-json"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=12,
            env=build_env(),
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return cached_data if same_dir else None
        data = json.loads(proc.stdout)
        if isinstance(data, dict):
            _write_native_snapshot(snap_path, data)
            with _CACHE_LOCK:
                _NATIVE_CACHE = (snap_key, time.time(), data)
            return data
        return cached_data if same_dir else None
    except Exception:
        return cached_data if same_dir else None


def parse_agy_usage_text(raw_output: str) -> List[Dict[str, Any]]:
    """Parses `agy usage` output into normalized quota windows."""
    clean = strip_ansi(raw_output or "")
    lines = [chunk.split("\r")[-1].strip() for chunk in clean.splitlines()]
    pattern = re.compile(
        r"^(?P<group>.+?)\s+(?P<window>Weekly Limit Remaining|Five Hour Limit Remaining|Daily Limit Remaining|Monthly Limit Remaining)\s+(?P<pct>\d+(?:\.\d+)?)%\s*(?P<reset>.*)$"
    )
    windows: List[Dict[str, Any]] = []
    for line in lines:
        if not line:
            continue
        m = pattern.match(line)
        if not m:
            continue
        group = m.group("group").strip()
        win_raw = m.group("window").strip()
        remaining = max(0.0, min(100.0, float(m.group("pct"))))
        reset_str = m.group("reset").strip() or None
        win_short = (
            "每周额度" if "Weekly" in win_raw
            else "5小时额度" if "Five Hour" in win_raw
            else "每日额度" if "Daily" in win_raw
            else "每月额度"
        )
        group_short = "Gemini" if "Gemini" in group else "Claude/GPT" if "Claude" in group else group
        windows.append(
            {
                "label": f"{group_short} · {win_short}",
                "usedPercent": round(100.0 - remaining, 1),
                "remainingPercent": round(remaining, 1),
                "resetsAtText": reset_str,
                "resetsAt": None,
                "source": "agy-live",
            }
        )
    return windows


def _refresh_agy_worker() -> None:
    global _AGY_CACHE, _AGY_NEXT_RETRY_AT, _AGY_INFLIGHT
    try:
        loc = locate_cli("antigravity")
        if not loc:
            with _CACHE_LOCK:
                _AGY_NEXT_RETRY_AT = time.time() + _AGY_BACKOFF_TTL
            return
        base_cmd, extra_env, _ = loc
        proc = subprocess.run(
            base_cmd + ["usage"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=12,
            env=build_env(extra_env),
        )
        parsed = parse_agy_usage_text((proc.stdout or "") + "\n" + (proc.stderr or ""))
        now = time.time()
        with _CACHE_LOCK:
            if parsed:
                _AGY_CACHE = (now, parsed)
                _AGY_NEXT_RETRY_AT = 0.0
            else:
                _AGY_NEXT_RETRY_AT = now + _AGY_BACKOFF_TTL
    except Exception:
        with _CACHE_LOCK:
            _AGY_NEXT_RETRY_AT = time.time() + _AGY_BACKOFF_TTL
    finally:
        with _CACHE_LOCK:
            _AGY_INFLIGHT = False


def collect_agy_quota(force: bool = False) -> List[Dict[str, Any]]:
    """Non-blocking async SWR quota fetcher with 60s failure backoff."""
    global _AGY_INFLIGHT
    now = time.time()
    should_spawn = False
    with _CACHE_LOCK:
        cached = list(_AGY_CACHE[1])
        fresh = _AGY_CACHE[0] > 0 and (now - _AGY_CACHE[0]) < _AGY_TTL
        in_backoff = _AGY_NEXT_RETRY_AT > now
        if not _AGY_INFLIGHT and (force or (not fresh and not in_backoff)):
            _AGY_INFLIGHT = True
            should_spawn = True

    if should_spawn:
        threading.Thread(target=_refresh_agy_worker, name="agenthub-agy-swr", daemon=True).start()
    return cached


def _empty_totals() -> Dict[str, Any]:
    return {
        "calls": 0, "input": 0, "cached": 0, "cacheWrite": 0, "output": 0,
        "reasoning": 0, "unspecified": 0, "total": 0, "credits": 0.0, "costUSD": 0.0,
    }


def _evaluate_agent_health(
    cli_info: Dict[str, Any],
    budget: Dict[str, Any],
    usage: Dict[str, Any],
    windows: List[Dict[str, Any]],
) -> Tuple[str, int, List[str]]:
    reasons: List[str] = []
    if not budget.get("enabled", True):
        return "disabled", 0, ["已手动停用"]
    if not cli_info.get("available"):
        return "unavailable", 0, [str(cli_info.get("note") or "未找到 CLI")]
    if cli_info.get("needsSetup"):
        return "unavailable", 10, [str(cli_info.get("note") or "需要先完成一次性设置")]

    now_utc = datetime.now(timezone.utc)
    cd_until = _parse_iso_utc(budget.get("cooldown_until"))
    if cd_until and cd_until > now_utc:
        left_min = max(1, int((cd_until - now_utc).total_seconds() // 60))
        reason = budget.get("cooldown_reason") or "触发限流冷却"
        return "cooldown", 5, [f"冷却中（约 {left_min} 分钟后恢复）：{reason}"]

    score = 100
    status = "ready"

    for win in windows:
        used = float(win.get("usedPercent") or 0.0)
        if used >= 99.0:
            return "cooldown", 5, [f"{win.get('label')} 已用尽 ({used:.0f}%)"]
        if used >= 85.0:
            score -= 35
            status = "budget_warn"
            reasons.append(f"{win.get('label')} 水位偏高 ({used:.0f}%)")
        elif used >= 65.0:
            score -= 15

    today_total = int(((usage.get("today") or {}).get("total")) or 0)
    week_total = int(((usage.get("week") or {}).get("total")) or 0)
    month_credits = float(((usage.get("month") or {}).get("credits")) or 0.0)

    for current, limit, label, penalty_hi, penalty_mid in (
        (today_total, int(budget.get("daily_token_limit") or 0), "今日 Token", 40, 20),
        (week_total, int(budget.get("weekly_token_limit") or 0), "近 7 天 Token", 35, 15),
        (month_credits, float(budget.get("monthly_credit_limit") or 0.0), "近 30 天积分", 35, 15),
    ):
        if limit > 0:
            ratio = current / limit
            if ratio >= 1.0:
                score -= penalty_hi
                status = "budget_warn"
                reasons.append(f"{label} 已达软上限 ({ratio*100:.0f}%)")
            elif ratio >= 0.8:
                score -= penalty_mid
                status = "budget_warn"
                reasons.append(f"{label} 接近软上限 ({ratio*100:.0f}%)")

    if not reasons:
        reasons.append("额度与状态健康，可直接派单")
    return status, max(10, score), reasons


def _fmt_tokens_cn(value: float) -> str:
    v = float(value or 0.0)
    if v >= 100_000_000:
        return f"{v / 100_000_000:.1f}亿".replace(".0亿", "亿")
    if v >= 10_000:
        return f"{v / 10_000:.0f}万"
    return f"{v:,.0f}"


def _fmt_credits_cn(value: float) -> str:
    v = float(value or 0.0)
    if abs(v - round(v)) < 0.05:
        return f"{v:,.0f}"
    return f"{v:,.1f}"


def compute_agent_quota(
    agent_id: str,
    usage: Dict[str, Any],
    windows: List[Dict[str, Any]],
    budget: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Computes unified quota % + concise Chinese summary for all 7 agents."""
    b = budget or {}
    if agent_id in ("antigravity", "codex"):
        valid_wins = [w for w in windows if w.get("remainingPercent") is not None]
        if valid_wins:
            lowest_win = min(valid_wins, key=lambda w: float(w["remainingPercent"]))
            rem = round(max(0.0, min(100.0, float(lowest_win["remainingPercent"]))), 1)
            used_pct = round(max(0.0, min(100.0, 100.0 - rem)), 1)
            label = str(lowest_win.get("label") or "窗口额度")
            prefix = "最低 · " if len(valid_wins) > 1 else ""
            summary = f"{prefix}{label} 剩 {rem:g}%"
        else:
            rem = None
            used_pct = None
            summary = "等待官方额度同步"
        return {
            "source": "official",
            "sourceLabel": "官方实时",
            "remainingPercent": rem,
            "usedPercent": used_pct,
            "summary": summary,
            "presetId": "",
            "presets": [],
            "used": used_pct,
            "limit": 100.0 if used_pct is not None else 0.0,
            "unit": "percent",
            "period": "window",
        }

    presets_map = providers.get_quota_presets_map()
    presets = [dict(p) for p in presets_map.get(agent_id, PLAN_QUOTA_PRESETS.get(agent_id, []))]
    selected_id = str(b.get("quota_preset") or "").strip()
    is_credit_agent = agent_id in ("workbuddy", "qoder")

    # Allow custom budget override when no preset is explicitly selected
    chosen: Optional[Dict[str, Any]] = None
    source = "estimated"
    source_label = "套餐估算"
    preset_id = ""
    if not selected_id:
        if is_credit_agent and float(b.get("monthly_credit_limit") or 0.0) > 0:
            chosen = {
                "unit": "credits",
                "period": "month",
                "limit": float(b["monthly_credit_limit"]),
            }
            source = "custom"
            source_label = "自定义上限"
        elif not is_credit_agent and int(b.get("weekly_token_limit") or 0) > 0:
            chosen = {
                "unit": "tokens",
                "period": "week",
                "limit": float(b["weekly_token_limit"]),
            }
            source = "custom"
            source_label = "自定义上限"
        elif not is_credit_agent and int(b.get("daily_token_limit") or 0) > 0:
            chosen = {
                "unit": "tokens",
                "period": "day",
                "limit": float(b["daily_token_limit"]),
            }
            source = "custom"
            source_label = "自定义上限"

    if chosen is None and presets:
        matched = next((p for p in presets if p["id"] == selected_id), None)
        if matched is None:
            matched = next((p for p in presets if p.get("default")), presets[0])
        chosen = matched
        preset_id = str(matched["id"])

    if chosen is None:
        return {
            "source": "estimated",
            "sourceLabel": "暂无套餐",
            "remainingPercent": None,
            "usedPercent": None,
            "summary": "未配置额度预设",
            "presetId": "",
            "presets": [],
            "used": 0.0,
            "limit": 0.0,
            "unit": "tokens",
            "period": "week",
        }

    unit = str(chosen["unit"])
    period = str(chosen["period"])
    limit = float(chosen["limit"] or 0.0)
    bucket = (usage or {}).get(period) or {}

    if unit == "credits":
        used = float(bucket.get("credits") or 0.0)
        period_lbl = "本月" if period == "month" else ("本周" if period == "week" else "今日")
        summary = f"{period_lbl} {_fmt_credits_cn(used)} / {_fmt_credits_cn(limit)} 积分"
    else:
        used = float(bucket.get("total") or 0.0)
        period_lbl = "今日" if period == "day" else ("本月" if period == "month" else "本周")
        summary = f"{period_lbl} {_fmt_tokens_cn(used)} / {_fmt_tokens_cn(limit)} tok"
        inp = float(bucket.get("input") or 0.0)
        cached = float(bucket.get("cached") or 0.0)
        cwrite = float(bucket.get("cacheWrite") or 0.0)
        denom = inp + cached + cwrite
        if denom > 0 and cached > 0:
            summary += f" · 缓存 {(cached / denom) * 100.0:.1f}%"

    if limit > 0:
        ratio = used / limit
        used_pct = round(max(0.0, min(100.0, ratio * 100.0)), 1)
        rem_pct = round(max(0.0, min(100.0, (1.0 - ratio) * 100.0)), 1)
    else:
        used_pct = None
        rem_pct = None

    return {
        "source": source,
        "sourceLabel": source_label,
        "remainingPercent": rem_pct,
        "usedPercent": used_pct,
        "summary": summary,
        "presetId": preset_id,
        "presets": presets,
        "used": used,
        "limit": limit,
        "unit": unit,
        "period": period,
    }


def _cached_native_usage_map() -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    snap_path = _native_snapshot_path()
    snap_key = str(snap_path)
    with _CACHE_LOCK:
        cached_key, _, cached_data = _NATIVE_CACHE
        native = cached_data if cached_key == snap_key else None
        agy_wins = list(_AGY_CACHE[1])
    if native is None:
        native = _read_native_snapshot(snap_path, max_age=_NATIVE_SNAPSHOT_MAX_AGE)
    native_map: Dict[str, Dict[str, Any]] = {}
    if native and isinstance(native.get("agents"), list):
        for item in native["agents"]:
            if isinstance(item, dict) and item.get("id"):
                native_map[item["id"]] = item
    return native_map, agy_wins


def rank_agents(
    task_kind: str = "general",
    count: int = 2,
    exclude: Optional[List[str]] = None,
    exclude_agents: Optional[List[str]] = None,
    avoid_zcode_financial: bool = False,
    include_dormant: bool = False,
    include_qoder: bool = False,
) -> List[str]:
    """Zero-block smart agent ranker (<20ms). Never blocks on `agy usage` or native `--status-json`."""
    safe_count = int(count)
    if safe_count <= 0:
        return []
    safe_count = min(safe_count, 6)

    excl = {str(x).strip().lower() for x in (exclude or [])}
    excl.update(str(x).strip().lower() for x in (exclude_agents or []))
    excl.add("antigravity")
    if avoid_zcode_financial:
        excl.add("zcode")

    budgets = list_budgets()
    active_counts = active_step_counts()
    native_map, agy_wins = _cached_native_usage_map()
    prio = providers.get_specialty_order(task_kind) or _SPECIALTY_ORDER.get(task_kind, _SPECIALTY_ORDER["general"])
    rank_map = {aid: idx for idx, aid in enumerate(prio)}

    candidates = []
    for aid in get_agent_order():
        if aid in excl:
            continue
        b = budgets.get(aid, {})
        if b.get("dormant", False) and not (include_dormant or (include_qoder and aid == "qoder")):
            continue
        loc = locate_cli(aid)
        if not loc:
            continue
        needs_setup = aid == "zcode" and not _zcode_is_ready()
        cli_info = {"available": True, "needsSetup": needs_setup}
        nitem = native_map.get(aid, {})
        usage = nitem.get("usage") or {}
        windows = agy_wins if (aid == "antigravity" and agy_wins) else list(usage.get("windows") or [])
        status, score, _ = _evaluate_agent_health(cli_info, b, usage, windows)
        if status not in ("ready", "budget_warn"):
            continue
        today_tok = int(((usage.get("today") or {}).get("total")) or 0)
        tier = 0 if status == "ready" else 1
        candidates.append((tier, -score, rank_map.get(aid, 99), active_counts.get(aid, 0), today_tok, aid))

    candidates.sort()
    return [c[5] for c in candidates[:safe_count]]


def get_models_overview() -> Dict[str, Any]:
    budgets = list_budgets()
    return {
        "models": {
            aid: get_agent_models_info(aid, str((budgets.get(aid) or {}).get("default_model") or ""))
            for aid in get_agent_order()
        }
    }


def get_overview(force: bool = False) -> Dict[str, Any]:
    # Kick off agy quota SWR non-blocking immediately
    agy_windows = collect_agy_quota(force=force)

    # Fetch native status and probe all CLIs concurrently
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_native = pool.submit(collect_native_status, force)
        f_clis = pool.submit(probe_all_clis, force)
        native = f_native.result()
        clis = f_clis.result()

    budgets = list_budgets()
    recent_runs = list_runs(limit=12)
    active_counts = active_step_counts()
    active_runs_count = sum(1 for r in recent_runs if r["status"] in ("queued", "running"))

    native_map: Dict[str, Dict[str, Any]] = {}
    if native and isinstance(native.get("agents"), list):
        for item in native["agents"]:
            if isinstance(item, dict) and item.get("id"):
                native_map[item["id"]] = item

    now_utc = datetime.now(timezone.utc)
    agents_out: List[Dict[str, Any]] = []
    quota_remaining_vals: List[float] = []
    order = get_agent_order()
    meta_map = get_agent_meta()
    registry = providers.load_registry(force=False)
    est_today_usd = 0.0
    est_week_usd = 0.0

    for aid in order:
        meta = meta_map[aid]
        manifest = registry.get(aid) or {}
        nitem = native_map.get(aid, {})
        b = budgets.get(aid, {})
        cli_info = clis.get(aid, {"available": False, "path": None, "version": None, "note": "", "needsSetup": False})
        if nitem.get("usage"):
            usage = nitem["usage"]
        elif (manifest.get("usage") or {}).get("source") == "declarative":
            usage = providers.collect_declarative_usage(manifest)
        else:
            usage = {
                "today": _empty_totals(), "week": _empty_totals(),
                "month": _empty_totals(), "all": _empty_totals(),
                "lastUsed": None, "windows": [], "notes": [],
            }

        if aid == "antigravity" and agy_windows:
            windows = agy_windows
        else:
            windows = []
            for w in usage.get("windows") or []:
                used = float(w.get("usedPercent") or 0.0)
                rem = round(max(0.0, 100.0 - used), 1)
                windows.append({**w, "remainingPercent": rem, "source": w.get("source") or "local-snapshot"})

        if aid in ("antigravity", "codex"):
            for w in windows:
                rem_val = w.get("remainingPercent")
                if rem_val is not None:
                    quota_remaining_vals.append(float(rem_val))

        cd_until_dt = _parse_iso_utc(b.get("cooldown_until"))
        cooldown_active = bool(cd_until_dt and cd_until_dt > now_utc)
        health_status, health_score, health_reasons = _evaluate_agent_health(cli_info, b, usage, windows)
        sessions = nitem.get("sessions") or []
        models_info = get_agent_models_info(aid, str(b.get("default_model") or ""))
        installed = bool(nitem.get("installed", False))
        cli_available = bool(cli_info.get("available", False))
        is_dormant = bool(b.get("dormant", meta.get("default_dormant", False)))

        if meta.get("tier_override") == "core" or aid == "antigravity":
            tier = "core"
        elif not cli_available and not installed:
            tier = "uninstalled"
        elif is_dormant:
            tier = "dormant"
        else:
            tier = "active"

        quota = compute_agent_quota(aid, usage, windows, b)
        cost_est = pricing.estimate_usage_cost(aid, usage, models_info.get("currentSpec") or models_info.get("currentModel") or "")
        pace = pricing.compute_agent_pace(aid, quota, usage, windows, now=now_utc)
        est_today_usd += float(cost_est.get("todayUSD") or 0.0)
        est_week_usd += float(cost_est.get("weekUSD") or 0.0)

        agents_out.append(
            {
                "id": aid,
                "name": nitem.get("name") or meta["name"],
                "shortName": meta["short"],
                "bundleId": meta["bundle_id"],
                "color": meta["color"],
                "tier": tier,
                "adapter": meta.get("adapter", "builtin"),
                "installHint": meta.get("install_hint", ""),
                "installed": installed,
                "running": bool(nitem.get("running", False)),
                "activeRunCount": int(active_counts.get(aid, 0)),
                "activeSessions": sum(1 for s in sessions if s.get("isActive")),
                "sessionCount": len(sessions),
                "cli": cli_info,
                "budget": {**b, "cooldown_active": cooldown_active},
                "models": {
                    "currentModel": models_info["currentModel"],
                    "currentEffort": models_info["currentEffort"],
                    "currentSpec": models_info["currentSpec"],
                    "options": models_info["options"],
                },
                "quota": quota,
                "costEstimate": cost_est,
                "pace": pace,
                "usage": {**usage, "windows": windows},
                "health": {"status": health_status, "score": health_score, "reasons": health_reasons},
            }
        )

    order_idx = {aid: i for i, aid in enumerate(order)}
    agents_out.sort(
        key=lambda a: (
            _TIER_ORDER.get(a["tier"], 9),
            0 if (a["tier"] == "active" and a["activeRunCount"] > 0) else 1,
            order_idx.get(a["id"], 999),
        )
    )

    ready_external = [
        a for a in agents_out
        if a["tier"] == "active"
        and a["health"]["status"] in ("ready", "budget_warn")
    ]
    cooldown_count = sum(1 for a in agents_out if a["tier"] == "active" and a["health"]["status"] == "cooldown")
    lowest_quota = min(quota_remaining_vals) if quota_remaining_vals else None

    recommended = rank_agents("general", count=4)
    routing_tips: List[str] = []
    cooled = [a["shortName"] for a in agents_out if a["tier"] == "active" and a["health"]["status"] == "cooldown"]
    dormant_names = [a["shortName"] for a in agents_out if a["tier"] == "dormant"]
    uninstalled_names = [a["shortName"] for a in agents_out if a["tier"] == "uninstalled"]
    needs_setup_names = [
        a["shortName"] for a in agents_out
        if a["tier"] == "active" and a["cli"].get("available") and a["cli"].get("needsSetup")
    ]
    warned = [a["shortName"] for a in agents_out if a["tier"] == "active" and a["health"]["status"] == "budget_warn"]

    if recommended:
        routing_tips.append(f"推荐阵容：{'、'.join(meta_map[i]['short'] for i in recommended if i in meta_map)}")
    if dormant_names:
        routing_tips.append(f"休眠待命（点名可唤起）：{'、'.join(dormant_names)}")
    if cooled:
        routing_tips.append(f"冷却/限额暂避：{'、'.join(cooled)}")
    if warned:
        routing_tips.append(f"水位预警：{'、'.join(warned)}")
    if needs_setup_names:
        routing_tips.append(f"待完成授权：{'、'.join(needs_setup_names)}")
    if uninstalled_names:
        routing_tips.append(f"未安装（运行 agenthub doctor 查看）：{'、'.join(uninstalled_names)}")

    try:
        from .watchdog import get_watchdog_summary
        watchdog_summary = get_watchdog_summary()
    except Exception:
        watchdog_summary = {"enabled": True, "redCount": 0, "yellowCount": 0, "trackedCount": 0, "compressorAgent": "zcode", "compressorModel": "", "topAlert": None}

    return {
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "nativeAvailable": native is not None,
        "nativeGeneratedAt": native.get("generatedAt") if native else None,
        "activeRunsCount": active_runs_count,
        "readyExternalCount": len(ready_external),
        "cooldownCount": cooldown_count,
        "lowestQuotaPercent": lowest_quota,
        "estimatedTodayUSD": round(est_today_usd, 4),
        "estimatedWeekUSD": round(est_week_usd, 4),
        "agents": agents_out,
        "recentRuns": recent_runs,
        "routing": {"recommended": recommended, "tips": routing_tips},
        "watchdog": watchdog_summary,
    }
