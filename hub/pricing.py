"""Offline USD cost estimator and burn-rate / quota exhaustion pace calculator."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

# Public reference pricing in USD per 1M tokens: (input, cached_read, cache_write, output).
# Estimates only — never represented as official vendor billing.
MODEL_PRICING_USD_PER_1M: Dict[str, Tuple[float, float, float, float]] = {
    "claude-opus-4-6": (15.0, 1.5, 18.75, 75.0),
    "claude-sonnet-4-6": (3.0, 0.3, 3.75, 15.0),
    "claude-sonnet-4-5": (3.0, 0.3, 3.75, 15.0),
    "claude-haiku-4-5": (0.8, 0.08, 1.0, 4.0),
    "gpt-6.3-astra": (5.0, 0.5, 5.0, 20.0),
    "gpt-5": (2.5, 0.25, 2.5, 15.0),
    "gpt-4o": (2.5, 1.25, 2.5, 10.0),
    "o3": (10.0, 2.5, 10.0, 40.0),
    "gemini-2.5-pro": (1.25, 0.31, 1.25, 10.0),
    "gemini-2.5-flash": (0.15, 0.0375, 0.15, 0.6),
    "glm-5.4": (1.0, 0.2, 1.0, 3.2),
    "glm-5.3": (0.8, 0.16, 0.8, 2.8),
    "glm-5.3-flash": (0.15, 0.03, 0.15, 0.6),
    "kimi-k3.1-pro": (0.8, 0.16, 0.8, 2.8),
    "kimi-k3.2-flash": (0.2, 0.04, 0.2, 0.8),
    "kimi-k3-2": (0.7, 0.14, 0.7, 2.4),
    "minimax/minimax-m4": (0.7, 0.14, 0.7, 2.2),
    "minimax-m4": (0.7, 0.14, 0.7, 2.2),
    "minimax/minimax-m3": (0.5, 0.1, 0.5, 1.6),
    "minimax/minimax-m3.1-flash": (0.15, 0.03, 0.15, 0.6),
    "minimax/deepseek-flash": (0.2, 0.04, 0.2, 0.8),
    "deepseek-v4-pro": (0.55, 0.14, 0.55, 2.19),
    "deepseek-v4.1-flash": (0.2, 0.04, 0.2, 0.8),
    "deepseek": (0.55, 0.14, 0.55, 2.19),
    "qwen4-max": (1.2, 0.24, 1.2, 3.6),
    "step-5": (0.6, 0.12, 0.6, 2.0),
    "hy4std": (0.5, 0.1, 0.5, 1.8),
    "hy4flash": (0.15, 0.03, 0.15, 0.5),
    "sonnet": (3.0, 0.3, 3.75, 15.0),
}

PROVIDER_DEFAULT_PRICING: Dict[str, Tuple[float, float, float, float]] = {
    "antigravity": (1.25, 0.31, 1.25, 10.0),
    "claude": (3.0, 0.3, 3.75, 15.0),
    "codex": (2.5, 0.5, 2.5, 12.0),
    "zcode": (0.8, 0.16, 0.8, 2.8),
    "workbuddy": (0.8, 0.16, 0.8, 2.8),
    "minimax": (0.5, 0.1, 0.5, 1.6),
    "qoder": (0.8, 0.16, 0.8, 2.8),
    "gemini": (1.25, 0.31, 1.25, 10.0),
    "aider": (3.0, 0.3, 3.75, 15.0),
    "opencode": (2.5, 0.3, 2.5, 12.0),
    "ollama": (0.0, 0.0, 0.0, 0.0),
}

# Cheapest recommended model spec and blended USD per 1M tokens for economy background routing.
ECONOMY_MODEL_SPECS: Dict[str, Tuple[str, float]] = {
    "ollama": ("qwen2.5-coder:7b", 0.0),
    "gemini": ("gemini-2.5-flash", 0.25),
    "minimax": ("minimax/MiniMax-M3.1-Flash", 0.25),
    "zcode": ("GLM-5.3-Flash", 0.25),
    "workbuddy": ("glm-5.3-flash", 0.25),
    "qoder": ("Fast", 0.5),
    "claude": ("claude-haiku-4-5", 1.4),
    "codex": ("", 3.5),
    "aider": ("", 2.0),
    "opencode": ("", 2.0),
}

DISCLAIMER_CN = "基于公开模型单价估算，非厂商官方账单"


def estimate_blended_rate(agent_id: str, model_spec: str = "") -> float:
    """Returns blended USD per 1M tokens (70% uncached input / 30% output approximation)."""
    aid = str(agent_id or "").strip().lower()
    if not model_spec and aid in ECONOMY_MODEL_SPECS:
        return float(ECONOMY_MODEL_SPECS[aid][1])
    if aid == "ollama":
        return 0.0
    rate, _ = _lookup_rate(aid, model_spec)
    r_in, _, _, r_out = rate
    return round(r_in * 0.7 + r_out * 0.3, 4)


def economy_model_for(agent_id: str) -> Tuple[str, float]:
    """Returns (cheapest_model_spec, blended_usd_per_1m) for a given provider."""
    aid = str(agent_id or "").strip().lower()
    if aid in ECONOMY_MODEL_SPECS:
        return ECONOMY_MODEL_SPECS[aid]
    return "", estimate_blended_rate(aid, "")


def estimate_message_cost_usd(
    agent_id: str,
    model_spec: str,
    prompt_chars: int,
    output_chars: int,
) -> float:
    """Lightweight rough USD estimate (~4 chars/token) for economy companion budget tracking."""
    aid = str(agent_id or "").strip().lower()
    if aid == "ollama":
        return 0.0
    rate, _ = _lookup_rate(aid, model_spec)
    r_in, _, _, r_out = rate
    in_tok = max(0, int(prompt_chars)) / 4.0
    out_tok = max(0, int(output_chars)) / 4.0
    return round(((in_tok * r_in) + (out_tok * r_out)) / 1_000_000.0, 6)


def _strip_model_spec(model_spec: str) -> str:
    raw = (model_spec or "").strip()
    if "+" in raw:
        raw = raw.split("+", 1)[0]
    if "@" in raw:
        raw = raw.rsplit("@", 1)[0]
    if "$" in raw:
        raw = raw.split("$", 1)[0]
    return raw.strip().lower()


def _lookup_rate(agent_id: str, model_spec: str) -> Tuple[Tuple[float, float, float, float], str]:
    key = _strip_model_spec(model_spec)
    if key:
        if key in MODEL_PRICING_USD_PER_1M:
            return MODEL_PRICING_USD_PER_1M[key], key
        if "/" in key:
            short = key.split("/", 1)[1]
            if short in MODEL_PRICING_USD_PER_1M:
                return MODEL_PRICING_USD_PER_1M[short], short
        for model_key, rate in MODEL_PRICING_USD_PER_1M.items():
            if model_key in key or key in model_key:
                return rate, model_key
    return PROVIDER_DEFAULT_PRICING.get(agent_id, (1.0, 0.2, 1.0, 4.0)), (key or f"{agent_id}-default")


def _bucket_cost(bucket: Dict[str, Any], rate: Tuple[float, float, float, float]) -> float:
    reported = float(bucket.get("costUSD") or 0.0)
    if reported > 0:
        return round(reported, 4)
    inp = float(bucket.get("input") or 0.0)
    cached = float(bucket.get("cached") or 0.0)
    cwrite = float(bucket.get("cacheWrite") or 0.0)
    out = float(bucket.get("output") or 0.0)
    unspec = float(bucket.get("unspecified") or 0.0)
    r_in, r_cached, r_cw, r_out = rate
    usd = (
        (inp * r_in)
        + (cached * r_cached)
        + (cwrite * r_cw)
        + (out * r_out)
        + (unspec * ((r_in + r_out) * 0.5))
    ) / 1_000_000.0
    return round(usd, 4)


def estimate_usage_cost(agent_id: str, usage: Dict[str, Any], model_spec: str = "") -> Dict[str, Any]:
    """Estimates USD equivalent cost for today/week/month/all usage buckets."""
    rate, model_used = _lookup_rate(agent_id, model_spec)
    u = usage or {}
    return {
        "todayUSD": _bucket_cost(u.get("today") or {}, rate),
        "weekUSD": _bucket_cost(u.get("week") or {}, rate),
        "monthUSD": _bucket_cost(u.get("month") or {}, rate),
        "allUSD": _bucket_cost(u.get("all") or {}, rate),
        "modelUsed": model_used,
        "currency": "USD",
        "isEstimated": True,
        "disclaimer": DISCLAIMER_CN,
    }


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


def _fmt_eta_hours(hours: float) -> str:
    if hours < 1.0:
        return f"{max(1, int(hours * 60))} 分钟"
    if hours < 48.0:
        return f"{hours:.1f} 小时".replace(".0 小时", " 小时")
    return f"{hours / 24.0:.1f} 天".replace(".0 天", " 天")


def _fmt_countdown_sec(sec: float) -> str:
    s = max(0, int(sec))
    if s >= 86400:
        d, rem = divmod(s, 86400)
        h = rem // 3600
        return f"{d}d{h}h"
    if s >= 3600:
        h, rem = divmod(s, 3600)
        m = rem // 60
        return f"{h}h{m:02d}m"
    m = max(1, s // 60)
    return f"{m}m"


def _status_from_eta(eta_hours: Optional[float], projected_pct: Optional[float]) -> str:
    if eta_hours is not None:
        if eta_hours <= 6.0:
            return "critical"
        if eta_hours <= 24.0:
            return "hot"
    if projected_pct is not None:
        if projected_pct >= 120.0:
            return "hot"
        if projected_pct >= 85.0:
            return "elevated"
    return "calm"


def compute_agent_pace(
    agent_id: str,
    quota: Dict[str, Any],
    usage: Dict[str, Any],
    windows: List[Dict[str, Any]],
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Computes burn-rate, projected utilization, and reset/exhaustion ETA."""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    source = str((quota or {}).get("source") or "")

    # Active observed 429 limit block
    if source == "observed_limit":
        return {
            "kind": "observed_limit",
            "paceMultiplier": None,
            "dailyBurnRate": None,
            "projectedPeriodPct": 100.0,
            "etaHours": 0.0,
            "resetCountdownText": "",
            "etaText": "已触发限流，等待 5h 窗口释放",
            "shortLabel": "实测触限",
            "status": "critical",
        }

    # Official live window pace (e.g., Codex / Antigravity)
    if source == "official" and windows:
        valid = [w for w in windows if w.get("usedPercent") is not None]
        if valid:
            # Handle all-expired windows cleanly
            if all(bool(w.get("expiredReset")) or (_parse_iso_utc(w.get("resetsAt")) is not None and _parse_iso_utc(w.get("resetsAt")) <= ref_now) for w in valid):
                return {
                    "kind": "official_window",
                    "paceMultiplier": 0.0,
                    "dailyBurnRate": None,
                    "projectedPeriodPct": 0.0,
                    "etaHours": None,
                    "resetCountdownText": "",
                    "etaText": "窗口已重置，待下次调用同步",
                    "shortLabel": "已重置",
                    "status": "calm",
                }
            worst = max(valid, key=lambda w: float(w.get("usedPercent") or 0.0))
            used_pct = float(worst.get("usedPercent") or 0.0)
            label = str(worst.get("label") or "")
            resets_dt = _parse_iso_utc(worst.get("resetsAt"))
            if resets_dt and resets_dt > ref_now:
                left_sec = (resets_dt - ref_now).total_seconds()
                win_total_sec = 7 * 86400.0 if ("周" in label or "week" in label.lower() or "7" in label) else 5 * 3600.0
                if left_sec > win_total_sec:
                    win_total_sec = max(win_total_sec, left_sec)
                elapsed_sec = max(60.0, win_total_sec - left_sec)
                elapsed_pct = max(0.01, (elapsed_sec / win_total_sec) * 100.0)
                pace_mult = round(used_pct / elapsed_pct, 2)
                rem_pct = max(0.0, 100.0 - used_pct)
                rate_per_hr = used_pct / max(0.05, elapsed_sec / 3600.0)
                eta_hours = round(rem_pct / rate_per_hr, 1) if rate_per_hr > 0.01 and rem_pct > 0 else None
                reset_txt = _fmt_countdown_sec(left_sec)
                status = (
                    "critical" if used_pct >= 90 or (eta_hours is not None and eta_hours <= 1.0)
                    else "hot" if pace_mult >= 1.5
                    else "elevated" if pace_mult >= 1.1
                    else "calm"
                )
                return {
                    "kind": "official_window",
                    "paceMultiplier": pace_mult,
                    "dailyBurnRate": None,
                    "projectedPeriodPct": round(pace_mult * 100.0, 1),
                    "etaHours": eta_hours,
                    "resetCountdownText": reset_txt,
                    "etaText": f"消耗节奏 {pace_mult:g}x · {reset_txt} 后重置",
                    "shortLabel": f"{reset_txt}后重置",
                    "status": status,
                }
            status = "critical" if used_pct >= 90 else ("hot" if used_pct >= 75 else "elevated" if used_pct >= 50 else "calm")
            return {
                "kind": "official_window",
                "paceMultiplier": None,
                "dailyBurnRate": None,
                "projectedPeriodPct": round(used_pct, 1),
                "etaHours": None,
                "resetCountdownText": str(worst.get("resetsAtText") or ""),
                "etaText": f"当前窗口已用 {used_pct:g}%",
                "shortLabel": f"已用 {used_pct:g}%",
                "status": status,
            }

    # Plan / custom / calibrated budget burn rate
    limit = float((quota or {}).get("limit") or 0.0)
    used = float((quota or {}).get("used") or 0.0)
    unit = str((quota or {}).get("unit") or "tokens")
    period = str((quota or {}).get("period") or "week")
    if limit <= 0 or unit == "percent":
        return {
            "kind": "none",
            "paceMultiplier": None,
            "dailyBurnRate": None,
            "projectedPeriodPct": None,
            "etaHours": None,
            "resetCountdownText": "",
            "etaText": "暂无速率数据",
            "shortLabel": "",
            "status": "calm",
        }

    u = usage or {}
    field = "credits" if unit == "credits" else "total"
    today_v = float((u.get("today") or {}).get(field) or 0.0)
    week_v = float((u.get("week") or {}).get(field) or 0.0)
    week_daily = week_v / 7.0
    daily_burn = (today_v * 0.6 + week_daily * 0.4) if today_v > 0 else week_daily

    # Use quota.remaining directly when calibrated (e.g. credits anchor)
    q_rem = (quota or {}).get("remaining")
    if q_rem is not None:
        remaining = max(0.0, float(q_rem))
    elif (quota or {}).get("source") == "calibrated" and (quota or {}).get("remainingPercent") is not None:
        remaining = max(0.0, limit * (float((quota or {}).get("remainingPercent") or 0.0) / 100.0))
    else:
        remaining = max(0.0, limit - used)

    if period == "fiveHour":
        fh_b = u.get("fiveHour") or {}
        if unit == "credits":
            fh_v = float(fh_b.get("credits") or 0.0)
        else:
            fh_v = float(fh_b.get("input") or 0.0) + float(fh_b.get("cached") or 0.0) * 0.1 + float(fh_b.get("cacheWrite") or 0.0) * 1.25 + float(fh_b.get("output") or 0.0) * 4.0
            if fh_v <= 0:
                fh_v = float(fh_b.get("total") or 0.0)
        if remaining <= 0:
            return {
                "kind": "plan_budget",
                "paceMultiplier": None,
                "dailyBurnRate": round(fh_v * 4.8, 2),
                "projectedPeriodPct": 100.0,
                "etaHours": 0.0,
                "resetCountdownText": "",
                "etaText": "5h 窗口已接近上限",
                "shortLabel": "5h 触顶",
                "status": "critical",
            }
        hourly_burn = fh_v / 5.0
        if hourly_burn <= 0:
            return {
                "kind": "plan_budget",
                "paceMultiplier": 0.0,
                "dailyBurnRate": 0.0,
                "projectedPeriodPct": round((used / limit) * 100.0, 1),
                "etaHours": None,
                "resetCountdownText": "",
                "etaText": "5h 速率平稳",
                "shortLabel": "5h 平稳",
                "status": "calm",
            }
        eta_hours = round(remaining / hourly_burn, 1)
        projected_pct = round((fh_v / limit) * 100.0, 1)
        eta_txt = (
            f"5h 窗口充裕（预计 {projected_pct:g}%）"
            if eta_hours > 24.0
            else f"按当前 5h 速率约 {_fmt_eta_hours(eta_hours)}后触顶"
        )
        short_lbl = "5h 充裕" if eta_hours > 24.0 else f"约{_fmt_eta_hours(eta_hours)}触顶"
        return {
            "kind": "plan_budget",
            "paceMultiplier": round(fh_v / limit, 2),
            "dailyBurnRate": round(hourly_burn * 24.0, 2),
            "projectedPeriodPct": projected_pct,
            "etaHours": eta_hours,
            "resetCountdownText": "",
            "etaText": eta_txt,
            "shortLabel": short_lbl,
            "status": _status_from_eta(eta_hours, projected_pct),
        }

    period_days = 1.0 if period == "day" else (30.0 if period == "month" else 7.0)
    if daily_burn <= 0:
        return {
            "kind": "plan_budget",
            "paceMultiplier": 0.0,
            "dailyBurnRate": 0.0,
            "projectedPeriodPct": round((used / limit) * 100.0, 1),
            "etaHours": None,
            "resetCountdownText": "",
            "etaText": "速率平稳，近期无显著消耗",
            "shortLabel": "速率平稳",
            "status": "calm",
        }

    projected_pct = round(((daily_burn * period_days) / limit) * 100.0, 1)
    if remaining <= 0:
        return {
            "kind": "plan_budget",
            "paceMultiplier": round((daily_burn * period_days) / limit, 2),
            "dailyBurnRate": round(daily_burn, 2),
            "projectedPeriodPct": projected_pct,
            "etaHours": 0.0,
            "resetCountdownText": "",
            "etaText": "已触及本周期预算上限",
            "shortLabel": "已触顶",
            "status": "critical",
        }

    eta_hours = round((remaining / daily_burn) * 24.0, 1)
    if eta_hours > period_days * 24.0 * 1.5:
        eta_txt = f"速率平稳，周期内充裕（预计 {projected_pct:g}%）"
        short_lbl = "周期充裕"
    else:
        eta_txt = f"按当前速率约 {_fmt_eta_hours(eta_hours)}后触顶"
        short_lbl = f"约{_fmt_eta_hours(eta_hours)}触顶"

    return {
        "kind": "plan_budget",
        "paceMultiplier": round((daily_burn * period_days) / limit, 2),
        "dailyBurnRate": round(daily_burn, 2),
        "projectedPeriodPct": projected_pct,
        "etaHours": eta_hours,
        "resetCountdownText": "",
        "etaText": eta_txt,
        "shortLabel": short_lbl,
        "status": _status_from_eta(eta_hours, projected_pct),
    }
