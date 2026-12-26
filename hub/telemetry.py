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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import AGENT_META, AGENT_ORDER, data_dir, get_agent_meta, get_agent_order, pricing, providers, quota_signals, resolve_agenthub_bin, strip_ansi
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


def compute_effective_tokens(
    bucket: Dict[str, Any],
    weights: Tuple[float, float, float, float] = (1.0, 0.1, 1.25, 4.0),
) -> float:
    """Computes weighted effective tokens (cached read discounted, output weighted up)."""
    b = bucket or {}
    inp = float(b.get("input") or 0.0)
    cached = float(b.get("cached") or 0.0)
    cwrite = float(b.get("cacheWrite") or 0.0)
    out = float(b.get("output") or 0.0)
    unspec = float(b.get("unspecified") or 0.0)
    if inp + cached + cwrite + out + unspec <= 0.0:
        return float(b.get("total") or 0.0)
    w_in, w_cached, w_cw, w_out = weights
    return inp * w_in + cached * w_cached + cwrite * w_cw + out * w_out + unspec


def _normalize_official_windows(windows: List[Dict[str, Any]], now_utc: datetime) -> List[Dict[str, Any]]:
    """Normalizes official windows and auto-resets any whose resetsAt has already passed."""
    out: List[Dict[str, Any]] = []
    for w in windows or []:
        if not isinstance(w, dict):
            continue
        resets_dt = _parse_iso_utc(w.get("resetsAt"))
        if resets_dt is not None and resets_dt <= now_utc:
            out.append({
                **w,
                "usedPercent": 0.0,
                "remainingPercent": 100.0,
                "resetsAtText": "窗口已重置（待下次调用同步）",
                "expiredReset": True,
                "source": w.get("source") or "local-snapshot",
            })
        else:
            used = max(0.0, min(100.0, float(w.get("usedPercent") or 0.0)))
            rem = w.get("remainingPercent")
            if rem is None:
                rem = round(max(0.0, 100.0 - used), 1)
            else:
                rem = round(max(0.0, min(100.0, float(rem))), 1)
            out.append({
                **w,
                "usedPercent": used,
                "remainingPercent": rem,
                "source": w.get("source") or "local-snapshot",
            })
    return out


def _is_rate_limit_cooldown_active(budget: Dict[str, Any], now_utc: datetime) -> bool:
    cd_until = _parse_iso_utc(budget.get("cooldown_until"))
    if not cd_until or cd_until <= now_utc:
        return False
    reason = str(budget.get("cooldown_reason") or "").lower()
    return any(k in reason for k in ("429", "限流", "quota", "usage_limit", "rate limit", "rate_limit", "exhausted"))


def _calibration_window_duration_sec(win_name: str) -> float:
    if win_name == "fiveHour":
        return 5 * 3600.0
    if win_name == "day":
        return 86400.0
    if win_name == "week":
        return 7 * 86400.0
    return 30 * 86400.0


def _cache_hit_suffix(bucket: Dict[str, Any]) -> str:
    inp = float((bucket or {}).get("input") or 0.0)
    cached = float((bucket or {}).get("cached") or 0.0)
    cwrite = float((bucket or {}).get("cacheWrite") or 0.0)
    denom = inp + cached + cwrite
    if denom > 0 and cached > 0:
        return f" · 缓存 {(cached / denom) * 100.0:.1f}%"
    return ""


def _resolve_weights(preset: Optional[Dict[str, Any]]) -> Tuple[float, float, float, float]:
    w = (preset or {}).get("weights")
    if isinstance(w, dict):
        return (
            float(w.get("input", 1.0)),
            float(w.get("cached", 0.1)),
            float(w.get("cacheWrite", 1.25)),
            float(w.get("output", 4.0)),
        )
    return (1.0, 0.1, 1.25, 4.0)


def compute_agent_quota(
    agent_id: str,
    usage: Dict[str, Any],
    windows: List[Dict[str, Any]],
    budget: Optional[Dict[str, Any]] = None,
    *,
    now: Optional[datetime] = None,
    signals: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Computes unified quota % + sub-windows + calibration/429 tracking for all agents."""
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    b = budget or {}
    sig = signals or {}
    u = usage or {}

    # Priority 1: Official live windows (Antigravity / Codex)
    if agent_id in ("antigravity", "codex"):
        norm_wins = _normalize_official_windows(windows, now_utc)
        valid_wins = [w for w in norm_wins if w.get("remainingPercent") is not None]
        if valid_wins:
            lowest_win = min(valid_wins, key=lambda w: float(w["remainingPercent"]))
            rem = round(max(0.0, min(100.0, float(lowest_win["remainingPercent"]))), 1)
            used_pct = round(max(0.0, min(100.0, 100.0 - rem)), 1)
            label = str(lowest_win.get("label") or "窗口额度")
            prefix = "最低 · " if len(valid_wins) > 1 else ""
            if lowest_win.get("expiredReset"):
                summary = f"{label} 已重置（待同步）"
            else:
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
            "remaining": None,
            "summary": summary,
            "presetId": "",
            "presets": [],
            "used": used_pct,
            "limit": 100.0 if used_pct is not None else 0.0,
            "unit": "percent",
            "period": "window",
            "windows": [],
            "calibrated": False,
            "calibration": {},
            "basisNote": "来自官方响应/CLI 实时额度窗口（过期窗口自动归零待同步）",
            "detectedTier": "",
        }

    presets_map = providers.get_quota_presets_map()
    presets = [dict(p) for p in presets_map.get(agent_id, PLAN_QUOTA_PRESETS.get(agent_id, []))]
    selected_id = str(b.get("quota_preset") or "").strip()
    is_credit_agent = agent_id in ("workbuddy", "qoder")
    detected_tier = str(sig.get("detectedTier") or "").strip().lower()

    matched_preset: Optional[Dict[str, Any]] = None
    if presets:
        matched_preset = next((p for p in presets if p["id"] == selected_id), None)
        if matched_preset is None and not selected_id and detected_tier:
            matched_preset = next((p for p in presets if str(p.get("tier") or "").lower() == detected_tier), None)
        if matched_preset is None:
            matched_preset = next((p for p in presets if p.get("default")), presets[0])

    preset_id = str(matched_preset["id"]) if matched_preset else ""
    weights = _resolve_weights(matched_preset)
    is_weighted = bool(matched_preset and matched_preset.get("meter") == "weighted_tokens")

    def _tok_val(bucket: Dict[str, Any]) -> float:
        return compute_effective_tokens(bucket, weights) if is_weighted else float((bucket or {}).get("total") or 0.0)

    def _build_plan_result() -> Dict[str, Any]:
        # Priority 4: Explicit custom budget limits always override preset defaults
        custom_chosen: Optional[Dict[str, Any]] = None
        if is_credit_agent and float(b.get("monthly_credit_limit") or 0.0) > 0:
            custom_chosen = {
                "unit": "credits", "period": "month", "limit": float(b["monthly_credit_limit"]),
                "window_mode": "calendar_month",
            }
        elif not is_credit_agent and int(b.get("weekly_token_limit") or 0) > 0:
            custom_chosen = {"unit": "tokens", "period": "week", "limit": float(b["weekly_token_limit"])}
        elif not is_credit_agent and int(b.get("daily_token_limit") or 0) > 0:
            custom_chosen = {"unit": "tokens", "period": "day", "limit": float(b["daily_token_limit"])}

        if custom_chosen is not None:
            chosen = custom_chosen
            source = "custom"
            source_label = "自定义上限"
        else:
            chosen = matched_preset
            source = "estimated"
            source_label = "套餐估算"

        if chosen is None:
            return {
                "source": "estimated",
                "sourceLabel": "暂无套餐",
                "remainingPercent": None,
                "usedPercent": None,
                "remaining": None,
                "summary": "未配置额度预设",
                "presetId": "",
                "presets": [],
                "used": 0.0,
                "limit": 0.0,
                "unit": "tokens",
                "period": "week",
                "windows": [],
                "calibrated": False,
                "calibration": {},
                "basisNote": "",
                "detectedTier": detected_tier,
            }

        unit = str(chosen["unit"])
        period = str(chosen["period"])
        limit = float(chosen["limit"] or 0.0)
        sub_windows: List[Dict[str, Any]] = []

        if unit == "credits":
            use_cal_month = chosen.get("window_mode") == "calendar_month"
            bucket = (u.get("calendarMonth") or u.get("month") or {}) if use_cal_month else (u.get(period) or {})
            used = float(bucket.get("credits") or 0.0)
            today_cr = float((u.get("today") or {}).get("credits") or 0.0)
            week_cr = float((u.get("week") or {}).get("credits") or 0.0)
            period_lbl = "本月" if period == "month" else ("本周" if period == "week" else "今日")
            ratio = (used / limit) if limit > 0 else 0.0
            used_pct = round(max(0.0, min(100.0, ratio * 100.0)), 1) if limit > 0 else None
            rem_pct = round(max(0.0, min(100.0, (1.0 - ratio) * 100.0)), 1) if limit > 0 else None
            rem_val = round(max(0.0, limit - used), 2) if limit > 0 else None
            summary = f"{period_lbl} {_fmt_credits_cn(used)} / {_fmt_credits_cn(limit)} 积分"
            if today_cr > 0:
                summary += f" · 今日 {_fmt_credits_cn(today_cr)}"
            if rem_pct is not None:
                sub_windows.append({
                    "id": "calendarMonth" if use_cal_month else period,
                    "label": f"{period_lbl}积分包",
                    "usedPercent": used_pct,
                    "remainingPercent": rem_pct,
                    "detail": f"已用 {_fmt_credits_cn(used)} / {_fmt_credits_cn(limit)} · 余 {_fmt_credits_cn(rem_val or 0)}",
                })
            if week_cr > 0:
                sub_windows.append({
                    "id": "weekInfo",
                    "label": "近 7 天消耗",
                    "usedPercent": round(max(0.0, min(100.0, (week_cr / limit) * 100.0)), 1) if limit > 0 else 0.0,
                    "remainingPercent": round(max(0.0, min(100.0, (1.0 - week_cr / limit) * 100.0)), 1) if limit > 0 else 100.0,
                    "detail": f"近 7 天 {_fmt_credits_cn(week_cr)} · 今日 {_fmt_credits_cn(today_cr)} 积分",
                })
            basis_note = "已合并桌面端 + CLI 实测积分；点击「校准余量」可对齐官方剩余积分"
            return {
                "source": source,
                "sourceLabel": source_label,
                "remainingPercent": rem_pct,
                "usedPercent": used_pct,
                "remaining": rem_val,
                "summary": summary,
                "presetId": preset_id,
                "presets": presets,
                "used": used,
                "limit": limit,
                "unit": unit,
                "period": period,
                "windows": sub_windows,
                "calibrated": False,
                "calibration": {},
                "basisNote": basis_note,
                "detectedTier": detected_tier,
            }

        # Token-based agents (weighted dual-window when configured)
        week_bucket = u.get(period) or {}
        used_week = _tok_val(week_bucket)
        period_lbl = "今日" if period == "day" else ("本月" if period == "month" else "本周")
        week_ratio = (used_week / limit) if limit > 0 else 0.0
        week_used_pct = round(max(0.0, min(100.0, week_ratio * 100.0)), 1)
        week_rem_pct = round(max(0.0, min(100.0, (1.0 - week_ratio) * 100.0)), 1)
        tok_tag = "加权" if is_weighted else "tok"
        sub_windows.append({
            "id": period,
            "label": f"{period_lbl}窗口",
            "usedPercent": week_used_pct,
            "remainingPercent": week_rem_pct,
            "detail": f"{_fmt_tokens_cn(used_week)} / {_fmt_tokens_cn(limit)} {tok_tag}",
        })

        eff_used = used_week
        eff_limit = limit
        eff_period = period
        five_h_limit = float(chosen.get("five_hour_limit") or 0.0) if source != "custom" else 0.0
        five_h_calls_limit = float(chosen.get("five_hour_calls") or 0.0) if source != "custom" else 0.0
        five_h_bucket = u.get("fiveHour")
        eff_5h_lim = five_h_limit

        if five_h_limit > 0 and isinstance(five_h_bucket, dict):
            used_5h = _tok_val(five_h_bucket)
            calls_5h = float(five_h_bucket.get("calls") or 0.0)
            capped_note = ""
            if sig.get("within5h") and not sig.get("resumedAfter429") and used_5h > 0:
                new_lim = min(eff_5h_lim, max(used_5h * 1.05, 1_000_000.0))
                if new_lim < eff_5h_lim:
                    eff_5h_lim = new_lim
                    capped_note = "（已按近 5h 实测触限校准）"
            tok_ratio_5h = used_5h / eff_5h_lim if eff_5h_lim > 0 else 0.0
            call_ratio_5h = (calls_5h / five_h_calls_limit) if five_h_calls_limit > 0 else 0.0
            ratio_5h = max(tok_ratio_5h, call_ratio_5h)
            used_5h_pct = round(max(0.0, min(100.0, ratio_5h * 100.0)), 1)
            rem_5h_pct = round(max(0.0, min(100.0, (1.0 - ratio_5h) * 100.0)), 1)
            detail_5h = f"{_fmt_tokens_cn(used_5h)} / {_fmt_tokens_cn(eff_5h_lim)} {tok_tag}"
            if five_h_calls_limit > 0:
                detail_5h += f" · {int(calls_5h)}/{int(five_h_calls_limit)} 次"
            detail_5h += capped_note
            sub_windows.insert(0, {
                "id": "fiveHour",
                "label": "5 小时窗口",
                "usedPercent": used_5h_pct,
                "remainingPercent": rem_5h_pct,
                "detail": detail_5h,
            })

        tightest = min(sub_windows, key=lambda w: float(w["remainingPercent"]))
        rem_pct = float(tightest["remainingPercent"])
        used_pct = float(tightest["usedPercent"])
        if tightest["id"] == "fiveHour":
            eff_used = _tok_val(five_h_bucket or {})
            eff_limit = eff_5h_lim
            eff_period = "fiveHour"
            summary = f"5h {_fmt_tokens_cn(eff_used)} / {_fmt_tokens_cn(eff_limit)} {tok_tag}"
            if five_h_calls_limit > 0 and isinstance(five_h_bucket, dict):
                summary += f" · {int(five_h_bucket.get('calls') or 0)}/{int(five_h_calls_limit)} 次"
        else:
            summary = f"{period_lbl} {_fmt_tokens_cn(used_week)} / {_fmt_tokens_cn(limit)} {tok_tag}"
        summary += _cache_hit_suffix(week_bucket)

        if is_weighted:
            basis_note = "按 5h/7d 加权 Token 双窗口（缓存 0.1x / 输出 4x）估算，点「校准余量」可对齐官方数值"
            if detected_tier and not selected_id:
                basis_note = f"已从桌面端日志识别为 {detected_tier.upper()} 档位 · " + basis_note
            if sig.get("resumedAfter429") and sig.get("resumeLocalTimeText"):
                basis_note = f"检测到 {sig['resumeLocalTimeText']} 额度已唤醒恢复（充值卡/窗口释放），已解除此前触限压顶 · " + basis_note
        else:
            basis_note = "基于本地 Token 消耗与预设上限估算"

        return {
            "source": source,
            "sourceLabel": source_label,
            "remainingPercent": rem_pct,
            "usedPercent": used_pct,
            "remaining": None,
            "summary": summary,
            "presetId": preset_id,
            "presets": presets,
            "used": eff_used,
            "limit": eff_limit,
            "unit": unit,
            "period": eff_period,
            "windows": sub_windows,
            "calibrated": False,
            "calibration": {},
            "basisNote": basis_note,
            "detectedTier": detected_tier,
        }

    # Priority 3: Check active user calibration anchor
    cal_raw = b.get("calibration") if isinstance(b.get("calibration"), dict) else {}
    cal_result: Optional[Dict[str, Any]] = None
    if cal_raw and cal_raw.get("mode") in ("credits", "percent"):
        cal_mode = str(cal_raw.get("mode"))
        reset_dt = _parse_iso_utc(cal_raw.get("reset_at"))
        expired = bool(reset_dt is not None and now_utc >= reset_dt)
        anchor_dt = _parse_iso_utc(cal_raw.get("anchor_at"))

        if cal_mode == "credits" and not expired:
            all_credits = float((u.get("all") or {}).get("credits") or 0.0)
            base_credits = float(cal_raw.get("baseline_all_credits") or 0.0)
            anchor_rem = max(0.0, float(cal_raw.get("anchor_remaining") or 0.0))
            preset_lim = float((matched_preset or {}).get("limit") or 0.0)
            anchor_lim = float(cal_raw.get("anchor_limit") or 0.0)
            delta = max(0.0, all_credits - base_credits)
            rem_val = max(0.0, anchor_rem - delta)
            lim_val = max(anchor_lim or preset_lim or anchor_rem, rem_val, 1.0)
            rem_pct = round(max(0.0, min(100.0, (rem_val / lim_val) * 100.0)), 1)
            used_pct = round(max(0.0, min(100.0, 100.0 - rem_pct)), 1)
            today_cr = float((u.get("today") or {}).get("credits") or 0.0)
            sub_w = [
                {
                    "id": "calibratedCredits",
                    "label": "校准积分余量",
                    "usedPercent": used_pct,
                    "remainingPercent": rem_pct,
                    "detail": f"余 {_fmt_credits_cn(rem_val)} / {_fmt_credits_cn(lim_val)}（校准后已扣 {_fmt_credits_cn(delta)}）",
                }
            ]
            if today_cr > 0:
                sub_w.append({
                    "id": "todayCredits",
                    "label": "今日消耗",
                    "usedPercent": round(max(0.0, min(100.0, (today_cr / lim_val) * 100.0)), 1),
                    "remainingPercent": round(max(0.0, min(100.0, (1.0 - today_cr / lim_val) * 100.0)), 1),
                    "detail": f"今日 {_fmt_credits_cn(today_cr)} 积分",
                })
            cal_result = {
                "source": "calibrated",
                "sourceLabel": "已校准追踪",
                "remainingPercent": rem_pct,
                "usedPercent": used_pct,
                "remaining": round(rem_val, 2),
                "summary": f"余 {_fmt_credits_cn(rem_val)} / {_fmt_credits_cn(lim_val)} 积分（校准后 -{_fmt_credits_cn(delta)}）",
                "presetId": preset_id,
                "presets": presets,
                "used": round(max(0.0, lim_val - rem_val), 2),
                "limit": lim_val,
                "unit": "credits",
                "period": "month",
                "windows": sub_w,
                "calibrated": True,
                "calibration": dict(cal_raw),
                "basisNote": "基于官方余量锚点 + 桌面端/CLI 增量积分精确扣减",
                "detectedTier": detected_tier,
            }
        elif cal_mode == "percent" and not expired:
            win_name = str(cal_raw.get("window") or "fiveHour")
            win_dur = _calibration_window_duration_sec(win_name)
            if anchor_dt is not None and (now_utc - anchor_dt).total_seconds() >= win_dur:
                expired = True
            if not expired:
                all_eff = compute_effective_tokens(u.get("all") or {}, weights)
                base_eff = float(cal_raw.get("baseline_all_effective") or 0.0)
                delta_eff = max(0.0, all_eff - base_eff)
                preset_cap = float(
                    (matched_preset or {}).get("five_hour_limit")
                    if win_name == "fiveHour"
                    else (matched_preset or {}).get("limit")
                    or 0.0
                )
                learned_cap = float(cal_raw.get("learned_window_capacity") or 0.0)
                cap = learned_cap if learned_cap > 0 else (preset_cap if preset_cap > 0 else 50_000_000.0)
                anchor_rem_pct = max(0.0, min(100.0, float(cal_raw.get("anchor_remaining") or 0.0)))
                delta_pct = (delta_eff / cap) * 100.0 if cap > 0 else 0.0
                cal_rem_pct = round(max(0.0, min(100.0, anchor_rem_pct - delta_pct)), 1)
                cal_used_pct = round(max(0.0, min(100.0, 100.0 - cal_rem_pct)), 1)

                base_plan = _build_plan_result()
                sub_w = []
                replaced = False
                win_label = "5 小时窗口" if win_name == "fiveHour" else ("本周窗口" if win_name == "week" else "校准窗口")
                for w in base_plan.get("windows") or []:
                    if w.get("id") == win_name:
                        sub_w.append({
                            "id": win_name,
                            "label": f"{win_label}（已校准）",
                            "usedPercent": cal_used_pct,
                            "remainingPercent": cal_rem_pct,
                            "detail": f"校准后新增 {_fmt_tokens_cn(delta_eff)} 加权 · 估算 -{delta_pct:.1f}%"
                            + (" · 已自学习容量" if learned_cap > 0 else ""),
                        })
                        replaced = True
                    else:
                        sub_w.append(w)
                if not replaced:
                    sub_w.insert(0, {
                        "id": win_name,
                        "label": f"{win_label}（已校准）",
                        "usedPercent": cal_used_pct,
                        "remainingPercent": cal_rem_pct,
                        "detail": f"校准后新增 {_fmt_tokens_cn(delta_eff)} 加权 · 估算 -{delta_pct:.1f}%",
                    })
                tightest = min(sub_w, key=lambda w: float(w["remainingPercent"]))
                cal_result = {
                    "source": "calibrated",
                    "sourceLabel": "已校准追踪",
                    "remainingPercent": float(tightest["remainingPercent"]),
                    "usedPercent": float(tightest["usedPercent"]),
                    "remaining": None,
                    "summary": f"{win_label}余 {cal_rem_pct:g}%（校准后 -{_fmt_tokens_cn(delta_eff)} 加权）",
                    "presetId": preset_id,
                    "presets": presets,
                    "used": delta_eff,
                    "limit": cap,
                    "unit": "tokens",
                    "period": win_name,
                    "windows": sub_w,
                    "calibrated": True,
                    "calibration": dict(cal_raw),
                    "basisNote": "基于官方余量锚点 + 加权 Token 增量扣减（窗口重置后自动恢复估算）",
                    "detectedTier": detected_tier,
                }

    base_out = cal_result if cal_result is not None else _build_plan_result()

    # Priority 2: Active 429 / observed rate-limit block overrides headline & 5h window
    # (unless a newer user calibration anchor was recorded after the last 429)
    cal_newer_than_429 = False
    if cal_result is not None:
        cal_anchor_dt = _parse_iso_utc(cal_raw.get("anchor_at"))
        last_429_dt = _parse_iso_utc(sig.get("last429At"))
        if cal_anchor_dt is not None and (last_429_dt is None or cal_anchor_dt > last_429_dt):
            cal_newer_than_429 = True
    observed_block = (
        (bool(sig.get("activeBlock")) and not cal_newer_than_429)
        or _is_rate_limit_cooldown_active(b, now_utc)
    )
    if observed_block:
        wins_copy = [dict(w) for w in (base_out.get("windows") or [])]
        updated_5h = False
        reason_txt = (
            f"实测 {sig.get('localTimeText') or '近期'} 触发 429 限流"
            if sig.get("activeBlock")
            else "实测触发 429/限流冷却"
        )
        for w in wins_copy:
            if w.get("id") == "fiveHour":
                w["usedPercent"] = 100.0
                w["remainingPercent"] = 0.0
                w["detail"] = reason_txt
                updated_5h = True
                break
        if not updated_5h:
            wins_copy.insert(0, {
                "id": "fiveHour",
                "label": "5 小时窗口",
                "usedPercent": 100.0,
                "remainingPercent": 0.0,
                "detail": reason_txt,
            })
        return {
            **base_out,
            "source": "observed_limit",
            "sourceLabel": "实测触限",
            "remainingPercent": 0.0,
            "usedPercent": 100.0,
            "summary": f"{reason_txt}，等待窗口释放",
            "windows": wins_copy,
            "basisNote": reason_txt + "（来自本地运行日志/冷却信号，未读取任何凭据）",
        }

    return base_out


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
        is_prio = bool(b.get("priority_dispatch", False))
        prio_ord = int(b.get("priority_order") or 999) if is_prio else 999999
        tier = 0 if (is_prio or status == "ready") else 1
        eff_score = 0 if is_prio else -score
        candidates.append((
            0 if is_prio else 1,
            prio_ord,
            tier,
            eff_score,
            rank_map.get(aid, 99),
            active_counts.get(aid, 0),
            today_tok,
            aid,
        ))

    candidates.sort()
    return [c[7] for c in candidates[:safe_count]]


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
            windows = _normalize_official_windows(agy_windows, now_utc)
        else:
            windows = _normalize_official_windows(list(usage.get("windows") or []), now_utc)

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

        sig = quota_signals.collect_local_quota_signals(aid, usage=usage, now=now_utc)
        quota = compute_agent_quota(aid, usage, windows, b, now=now_utc, signals=sig)
        cost_est = pricing.estimate_usage_cost(aid, usage, models_info.get("currentSpec") or models_info.get("currentModel") or "")
        pace = pricing.compute_agent_pace(aid, quota, usage, windows, now=now_utc)
        est_today_usd += float(cost_est.get("todayUSD") or 0.0)
        est_week_usd += float(cost_est.get("weekUSD") or 0.0)

        is_prio = bool(b.get("priority_dispatch", False)) and tier == "active"
        prio_ord = int(b.get("priority_order") or 0) if is_prio else 0
        prio_bypass = ""
        if is_prio:
            if health_status == "cooldown":
                prio_bypass = "冷却暂避"
            elif health_status == "disabled":
                prio_bypass = "已停用"
            elif health_status == "unavailable":
                prio_bypass = "未就绪"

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
                "priorityDispatch": is_prio,
                "priorityOrder": prio_ord,
                "priorityBypassReason": prio_bypass,
                "cli": cli_info,
                "budget": {**b, "cooldown_active": cooldown_active},
                "models": {
                    "currentModel": models_info["currentModel"],
                    "currentEffort": models_info["currentEffort"],
                    "currentContext": models_info.get("currentContext", ""),
                    "currentAdvisor": models_info.get("currentAdvisor", ""),
                    "defaultAdvisor": models_info.get("defaultAdvisor", ""),
                    "supportsAdvisor": bool(models_info.get("supportsAdvisor", False)),
                    "advisorOptions": models_info.get("advisorOptions") or [],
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
    priority_active = sorted(
        [a for a in agents_out if a.get("priorityDispatch") and not a.get("priorityBypassReason")],
        key=lambda x: (int(x.get("priorityOrder") or 999), x["id"]),
    )
    priority_bypassed = sorted(
        [a for a in agents_out if a.get("priorityDispatch") and a.get("priorityBypassReason")],
        key=lambda x: (int(x.get("priorityOrder") or 999), x["id"]),
    )
    routing_tips: List[str] = []
    if priority_active:
        routing_tips.append(
            f"★ 强制优先派发：{' → '.join(a['shortName'] for a in priority_active)}"
        )
    if priority_bypassed:
        routing_tips.append(
            f"优先成员暂避：{'、'.join(a['shortName'] + '(' + a['priorityBypassReason'] + ')' for a in priority_bypassed)}"
        )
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
        "routing": {
            "recommended": recommended,
            "tips": routing_tips,
            "priorityAgents": [a["id"] for a in priority_active],
            "priorityBypassed": [
                {"id": a["id"], "name": a["shortName"], "reason": a["priorityBypassReason"]}
                for a in priority_bypassed
            ],
        },
        "watchdog": watchdog_summary,
    }
