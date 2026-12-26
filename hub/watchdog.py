"""Read-only Antigravity Context Watchdog: incremental transcript tailing, latency & token alerts, project isolation, and relay chains."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from . import events
from .db import (
    archive_stale_watchdog_sessions,
    archive_watchdog_sessions_by_ids,
    get_watchdog_config,
    get_watchdog_session,
    list_watchdog_sessions,
    update_watchdog_session,
    upsert_watchdog_session,
    utc_now,
)
from .handoff import (
    build_handoff_prompt,
    detect_handoff_reference,
    enqueue_compression,
    get_recent_handoff_launch,
    handoff_file_for,
    project_slug,
)

_MAX_TRACKED_CONVS = 20
_LOOKBACK_HOURS = 72
_HYSTERESIS_RATIO = 0.82
_MIN_COMPRESS_TOKENS = 100000
_MIN_COMPRESS_STEPS = 10
_MIN_RECOMPRESS_INTERVAL_SEC = 180.0
_RECOMPRESS_STEP_DELTA = 12
_RECOMPRESS_TOKEN_DELTA = 60000
_RED_REMIND_TOKEN_DELTA = 50000
_MAX_LATENCY_SAMPLES = 5

_POLL_LOCK = threading.Lock()
_EPHEMERAL_LOCK = threading.Lock()
_EPHEMERAL_STATE: Dict[str, Dict[str, Any]] = {}
_APP_RUNNING_CACHE: Tuple[float, bool] = (0.0, False)
_DEFAULT_LAST_POLL_TS = 0.0
_PBTXT_QUOTED_RE = re.compile(r'"(?:\\.|[^"\\])*"')
_PBTXT_ARCHIVED_RE = re.compile(r"(?:^|\s)archived\s*:\s*(?:true|1)(?=\s|$)", re.IGNORECASE)


def antigravity_root() -> Path:
    """Returns ~/.gemini/antigravity (or AGENTHUB_ANTIGRAVITY_DIR for isolated tests)."""
    override = os.environ.get("AGENTHUB_ANTIGRAVITY_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".gemini" / "antigravity"


def _parse_iso_dt(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    try:
        # Handle SQLite space separator and fractional nanoseconds (>6 digits)
        s_norm = s.replace(" ", "T").replace("Z", "+00:00")
        if "." in s_norm:
            dot_idx = s_norm.index(".")
            # Find timezone marker after dot
            tz_pos = len(s_norm)
            for ch in ("+", "-"):
                p = s_norm.find(ch, dot_idx)
                if p != -1 and p < tz_pos:
                    tz_pos = p
            frac = s_norm[dot_idx + 1:tz_pos][:6]
            s_norm = s_norm[:dot_idx + 1] + frac + s_norm[tz_pos:]
        dt = datetime.fromisoformat(s_norm)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _decode_workspace(workspace_uris_raw: Optional[str], project_id: str) -> Tuple[str, str]:
    """Extracts (workspace_path, display_project_name) from Antigravity workspace_uris JSON."""
    ws_path = ""
    if workspace_uris_raw:
        try:
            items = json.loads(workspace_uris_raw)
            if isinstance(items, list):
                for u in items:
                    if isinstance(u, str) and u.startswith("file://"):
                        parsed = urllib.parse.urlparse(u)
                        ws_path = urllib.parse.unquote(parsed.path).rstrip("/")
                        if ws_path:
                            break
        except Exception:
            pass
    if ws_path:
        proj_name = os.path.basename(ws_path) or ws_path
    elif project_id:
        proj_name = f"项目 {project_id[:8]}"
    else:
        proj_name = "未归类项目"
    return ws_path, proj_name


def _load_antigravity_archived_ids(
    root: Path,
    conn: Optional[sqlite3.Connection] = None,
) -> Set[str]:
    """Loads archived conversation IDs from Antigravity annotations/*.pbtxt (authoritative) and SQLite fallbacks."""
    seen_ann: Set[str] = set()
    archived: Set[str] = set()
    ann_dir = root / "annotations"
    if ann_dir.is_dir():
        try:
            for p in ann_dir.glob("*.pbtxt"):
                cid = p.stem.strip()
                if not cid:
                    continue
                try:
                    raw = p.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                seen_ann.add(cid)
                stripped = _PBTXT_QUOTED_RE.sub('""', raw)
                if _PBTXT_ARCHIVED_RE.search(stripped):
                    archived.add(cid)
        except OSError:
            pass

    if conn is not None:
        try:
            has_fts = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'conversations_fts' LIMIT 1"
            ).fetchone()
            if has_fts:
                for row in conn.execute(
                    "SELECT conversation_id FROM conversations_fts WHERE chunk_index = -1 AND archived = 1"
                ).fetchall():
                    cid = str(row[0] or "").strip()
                    if cid and cid not in seen_ann:
                        archived.add(cid)
        except Exception:
            pass
        try:
            cols = {
                str(r[1]) for r in conn.execute("PRAGMA table_info(conversation_summaries)").fetchall()
            }
            if "archived" in cols:
                for row in conn.execute(
                    "SELECT conversation_id FROM conversation_summaries WHERE coalesce(archived, 0) != 0"
                ).fetchall():
                    cid = str(row[0] or "").strip()
                    if cid:
                        archived.add(cid)
        except Exception:
            pass
    return archived


def _inspect_conversations(
    root: Path,
    *,
    limit: int = _MAX_TRACKED_CONVS,
    archive_after_days: int = 3,
    now_dt: Optional[datetime] = None,
) -> Tuple[List[Dict[str, Any]], Set[str], Set[str], bool]:
    """Read-only inspection of Antigravity conversation_summaries.db and annotations.

    Returns (discovered_active, explicitly_inactive_ids, all_present_top_ids, db_readable).
    """
    db_file = root / "conversation_summaries.db"
    if not db_file.is_file():
        return [], set(), set(), False
    uri = f"file:{urllib.parse.quote(str(db_file))}?mode=ro"
    conn: Optional[sqlite3.Connection] = None
    archived_ids: Set[str] = set()
    rows: List[sqlite3.Row] = []
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        archived_ids = _load_antigravity_archived_ids(root, conn)
        rows = conn.execute(
            """
            SELECT conversation_id, title, preview, step_count, last_modified_time,
                   workspace_uris, project_id, status, not_fully_idle, killed
            FROM conversation_summaries
            WHERE coalesce(parent_conversation_id, '') = ''
              AND coalesce(nesting_depth, 0) = 0
            ORDER BY not_fully_idle DESC, last_modified_time DESC
            """
        ).fetchall()
    except Exception:
        return [], set(), set(), False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    max_results = max(1, int(limit))
    cutoff = (now_dt or datetime.now(timezone.utc)) - timedelta(days=max(1, int(archive_after_days)))
    all_present_top_ids: Set[str] = set()
    explicitly_inactive_ids: Set[str] = set(archived_ids)
    results: List[Dict[str, Any]] = []
    for r in rows:
        cid = str(r["conversation_id"] or "").strip()
        if not cid:
            continue
        all_present_top_ids.add(cid)
        if bool(r["killed"]):
            explicitly_inactive_ids.add(cid)
        if cid in explicitly_inactive_ids:
            continue
        if len(results) >= max_results:
            continue
        is_busy = bool(r["not_fully_idle"]) or str(r["status"] or "").upper() in ("RUNNING", "ACTIVE", "CASCADE_RUN_STATUS_RUNNING")
        mod_dt = _parse_iso_dt(r["last_modified_time"])
        if not is_busy and mod_dt is not None and mod_dt < cutoff:
            continue
        pid = str(r["project_id"] or "").strip()
        ws_path, proj_name = _decode_workspace(r["workspace_uris"], pid)
        raw_title = str(r["title"] or "").strip()
        if not raw_title:
            preview = str(r["preview"] or "").strip().splitlines()
            raw_title = preview[0][:60] if preview else f"会话 {cid[:8]}"
        tpath = root / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
        results.append({
            "conversation_id": cid,
            "title": raw_title,
            "project_id": pid,
            "project_name": proj_name,
            "workspace_path": ws_path,
            "is_busy": is_busy,
            "last_modified_at": mod_dt.isoformat(timespec="seconds").replace("+00:00", "Z") if mod_dt else None,
            "transcript_path": str(tpath),
            "db_step_count": int(r["step_count"] or 0),
        })
    return results, explicitly_inactive_ids, all_present_top_ids, True


def _discover_conversations(
    root: Path,
    *,
    limit: int = _MAX_TRACKED_CONVS,
    archive_after_days: int = 3,
    now_dt: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """Read-only query of Antigravity conversation_summaries.db for top-level non-archived, non-killed active/recent sessions."""
    results, _, _, _ = _inspect_conversations(
        root,
        limit=limit,
        archive_after_days=archive_after_days,
        now_dt=now_dt,
    )
    return results


def _get_ephemeral(conv_id: str) -> Dict[str, Any]:
    with _EPHEMERAL_LOCK:
        st = _EPHEMERAL_STATE.get(conv_id)
        if st is None:
            st = {
                "pending_pr_step": -1,
                "pending_pr_ts": None,
                "pending_pr_has_tools": False,
                "last_event_ts": None,
                "last_event_type": "",
                "last_event_status": "DONE",
                "chain_checked": False,
            }
            _EPHEMERAL_STATE[conv_id] = st
        return st


def scan_transcript_incremental(
    conv_id: str,
    transcript_path: Path,
    *,
    prev_inode: int = 0,
    prev_offset: int = 0,
    prev_latest_step: int = -1,
    prev_checkpoint_step: int = -1,
    prev_context_tokens: int = 0,
    prev_latencies: Optional[List[float]] = None,
    prev_model: str = "",
    now_dt: Optional[datetime] = None,
    is_busy: bool = False,
) -> Dict[str, Any]:
    """Reads only newly appended complete lines from transcript.jsonl using inode+offset."""
    now = now_dt or datetime.now(timezone.utc)
    latencies: List[float] = list(prev_latencies or [])[-_MAX_LATENCY_SAMPLES:]
    inode = prev_inode
    offset = prev_offset
    latest_step = prev_latest_step
    last_cp_step = prev_checkpoint_step
    context_tokens = prev_context_tokens
    model = prev_model
    checkpoint_crossed = False
    new_lines_count = 0

    ep = _get_ephemeral(conv_id)

    if not transcript_path.is_file():
        return {
            "inode": 0,
            "offset": 0,
            "latest_step_index": latest_step,
            "last_checkpoint_step": last_cp_step,
            "context_tokens": context_tokens,
            "recent_latencies": latencies,
            "avg_latency_sec": round(sum(latencies[-3:]) / len(latencies[-3:]), 1) if latencies else 0.0,
            "max_latency_sec": round(max(latencies[-3:]), 1) if latencies else 0.0,
            "inflight_sec": 0.0,
            "model": model,
            "checkpoint_crossed": False,
            "new_lines_count": 0,
        }

    st = os.stat(transcript_path)
    cur_inode = int(st.st_ino)
    cur_size = int(st.st_size)

    was_cold = (prev_offset == 0 and prev_inode == 0)
    # Detect file replacement/rotation or truncation
    if cur_inode != prev_inode or cur_size < prev_offset:
        inode = cur_inode
        offset = 0
        latest_step = -1
        last_cp_step = -1
        context_tokens = 0
        latencies = []
        ep["pending_pr_step"] = -1
        ep["pending_pr_ts"] = None
        ep["pending_pr_has_tools"] = False
        ep["last_event_ts"] = None
        ep["last_event_type"] = ""
        ep["last_event_status"] = "DONE"
        was_cold = True

    if cur_size > offset:
        try:
            with open(transcript_path, "rb") as fh:
                fh.seek(offset)
                chunk = fh.read(cur_size - offset)
        except OSError:
            chunk = b""

        if chunk:
            last_nl = chunk.rfind(b"\n")
            if last_nl >= 0:
                complete = chunk[:last_nl + 1]
                offset += len(complete)
                text = complete.decode("utf-8", errors="replace")
                for raw_line in text.splitlines():
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    if not isinstance(obj, dict):
                        continue

                    new_lines_count += 1
                    etype = str(obj.get("type") or "")
                    status = str(obj.get("status") or "DONE").upper()
                    step_idx = obj.get("step_index")
                    ts = _parse_iso_dt(obj.get("created_at"))
                    if isinstance(step_idx, int) and step_idx > latest_step:
                        latest_step = step_idx

                    # Compute LLM inference latency ONLY from PLANNER_RESPONSE -> immediate GENERIC/ERROR_MESSAGE
                    if ep["pending_pr_ts"] is not None:
                        if etype in ("GENERIC", "ERROR_MESSAGE") and ts is not None:
                            dur = (ts - ep["pending_pr_ts"]).total_seconds()
                            if 0.0 <= dur <= 1800.0:
                                latencies.append(round(dur, 1))
                                if len(latencies) > _MAX_LATENCY_SAMPLES:
                                    latencies = latencies[-_MAX_LATENCY_SAMPLES:]
                            ep["pending_pr_ts"] = None
                            ep["pending_pr_step"] = -1
                            ep["pending_pr_has_tools"] = False
                        elif etype in ("USER_INPUT", "PLANNER_RESPONSE", "CHECKPOINT"):
                            # Never subtract USER_INPUT.created_at (includes human think time!)
                            ep["pending_pr_ts"] = None
                            ep["pending_pr_step"] = -1
                            ep["pending_pr_has_tools"] = False

                    if etype == "PLANNER_RESPONSE":
                        in_tok = int(obj.get("input_tokens") or 0)
                        cache_tok = int(obj.get("cache_read_tokens") or 0)
                        if in_tok + cache_tok > 0:
                            context_tokens = in_tok + cache_tok
                        if obj.get("model"):
                            model = str(obj["model"]).strip()
                        has_tools = bool(obj.get("tool_calls"))
                        ep["pending_pr_step"] = step_idx if isinstance(step_idx, int) else -1
                        ep["pending_pr_ts"] = ts
                        ep["pending_pr_has_tools"] = has_tools

                    elif etype == "CHECKPOINT":
                        if isinstance(step_idx, int) and step_idx > last_cp_step:
                            last_cp_step = step_idx
                            checkpoint_crossed = True
                        # Reset rolling latency history on compaction checkpoint
                        latencies = []

                    if ts is not None:
                        ep["last_event_ts"] = ts
                    ep["last_event_type"] = etype
                    ep["last_event_status"] = status

                # If we just observed a fresh final tool-free PLANNER_RESPONSE live (not cold history scan),
                # estimate its duration via observation timestamp (clamped <= 300s).
                if (
                    not was_cold
                    and ep["pending_pr_ts"] is not None
                    and not ep["pending_pr_has_tools"]
                    and ep["last_event_type"] == "PLANNER_RESPONSE"
                    and ep["last_event_status"] == "DONE"
                ):
                    dur = (now - ep["pending_pr_ts"]).total_seconds()
                    if 0.0 <= dur <= 300.0:
                        latencies.append(round(dur, 1))
                        if len(latencies) > _MAX_LATENCY_SAMPLES:
                            latencies = latencies[-_MAX_LATENCY_SAMPLES:]
                    ep["pending_pr_ts"] = None
                    ep["pending_pr_step"] = -1

    # Inflight stall duration while busy
    inflight_sec = 0.0
    last_ts = ep.get("last_event_ts")
    if (is_busy or ep.get("last_event_status") not in ("DONE", "ERROR", "CANCELLED", "")) and last_ts is not None:
        raw_inflight = (now - last_ts).total_seconds()
        if 0.0 <= raw_inflight <= 3600.0:
            inflight_sec = round(raw_inflight, 1)

    recent_3 = latencies[-3:]
    avg_lat = round(sum(recent_3) / len(recent_3), 1) if recent_3 else 0.0
    max_lat = round(max(recent_3), 1) if recent_3 else 0.0

    return {
        "inode": cur_inode,
        "offset": offset,
        "latest_step_index": latest_step,
        "last_checkpoint_step": last_cp_step,
        "context_tokens": context_tokens,
        "recent_latencies": latencies,
        "avg_latency_sec": avg_lat,
        "max_latency_sec": max_lat,
        "inflight_sec": inflight_sec,
        "model": model,
        "checkpoint_crossed": checkpoint_crossed,
        "new_lines_count": new_lines_count,
    }


def evaluate_alert_level(
    *,
    context_tokens: int,
    recent_latencies: List[float],
    avg_latency_sec: float,
    inflight_sec: float,
    prev_level: str,
    checkpoint_crossed: bool,
    cfg: Dict[str, Any],
) -> Tuple[str, List[str]]:
    """Evaluates green/yellow/red traffic light with hysteresis and CHECKPOINT reset."""
    y_tok = int(cfg.get("yellow_tokens") or 300000)
    r_tok = int(cfg.get("red_tokens") or 400000)
    y_avg = float(cfg.get("yellow_avg_latency_sec") or 45)
    r_step = float(cfg.get("red_step_latency_sec") or 90)
    y_inf = float(cfg.get("yellow_inflight_sec") or 60)
    r_inf = float(cfg.get("red_inflight_sec") or 110)

    red_reasons: List[str] = []
    yellow_reasons: List[str] = []

    if context_tokens >= r_tok:
        red_reasons.append(f"上下文达 {context_tokens // 1000}K tokens（红灯线 {r_tok // 1000}K）")
    elif context_tokens >= y_tok:
        yellow_reasons.append(f"上下文达 {context_tokens // 1000}K tokens（黄灯线 {y_tok // 1000}K）")

    last_lat = float(recent_latencies[-1]) if recent_latencies else 0.0
    if last_lat >= r_step:
        red_reasons.append(f"最近单步推理耗时 {last_lat:.0f}s（红灯线 {r_step:.0f}s）")
    if len(recent_latencies[-3:]) >= 2 and avg_latency_sec >= y_avg:
        yellow_reasons.append(f"近 {len(recent_latencies[-3:])} 步均耗 {avg_latency_sec:.0f}s（黄灯线 {y_avg:.0f}s）")

    if inflight_sec >= r_inf:
        red_reasons.append(f"当前步已卡住 {inflight_sec:.0f}s（红灯线 {r_inf:.0f}s）")
    elif inflight_sec >= y_inf:
        yellow_reasons.append(f"当前步已耗时 {inflight_sec:.0f}s（黄灯线 {y_inf:.0f}s）")

    if red_reasons:
        return "red", red_reasons + yellow_reasons
    if yellow_reasons:
        return "yellow", yellow_reasons

    # Hysteresis: avoid flipping rapidly between yellow and green right around the boundary
    if not checkpoint_crossed and prev_level in ("yellow", "red"):
        if context_tokens >= int(y_tok * _HYSTERESIS_RATIO):
            return "yellow", [f"上下文仍在 {context_tokens // 1000}K（降至 {int(y_tok * _HYSTERESIS_RATIO) // 1000}K 以下解除）"]

    return "green", []


def _should_send_alert(
    *,
    new_level: str,
    prev_alert_level: str,
    last_alert_at: Optional[str],
    last_alert_tokens: int,
    context_tokens: int,
    muted_active: bool,
    cfg: Dict[str, Any],
    now_dt: datetime,
) -> bool:
    """Option B policy: notify on BOTH yellow and red upgrades + red cooldown reminders."""
    if not cfg.get("notify_enabled", True) or muted_active:
        return False
    if new_level == "green":
        return False

    order = {"green": 0, "yellow": 1, "red": 2}
    if order.get(new_level, 0) > order.get(prev_alert_level, 0):
        if new_level == "yellow":
            return bool(cfg.get("notify_yellow", False))
        if new_level == "red":
            return bool(cfg.get("notify_red", True))

    if new_level == "red" and bool(cfg.get("notify_red", True)):
        cooldown_min = int(cfg.get("notify_cooldown_min") or 20)
        last_dt = _parse_iso_dt(last_alert_at)
        if last_dt is not None and (now_dt - last_dt).total_seconds() >= cooldown_min * 60:
            if context_tokens >= last_alert_tokens + _RED_REMIND_TOKEN_DELTA:
                return True
    return False


def _is_desktop_app_running() -> bool:
    global _APP_RUNNING_CACHE
    now = time.monotonic()
    if now - _APP_RUNNING_CACHE[0] < 10.0:
        return _APP_RUNNING_CACHE[1]
    alive = False
    try:
        # macOS BSD pgrep excludes ancestor processes unless -a is passed;
        # AgentHub.app spawns `hub serve` directly as a child process.
        proc = subprocess.run(
            ["pgrep", "-a", "-x", "AgentHub"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=1.5,
        )
        alive = proc.returncode == 0
    except Exception:
        alive = False
    _APP_RUNNING_CACHE = (now, alive)
    return alive


def _send_headless_macos_notification(title: str, subtitle: str, body: str) -> None:
    """Opt-in fallback notification via osascript for pure headless CLI use.

    Disabled by default (requires AGENTHUB_ENABLE_OSASCRIPT=1) because macOS
    attributes `osascript display notification` alerts to Script Editor.
    """
    if os.environ.get("AGENTHUB_ENABLE_OSASCRIPT") != "1":
        return
    if os.environ.get("AGENTHUB_DISABLE_OSASCRIPT") == "1":
        return
    if _is_desktop_app_running():
        return
    # Safe AppleScript parameter passing via argv (no string interpolation injection)
    script = (
        "on run argv\n"
        "  display notification (item 3 of argv) with title (item 1 of argv) subtitle (item 2 of argv)\n"
        "end run"
    )
    try:
        subprocess.run(
            ["osascript", "-", title[:80], subtitle[:80], body[:180]],
            input=script.encode("utf-8"),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
    except Exception:
        pass


def _should_auto_compress(
    *,
    alert_level: str,
    context_tokens: int,
    latest_step_index: int,
    last_checkpoint_step: int,
    last_compressed_step: int,
    last_compressed_tokens: int,
    last_compressed_at: Optional[str],
    compress_status: str,
    cfg: Dict[str, Any],
    now_dt: datetime,
) -> bool:
    if not cfg.get("auto_compress", True):
        return False
    if compress_status == "running":
        return False
    # Red-only auto-compression to avoid wasting external CLI quota on healthy/yellow windows
    if alert_level != "red":
        return False
    # Never waste quota compressing tiny/short conversations
    if context_tokens < _MIN_COMPRESS_TOKENS and latest_step_index < _MIN_COMPRESS_STEPS:
        return False
    if last_compressed_step < 0:
        return True
    last_dt = _parse_iso_dt(last_compressed_at)
    if last_dt is not None and (now_dt - last_dt).total_seconds() < _MIN_RECOMPRESS_INTERVAL_SEC:
        return False
    if last_checkpoint_step > last_compressed_step:
        return True
    if latest_step_index - last_compressed_step >= _RECOMPRESS_STEP_DELTA:
        return True
    if context_tokens - last_compressed_tokens >= _RECOMPRESS_TOKEN_DELTA:
        return True
    return False


def _same_project(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    pid_a = str(a.get("project_id") or "").strip()
    pid_b = str(b.get("project_id") or "").strip()
    if pid_a and pid_b:
        return pid_a == pid_b
    ws_a = str(a.get("workspace_path") or "").strip().rstrip("/")
    ws_b = str(b.get("workspace_path") or "").strip().rstrip("/")
    if ws_a and ws_b:
        return ws_a == ws_b
    return False


def poll_once(
    *,
    db: Optional[Path] = None,
    root: Optional[Path] = None,
    now_dt: Optional[datetime] = None,
    allow_compress: bool = True,
) -> Dict[str, Any]:
    """Performs a single incremental watchdog scan across active top-level Antigravity windows."""
    global _DEFAULT_LAST_POLL_TS
    if not _POLL_LOCK.acquire(blocking=False):
        return {"ok": True, "skipped": True}
    try:
        cfg = get_watchdog_config(db=db)
        if not cfg.get("enabled", True):
            return {"ok": True, "disabled": True, "updated": 0}

        now = now_dt or datetime.now(timezone.utc)
        agy_root = root or antigravity_root()
        archive_days = max(1, min(30, int(cfg.get("archive_after_days") or 3)))
        discovered, inactive_ids, present_top_ids, db_readable = _inspect_conversations(
            agy_root,
            limit=_MAX_TRACKED_CONVS,
            archive_after_days=archive_days,
            now_dt=now,
        )
        existing_all = list_watchdog_sessions(limit=200, include_archived=True, db=db)
        existing_map = {s["conversation_id"]: s for s in existing_all}

        to_archive_ids: List[str] = []
        for s in existing_all:
            if s.get("archived"):
                continue
            scid = s["conversation_id"]
            if scid in inactive_ids:
                to_archive_ids.append(scid)
            elif db_readable and scid not in present_top_ids:
                to_archive_ids.append(scid)
        synced_archived = archive_watchdog_sessions_by_ids(to_archive_ids, db=db)
        for scid in to_archive_ids:
            if scid in existing_map:
                existing_map[scid] = dict(existing_map[scid], archived=True, is_busy=False)

        updated_count = 0
        alerts_emitted = 0
        compress_queued = 0
        any_busy = False

        for item in discovered:
            cid = item["conversation_id"]
            if item["is_busy"]:
                any_busy = True
            prev = existing_map.get(cid) or {}
            tpath = Path(item["transcript_path"])
            scan = scan_transcript_incremental(
                cid,
                tpath,
                prev_inode=int(prev.get("transcript_inode") or 0),
                prev_offset=int(prev.get("transcript_offset") or 0),
                prev_latest_step=int(prev.get("latest_step_index", -1)),
                prev_checkpoint_step=int(prev.get("last_checkpoint_step", -1)),
                prev_context_tokens=int(prev.get("context_tokens") or 0),
                prev_latencies=prev.get("recent_latencies") or [],
                prev_model=prev.get("model") or "",
                now_dt=now,
                is_busy=item["is_busy"],
            )

            level, reasons = evaluate_alert_level(
                context_tokens=scan["context_tokens"],
                recent_latencies=scan["recent_latencies"],
                avg_latency_sec=scan["avg_latency_sec"],
                inflight_sec=scan["inflight_sec"],
                prev_level=prev.get("alert_level") or "green",
                checkpoint_crossed=scan["checkpoint_crossed"],
                cfg=cfg,
            )

            # Auto-clear mute_until_checkpoint once CHECKPOINT arrives
            mute_until_cp = bool(prev.get("mute_until_checkpoint", False))
            muted_until = prev.get("muted_until")
            if scan["checkpoint_crossed"] and mute_until_cp:
                mute_until_cp = False
            muted_active = mute_until_cp
            if muted_until:
                mdt = _parse_iso_dt(muted_until)
                if mdt and mdt > now:
                    muted_active = True
                else:
                    muted_until = None

            # Auto-detect same-project relay chain ONCE when transcript appears
            parent_id = prev.get("parent_conv_id") or ""
            chain_root = prev.get("chain_root_id") or cid
            chain_depth = int(prev.get("chain_depth") or 1)
            chain_src = prev.get("chain_link_source") or ""
            ep = _get_ephemeral(cid)
            if not parent_id and not ep.get("chain_checked") and tpath.is_file():
                ep["chain_checked"] = True
                same_proj = [s for s in existing_all if s["conversation_id"] != cid and _same_project(s, item)]
                detected = detect_handoff_reference(tpath, cid, same_proj)
                if detected:
                    parent_sess = existing_map.get(detected) or {}
                    parent_id = detected
                    chain_root = parent_sess.get("chain_root_id") or detected
                    chain_depth = int(parent_sess.get("chain_depth") or 1) + 1
                    chain_src = "auto"

            prev_alert_lvl = prev.get("last_alert_level") or "green"
            last_alert_at = prev.get("last_alert_at")
            last_alert_tok = int(prev.get("last_alert_tokens") or 0)

            # Reset alert latch if session cooled down back to green (e.g. CHECKPOINT)
            if level == "green" and prev_alert_lvl != "green":
                prev_alert_lvl = "green"
                last_alert_tok = 0

            fire_alert = _should_send_alert(
                new_level=level,
                prev_alert_level=prev_alert_lvl,
                last_alert_at=last_alert_at,
                last_alert_tokens=last_alert_tok,
                context_tokens=scan["context_tokens"],
                muted_active=muted_active,
                cfg=cfg,
                now_dt=now,
            )
            if fire_alert:
                prev_alert_lvl = level
                last_alert_at = now.isoformat(timespec="seconds").replace("+00:00", "Z")
                last_alert_tok = scan["context_tokens"]

            default_hp = prev.get("handoff_path") or str(
                handoff_file_for(item["project_id"], item["workspace_path"], cid)
            )
            has_handoff = Path(default_hp).is_file()

            row_data = {
                "title": item["title"],
                "project_id": item["project_id"],
                "project_name": item["project_name"],
                "workspace_path": item["workspace_path"],
                "model": scan["model"],
                "is_busy": 1 if item["is_busy"] else 0,
                "last_modified_at": item["last_modified_at"],
                "transcript_path": item["transcript_path"],
                "transcript_inode": scan["inode"],
                "transcript_offset": scan["offset"],
                "latest_step_index": scan["latest_step_index"],
                "last_checkpoint_step": scan["last_checkpoint_step"],
                "context_tokens": scan["context_tokens"],
                "recent_latencies_json": json.dumps(scan["recent_latencies"]),
                "avg_latency_sec": scan["avg_latency_sec"],
                "max_latency_sec": scan["max_latency_sec"],
                "inflight_sec": scan["inflight_sec"],
                "alert_level": level,
                "alert_reasons_json": json.dumps(reasons, ensure_ascii=False),
                "last_alert_level": prev_alert_lvl,
                "last_alert_at": last_alert_at,
                "last_alert_tokens": last_alert_tok,
                "muted_until": muted_until,
                "mute_until_checkpoint": 1 if mute_until_cp else 0,
                "parent_conv_id": parent_id,
                "chain_root_id": chain_root,
                "chain_depth": chain_depth,
                "chain_link_source": chain_src,
                "handoff_path": prev.get("handoff_path") or (default_hp if has_handoff else ""),
                "archived": 0,
                "archived_at": None,
            }
            saved = upsert_watchdog_session(cid, row_data, db=db)
            existing_map[cid] = saved
            updated_count += 1

            if fire_alert:
                alerts_emitted += 1
                lvl_label = "红灯预警" if level == "red" else "黄灯提醒"
                tok_k = f"{scan['context_tokens'] // 1000}K" if scan["context_tokens"] else "0"
                reason_txt = reasons[0] if reasons else f"上下文 {tok_k} tokens"
                handoff_tip = "交接单已备好，点「一键交接」即可换窗" if has_handoff else "后台正在准备增量交接单"
                events.publish(
                    "watchdog_alert",
                    {
                        "conversation_id": cid,
                        "title": item["title"],
                        "project_id": item["project_id"],
                        "project_name": item["project_name"],
                        "alert_level": level,
                        "context_tokens": scan["context_tokens"],
                        "reasons": reasons,
                        "handoff_ready": has_handoff,
                        "handoff_path": saved.get("handoff_path") or "",
                        "prompt": build_handoff_prompt(cid, saved.get("handoff_path") or default_hp, item["title"]),
                        "last_alert_at": last_alert_at,
                    },
                )
                _send_headless_macos_notification(
                    f"Antigravity {lvl_label} ({tok_k} tokens)",
                    f"{item['project_name']} · {item['title'][:36]}",
                    f"{reason_txt}。{handoff_tip}",
                )

            if allow_compress and _should_auto_compress(
                alert_level=level,
                context_tokens=scan["context_tokens"],
                latest_step_index=scan["latest_step_index"],
                last_checkpoint_step=scan["last_checkpoint_step"],
                last_compressed_step=int(saved.get("last_compressed_step", -1)),
                last_compressed_tokens=int(saved.get("last_compressed_tokens") or 0),
                last_compressed_at=saved.get("last_compressed_at"),
                compress_status=saved.get("compress_status") or "idle",
                cfg=cfg,
                now_dt=now,
            ):
                enqueue_compression(cid, db=db)
                compress_queued += 1

        cutoff_iso = (now - timedelta(days=archive_days)).isoformat(timespec="seconds").replace("+00:00", "Z")
        stale_archived = archive_stale_watchdog_sessions(cutoff_iso, db=db)
        archived_count = synced_archived + stale_archived

        if (updated_count and (alerts_emitted or any_busy)) or archived_count:
            events.publish(
                "watchdog_update",
                {"updated": updated_count, "alerts": alerts_emitted, "busy": any_busy, "archived": archived_count},
            )
        _DEFAULT_LAST_POLL_TS = time.time()
        return {
            "ok": True,
            "updated": updated_count,
            "alerts": alerts_emitted,
            "compress_queued": compress_queued,
            "archived": archived_count,
            "busy": any_busy,
        }
    finally:
        _POLL_LOCK.release()


def get_watchdog_summary(db: Optional[Path] = None) -> Dict[str, Any]:
    """Fast summary embedded into /api/overview and Swift Menubar Popover."""
    cfg = get_watchdog_config(db=db)
    notify_yellow = bool(cfg.get("notify_yellow", False))
    sessions = list_watchdog_sessions(limit=50, db=db)
    red_sessions = [s for s in sessions if s.get("alert_level") == "red" and not s.get("muted_active")]
    yellow_sessions = [s for s in sessions if s.get("alert_level") == "yellow" and not s.get("muted_active")]
    top_pool = (red_sessions or yellow_sessions) if notify_yellow else red_sessions
    top_alert: Optional[Dict[str, Any]] = None
    if top_pool:
        s = top_pool[0]
        hp = s.get("handoff_path") or str(
            handoff_file_for(s.get("project_id") or "", s.get("workspace_path") or "", s["conversation_id"])
        )
        ready = bool(s.get("handoff_path") and Path(s["handoff_path"]).is_file())
        top_alert = {
            "conversation_id": s["conversation_id"],
            "title": s.get("title") or s["conversation_id"][:8],
            "project_name": s.get("project_name") or "",
            "workspace_path": s.get("workspace_path") or "",
            "alert_level": s.get("alert_level") or "yellow",
            "context_tokens": int(s.get("context_tokens") or 0),
            "avg_latency_sec": float(s.get("avg_latency_sec") or 0.0),
            "reasons": s.get("alert_reasons") or [],
            "handoff_ready": ready,
            "handoff_path": hp if ready else "",
            "handoff_prompt": build_handoff_prompt(s["conversation_id"], hp, s.get("title") or ""),
            "last_alert_at": s.get("last_alert_at") or "",
        }
    return {
        "enabled": bool(cfg.get("enabled", True)),
        "redCount": len(red_sessions),
        "yellowCount": len(yellow_sessions),
        "trackedCount": len(sessions),
        "notifyYellow": notify_yellow,
        "archiveAfterDays": int(cfg.get("archive_after_days") or 3),
        "compressorAgent": cfg.get("compressor_agent") or "zcode",
        "compressorModel": cfg.get("compressor_model") or "",
        "topAlert": top_alert,
    }


def list_watchdog_payload(
    *,
    project_id: Optional[str] = None,
    workspace_path: Optional[str] = None,
    refresh: bool = False,
    db: Optional[Path] = None,
) -> Dict[str, Any]:
    """Full payload for Cockpit UI GET /api/watchdog/sessions."""
    if refresh or (time.time() - _DEFAULT_LAST_POLL_TS > 15.0):
        try:
            poll_once(db=db)
        except Exception:
            pass
    cfg = get_watchdog_config(db=db)
    all_sessions = list_watchdog_sessions(limit=50, db=db)

    projects_map: Dict[str, Dict[str, Any]] = {}
    for s in all_sessions:
        slug = project_slug(s.get("project_id") or "", s.get("workspace_path") or "")
        p = projects_map.get(slug)
        if p is None:
            p = {
                "slug": slug,
                "project_id": s.get("project_id") or "",
                "project_name": s.get("project_name") or "未归类项目",
                "workspace_path": s.get("workspace_path") or "",
                "total": 0,
                "red": 0,
                "yellow": 0,
                "handoffReady": 0,
            }
            projects_map[slug] = p
        p["total"] += 1
        if s.get("alert_level") == "red" and not s.get("muted_active"):
            p["red"] += 1
        elif s.get("alert_level") == "yellow" and not s.get("muted_active"):
            p["yellow"] += 1
        if s.get("handoff_path") and Path(s["handoff_path"]).is_file():
            p["handoffReady"] += 1

    filtered = all_sessions
    if project_id:
        filtered = [s for s in filtered if s.get("project_id") == project_id]
    if workspace_path:
        norm = str(Path(workspace_path).expanduser().resolve()).rstrip("/")
        filtered = [
            s for s in filtered
            if (s.get("workspace_path") or "").rstrip("/") == norm
        ]

    enriched: List[Dict[str, Any]] = []
    for s in filtered:
        hp = s.get("handoff_path") or ""
        ready = bool(hp and Path(hp).is_file())
        slug = project_slug(s.get("project_id") or "", s.get("workspace_path") or "")
        default_hp = hp or str(handoff_file_for(s.get("project_id") or "", s.get("workspace_path") or "", s["conversation_id"]))
        enriched.append({
            **s,
            "project_slug": slug,
            "handoff_ready": ready,
            "handoff_prompt": build_handoff_prompt(s["conversation_id"], default_hp, s.get("title") or ""),
            "skip_auto_compress": (
                int(s.get("context_tokens") or 0) < _MIN_COMPRESS_TOKENS
                and int(s.get("latest_step_index") or -1) < _MIN_COMPRESS_STEPS
            ),
        })

    enriched.sort(
        key=lambda x: (
            1 if x.get("is_busy") else 0,
            str(x.get("last_modified_at") or ""),
        ),
        reverse=True,
    )

    projects_list = sorted(
        projects_map.values(),
        key=lambda x: (-x["red"], -x["yellow"], -x["total"], x["project_name"]),
    )
    return {
        "config": cfg,
        "summary": get_watchdog_summary(db=db),
        "projects": projects_list,
        "sessions": enriched,
        "recent_launch": get_recent_handoff_launch(),
    }


def mute_session(
    conv_id: str,
    *,
    minutes: int = 120,
    until_checkpoint: bool = False,
    unmute: bool = False,
    db: Optional[Path] = None,
) -> Dict[str, Any]:
    sess = get_watchdog_session(conv_id, db=db)
    if not sess:
        return {"ok": False, "error": f"未找到会话: {conv_id}"}
    if unmute:
        updated = update_watchdog_session(conv_id, db=db, muted_until=None, mute_until_checkpoint=0)
    elif until_checkpoint:
        updated = update_watchdog_session(conv_id, db=db, muted_until=None, mute_until_checkpoint=1)
    else:
        safe_min = max(1, min(int(minutes or 120), 24 * 60))
        until_iso = (datetime.now(timezone.utc) + timedelta(minutes=safe_min)).isoformat(timespec="seconds").replace("+00:00", "Z")
        updated = update_watchdog_session(conv_id, db=db, muted_until=until_iso, mute_until_checkpoint=0)
    events.publish("watchdog_update", {"conversation_id": conv_id, "action": "mute"})
    return {"ok": True, "session": updated}


def link_session_parent(
    conv_id: str,
    parent_conv_id: str,
    *,
    db: Optional[Path] = None,
) -> Dict[str, Any]:
    """Manually binds or unbinds a same-project relay parent session for task continuity."""
    sess = get_watchdog_session(conv_id, db=db)
    if not sess:
        return {"ok": False, "error": f"未找到会话: {conv_id}"}
    parent_id = (parent_conv_id or "").strip()
    if not parent_id:
        updated = update_watchdog_session(
            conv_id,
            db=db,
            parent_conv_id="",
            chain_root_id=conv_id,
            chain_depth=1,
            chain_link_source="",
        )
        events.publish("watchdog_update", {"conversation_id": conv_id, "action": "unlink"})
        return {"ok": True, "session": updated}
    if parent_id == conv_id:
        return {"ok": False, "error": "不能将窗口关联到自身"}
    parent_sess = get_watchdog_session(parent_id, db=db)
    if not parent_sess:
        return {"ok": False, "error": f"未找到上游会话: {parent_id}"}
    if not _same_project(sess, parent_sess):
        return {"ok": False, "error": "只能关联同一项目内的交接单（严格分项目隔离）"}

    root_id = parent_sess.get("chain_root_id") or parent_id
    depth = int(parent_sess.get("chain_depth") or 1) + 1
    updated = update_watchdog_session(
        conv_id,
        db=db,
        parent_conv_id=parent_id,
        chain_root_id=root_id,
        chain_depth=depth,
        chain_link_source="manual",
    )
    events.publish("watchdog_update", {"conversation_id": conv_id, "action": "link", "parent_conv_id": parent_id})
    return {"ok": True, "session": updated}


def start_watchdog(stop_event: Optional[threading.Event] = None) -> threading.Thread:
    """Starts the background read-only Antigravity context watchdog daemon thread."""
    stop = stop_event or threading.Event()

    def _loop() -> None:
        # Initial quick delay so HTTP server binds immediately
        if stop.wait(0.4):
            return
        while not stop.is_set():
            interval = 8.0
            try:
                cfg = get_watchdog_config()
                res = poll_once()
                base = max(1.0, float(cfg.get("poll_interval_sec") or 3))
                interval = base if res.get("busy") else max(base, 8.0)
            except Exception:
                interval = 10.0
            stop.wait(interval)

    t = threading.Thread(target=_loop, name="agenthub-context-watchdog", daemon=True)
    t.start()
    return t
