"""Strictly read-only local quota signals (zero credential/auth access, 20s TTL cache)."""

from __future__ import annotations

import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

_CACHE_LOCK = threading.Lock()
_CACHE: Dict[Tuple[str, str], Tuple[float, Dict[str, Any]]] = {}
_CACHE_TTL = 20.0

_RUNTIME_LOG_DATE_RE = re.compile(r"runtime-(\d{4})(\d{2})(\d{2})(\d{2})\.log$")
_LINE_TIME_RE = re.compile(r"^\[(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?\]")
_ZCODE_LEVEL_RE = re.compile(r'\\?"level\\?"\s*:\s*\\?"(lite|pro|max)\\?"', re.IGNORECASE)
_SENSITIVE_MARKERS = ("access_token", "refresh_token", "authorization", "api_key", "secret", "password", "cookie")


def _parse_iso_utc(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _tail_lines(path: Path, max_bytes: int = 512 * 1024) -> list:
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            data = fh.read()
        return data.decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []


def get_minimax_limit_signal(
    home: Optional[Path] = None,
    now: Optional[datetime] = None,
    last_used_iso: Optional[str] = None,
) -> Dict[str, Any]:
    """Reads recent MiniMax observability logs for real HTTP 429 `usage_limit` and wake/resume events."""
    base_home = Path(home).expanduser() if home is not None else Path.home()
    log_dir = base_home / ".minimax" / "v2" / "observability" / "logs"
    empty = {
        "hasSignal": False,
        "last429At": None,
        "lastResumeAt": None,
        "within5h": False,
        "activeBlock": False,
        "resumedAfter429": False,
        "localTimeText": "",
        "resumeLocalTimeText": "",
    }
    if not log_dir.is_dir():
        return empty

    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff_ts = ref_now.timestamp() - 5 * 3600

    candidates = []
    try:
        for p in log_dir.glob("runtime-*.log"):
            try:
                st = p.stat()
            except OSError:
                continue
            if st.st_mtime >= cutoff_ts:
                candidates.append((st.st_mtime, p))
    except OSError:
        return empty

    if not candidates:
        return empty
    candidates.sort(key=lambda item: item[0], reverse=True)

    latest_dt: Optional[datetime] = None
    latest_local_txt = ""
    latest_resume_dt: Optional[datetime] = None
    latest_resume_txt = ""
    local_tz = datetime.now().astimezone().tzinfo

    for _, log_path in candidates[:3]:
        m_fn = _RUNTIME_LOG_DATE_RE.search(log_path.name)
        if not m_fn:
            continue
        year, month, day = int(m_fn.group(1)), int(m_fn.group(2)), int(m_fn.group(3))
        lines = _tail_lines(log_path, max_bytes=2 * 1024 * 1024)
        found_429_in_file = False
        found_resume_in_file = False
        for line in reversed(lines):
            if found_429_in_file and found_resume_in_file:
                break
            ll = line.lower()
            is_429 = (not found_429_in_file) and ("usage_limit" in ll and "429" in ll)
            is_resume = (not found_resume_in_file) and ("/quota-auto-resume/wake" in ll and "status=200" in ll)
            if not is_429 and not is_resume:
                continue
            if any(bad in ll for bad in _SENSITIVE_MARKERS):
                continue
            m_tm = _LINE_TIME_RE.match(line)
            if not m_tm:
                continue
            hh, mm, ss = int(m_tm.group(1)), int(m_tm.group(2)), int(m_tm.group(3))
            try:
                local_dt = datetime(year, month, day, hh, mm, ss, tzinfo=local_tz)
                utc_dt = local_dt.astimezone(timezone.utc)
            except ValueError:
                continue
            if is_429:
                found_429_in_file = True
                if latest_dt is None or utc_dt > latest_dt:
                    latest_dt = utc_dt
                    latest_local_txt = f"{hh:02d}:{mm:02d}"
            elif is_resume:
                found_resume_in_file = True
                if latest_resume_dt is None or utc_dt > latest_resume_dt:
                    latest_resume_dt = utc_dt
                    latest_resume_txt = f"{hh:02d}:{mm:02d}"

    if latest_dt is None:
        return {
            **empty,
            "lastResumeAt": (
                latest_resume_dt.isoformat(timespec="seconds").replace("+00:00", "Z")
                if latest_resume_dt is not None else None
            ),
            "resumeLocalTimeText": latest_resume_txt,
        }

    age_sec = (ref_now - latest_dt).total_seconds()
    within_5h = -300.0 <= age_sec <= 5 * 3600.0
    last_used_dt = _parse_iso_utc(last_used_iso)
    resumed_by_wake = latest_resume_dt is not None and latest_resume_dt > latest_dt
    resumed_by_usage = last_used_dt is not None and last_used_dt.timestamp() > latest_dt.timestamp() + 60.0
    resumed_after_429 = bool(resumed_by_wake or resumed_by_usage)
    active_block = (-300.0 <= age_sec <= 90 * 60.0) and (not resumed_after_429)
    return {
        "hasSignal": True,
        "last429At": latest_dt.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "lastResumeAt": (
            latest_resume_dt.isoformat(timespec="seconds").replace("+00:00", "Z")
            if latest_resume_dt is not None else None
        ),
        "within5h": within_5h,
        "activeBlock": active_block,
        "resumedAfter429": resumed_after_429,
        "localTimeText": latest_local_txt,
        "resumeLocalTimeText": latest_resume_txt if resumed_by_wake else "",
    }


def get_zcode_detected_tier(home: Optional[Path] = None) -> Optional[str]:
    """Detects ZCode account tier (`lite`/`pro`/`max`) from non-secret `[usage-stats]` desktop logs."""
    base_home = Path(home).expanduser() if home is not None else Path.home()
    log_dir = base_home / ".zcode" / "v2" / "logs"
    if not log_dir.is_dir():
        return None

    cutoff_ts = time.time() - 30 * 86400
    candidates = []
    try:
        for p in log_dir.glob("*.log"):
            try:
                st = p.stat()
            except OSError:
                continue
            if st.st_mtime >= cutoff_ts:
                candidates.append((st.st_mtime, p))
    except OSError:
        return None

    candidates.sort(key=lambda item: item[0], reverse=True)
    for _, log_path in candidates[:3]:
        lines = _tail_lines(log_path, max_bytes=1024 * 1024)
        for line in reversed(lines):
            if "[usage-stats]" not in line:
                continue
            ll = line.lower()
            if any(bad in ll for bad in _SENSITIVE_MARKERS):
                continue
            m = _ZCODE_LEVEL_RE.search(line)
            if m:
                return m.group(1).lower()
    return None


def collect_local_quota_signals(
    agent_id: str,
    *,
    usage: Optional[Dict[str, Any]] = None,
    home: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Cached dispatcher for read-only local quota signals."""
    if os.environ.get("AGENTHUB_DISABLE_LOCAL_QUOTA_SIGNALS") == "1":
        return {}
    aid = str(agent_id or "").strip().lower()
    if aid not in ("minimax", "zcode"):
        return {}

    base_home = Path(home).expanduser() if home is not None else Path.home()
    key = (aid, str(base_home))
    now_mono = time.monotonic()

    # For MiniMax, re-evaluate activeBlock against latest lastUsed even when log scan is cached
    raw: Optional[Dict[str, Any]] = None
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached and (now_mono - cached[0]) < _CACHE_TTL:
            raw = dict(cached[1])

    if raw is None:
        if aid == "minimax":
            raw = get_minimax_limit_signal(
                home=base_home,
                now=now,
                last_used_iso=(usage or {}).get("lastUsed"),
            )
        elif aid == "zcode":
            tier = get_zcode_detected_tier(home=base_home)
            raw = {"detectedTier": tier} if tier else {}
        else:
            raw = {}
        with _CACHE_LOCK:
            _CACHE[key] = (now_mono, dict(raw))
        return raw

    if aid == "minimax" and raw.get("hasSignal") and raw.get("last429At"):
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        last_429_dt = _parse_iso_utc(raw.get("last429At"))
        last_resume_dt = _parse_iso_utc(raw.get("lastResumeAt"))
        last_used_dt = _parse_iso_utc((usage or {}).get("lastUsed"))
        if last_429_dt is not None:
            age_sec = (ref_now - last_429_dt).total_seconds()
            raw["within5h"] = -300.0 <= age_sec <= 5 * 3600.0
            resumed_by_wake = last_resume_dt is not None and last_resume_dt > last_429_dt
            resumed_by_usage = last_used_dt is not None and last_used_dt.timestamp() > last_429_dt.timestamp() + 60.0
            resumed_after = bool(resumed_by_wake or resumed_by_usage)
            raw["resumedAfter429"] = resumed_after
            raw["activeBlock"] = (-300.0 <= age_sec <= 90 * 60.0) and (not resumed_after)
    return raw
