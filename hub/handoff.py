"""Sanitized transcript distiller, secret redactor, project-isolated rolling compressor, and handoff launcher."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import data_dir, events, get_agent_order
from .adapters import _zcode_is_ready, locate_cli, run_agent
from .db import (
    get_watchdog_config,
    get_watchdog_session,
    list_budgets,
    list_watchdog_sessions,
    update_watchdog_session,
    utc_now,
)

_COMPRESS_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="agenthub-handoff")
_CONV_LOCKS_GUARD = threading.Lock()
_CONV_LOCKS: Dict[str, threading.Lock] = {}

AUTO_PREFERENCE_ORDER = ("zcode", "minimax", "workbuddy", "gemini", "claude", "codex", "opencode", "aider")

_MAX_DELTA_CHARS = 12000
_MAX_BASE_MD_CHARS = 4500
_MAX_ITEM_CHARS = 1200
_MAX_ERROR_CHARS = 400
_HANDOFF_REF_RE = re.compile(r"handoffs/[^/\s`'\"]+/([A-Za-z0-9_-]{8,})/HANDOFF\.md", re.IGNORECASE)
_FENCED_BLOCK_RE = re.compile(r"```[\s\S]*?```")
_SENSITIVE_NAME_TOKENS = (
    ".env", "credential", "credentials", "id_rsa", "id_ed25519", "id_ecdsa",
    "authorized_keys", ".pem", ".key", ".p12", ".pfx", ".keystore", "hub.db",
)

# Double-layer secret redaction rules (ordered from broad blocks to specific tokens)
_REDACT_PATTERNS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"(?i)\b(authorization\s*:\s*)(?:bearer|basic|token)\s+[^\s'\";,\r\n]{6,}"), r"\1[REDACTED_AUTH]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-+/=]{12,}"), "Bearer [REDACTED_TOKEN]"),
    (re.compile(r"(?i)\b(cookie\s*:\s*)[^\r\n]{8,}"), r"\1[REDACTED_COOKIE]"),
    (re.compile(r"\b(?:sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{22,}|AIza[0-9A-Za-z\-_]{25,}|xox[baprs]-[A-Za-z0-9\-]{16,}|AKIA[0-9A-Z]{16})\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"(?i)\b([A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE_KEY)[A-Z0-9_]*)\s*([:=])\s*['\"]?([^\s'\",;]{8,})['\"]?"), r"\1\2[REDACTED_ENV]"),
]

_FAIL_KEYWORDS = ("error", "exception", "traceback", "failed", "failure", "panic", "fatal", "mismatch", "errno")


def _get_conv_lock(conv_id: str) -> threading.Lock:
    with _CONV_LOCKS_GUARD:
        lock = _CONV_LOCKS.get(conv_id)
        if lock is None:
            lock = threading.Lock()
            _CONV_LOCKS[conv_id] = lock
        return lock


def redact_secrets(text: str) -> Tuple[str, int]:
    """Masks tokens, API keys, cookies, private keys, and sensitive env assignments."""
    if not text:
        return "", 0
    total = 0
    out = str(text)
    for pattern, repl in _REDACT_PATTERNS:
        out, n = pattern.subn(repl, out)
        total += n
    return out, total


def _is_sensitive_target(path_str: str) -> bool:
    low = (path_str or "").lower()
    if any(part in low for part in ("/.ssh/", "/.gnupg/", "/.aws/", "/.workbuddy-key-fallback/")):
        return True
    name = os.path.basename(low)
    if name == ".env" or name.startswith(".env."):
        return True
    return any(tok in name for tok in _SENSITIVE_NAME_TOKENS if tok != ".env")


def _sanitize_slug_part(text: str, fallback: str = "project") -> str:
    s = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff._-]+", "_", (text or "").strip())
    s = s.strip("._-")
    return (s[:40] if s else fallback)


def project_slug(project_id: str, workspace_path: str) -> str:
    """Deterministic project-isolated directory slug."""
    pid = (project_id or "").strip()
    ws = (workspace_path or "").strip().rstrip("/")
    if not pid and not ws:
        return "unassigned"
    base = os.path.basename(ws) if ws else pid[:12]
    hash_src = f"{pid}|{ws}".encode("utf-8", errors="ignore")
    short_hash = hashlib.sha1(hash_src).hexdigest()[:8]
    return f"{_sanitize_slug_part(base, 'proj')}-{short_hash}"


def handoff_root() -> Path:
    return data_dir() / "handoffs"


def handoff_dir_for(project_id: str, workspace_path: str, conv_id: str) -> Path:
    return handoff_root() / project_slug(project_id, workspace_path) / str(conv_id).strip()


def handoff_file_for(project_id: str, workspace_path: str, conv_id: str) -> Path:
    return handoff_dir_for(project_id, workspace_path, conv_id) / "HANDOFF.md"


def project_latest_index_path(project_id: str, workspace_path: str) -> Path:
    return handoff_root() / "by-project" / project_slug(project_id, workspace_path) / "LATEST.json"


_RECENT_LAUNCH_TTL_SEC = 600


def recent_launch_path() -> Path:
    return handoff_root() / "LAST_LAUNCH.json"


def _record_recent_handoff_launch(session: Dict[str, Any], handoff_path: str) -> Dict[str, Any]:
    record: Dict[str, Any] = {
        "conversation_id": str(session.get("conversation_id") or ""),
        "title": str(session.get("title") or ""),
        "project_id": str(session.get("project_id") or ""),
        "project_name": str(session.get("project_name") or ""),
        "workspace_path": str(session.get("workspace_path") or ""),
        "handoff_path": str(handoff_path),
        "launched_at": utc_now(),
        "launched_ts": time.time(),
    }
    try:
        _atomic_write_text(
            recent_launch_path(),
            json.dumps(record, ensure_ascii=False, indent=2) + "\n",
        )
    except Exception:
        pass
    return record


def get_recent_handoff_launch(
    *,
    max_age_sec: int = _RECENT_LAUNCH_TTL_SEC,
    now_ts: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    path = recent_launch_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        launched_ts = float(data.get("launched_ts") or 0)
    except Exception:
        return None
    age_sec = (now_ts if now_ts is not None else time.time()) - launched_ts
    if age_sec < 0:
        age_sec = 0.0
    if age_sec > max_age_sec:
        return None
    hp = str(data.get("handoff_path") or "")
    if not hp or not Path(hp).is_file():
        return None
    return {**data, "age_sec": round(age_sec, 1)}


def _atomic_write_text(path: Path, content: str, *, backup_prev: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if backup_prev and path.is_file():
        prev_path = path.with_name("HANDOFF.prev.md")
        try:
            prev_tmp_fd, prev_tmp = tempfile.mkstemp(prefix=".prev_", dir=str(path.parent))
            with os.fdopen(prev_tmp_fd, "w", encoding="utf-8") as pf:
                pf.write(path.read_text(encoding="utf-8", errors="replace"))
            os.replace(prev_tmp, str(prev_path))
        except Exception:
            pass
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_path, str(path))
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass
        raise


def build_handoff_prompt(conv_id: str, handoff_path: str, title: str = "") -> str:
    """Short 2-line instruction referencing the local HANDOFF.md path (auto-detected as relay link)."""
    title_hint = f"（续接：{title.strip()[:40]}）" if title and title.strip() else ""
    return (
        f"请先完整阅读交接单 `{handoff_path}`{title_hint}，"
        "确认当前目标、已定决策、改动清单与未完待办后，"
        "直接从第 6 节「建议新窗口首句执行动作」继续推进，无需重复背景说明。"
    )


def _update_project_latest_index(session: Dict[str, Any]) -> None:
    pid = session.get("project_id") or ""
    ws = session.get("workspace_path") or ""
    idx_path = project_latest_index_path(pid, ws)
    items: List[Dict[str, Any]] = []
    if idx_path.is_file():
        try:
            raw = json.loads(idx_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("handoffs"), list):
                items = [x for x in raw["handoffs"] if isinstance(x, dict)]
        except Exception:
            items = []

    cid = session.get("conversation_id") or ""
    hp = session.get("handoff_path") or ""
    entry = {
        "conversation_id": cid,
        "title": session.get("title") or cid[:8],
        "project_id": pid,
        "project_name": session.get("project_name") or "",
        "workspace_path": ws,
        "handoff_path": hp,
        "alert_level": session.get("alert_level") or "green",
        "context_tokens": int(session.get("context_tokens") or 0),
        "latest_step_index": int(session.get("latest_step_index") or -1),
        "chain_depth": int(session.get("chain_depth") or 1),
        "parent_conv_id": session.get("parent_conv_id") or "",
        "compress_status": session.get("compress_status") or "ready",
        "compressor_used": session.get("compressor_used") or "",
        "prompt": build_handoff_prompt(cid, hp, session.get("title") or ""),
        "updated_at": session.get("last_compressed_at") or utc_now(),
    }
    items = [entry] + [x for x in items if x.get("conversation_id") != cid]
    items = items[:12]
    payload = {
        "project_slug": project_slug(pid, ws),
        "project_id": pid,
        "project_name": session.get("project_name") or "",
        "workspace_path": ws,
        "updated_at": utc_now(),
        "latest": items[0] if items else None,
        "handoffs": items,
    }
    _atomic_write_text(idx_path, json.dumps(payload, ensure_ascii=False, indent=2), backup_prev=False)


_XML_META_BLOCK_RE = re.compile(
    r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>[\s\S]*?</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>",
    re.IGNORECASE,
)
_USER_REQUEST_TAG_RE = re.compile(r"</?USER_REQUEST>", re.IGNORECASE)
_XML_ONLY_LINE_RE = re.compile(r"^\s*</?[A-Za-z0-9_:-]+(?:\s+[^>]*)?>\s*$")


def _extract_user_goal_text(raw: str) -> str:
    """Strips Antigravity XML wrappers and metadata blocks from USER_INPUT text."""
    if not raw:
        return ""
    cleaned = _XML_META_BLOCK_RE.sub("", str(raw))
    cleaned = _USER_REQUEST_TAG_RE.sub("", cleaned).strip()
    lines = [ln.strip() for ln in cleaned.splitlines()]
    meaningful = [ln for ln in lines if ln and not _XML_ONLY_LINE_RE.match(ln)]
    if not meaningful:
        return ""
    return "\n".join(meaningful).strip()


def _truncate_at_line(text: str, limit: int = 360) -> str:
    s = (text or "").strip()
    if len(s) <= limit:
        return s
    cut = s.rfind("\n", 0, limit)
    if cut >= limit // 2:
        out = s[:cut].rstrip()
    else:
        out = s[:limit].rstrip()
    if out.count("```") % 2 == 1:
        out += "\n```"
    return out + "…"


def _collapse_large_blocks(text: str, limit: int = _MAX_ITEM_CHARS) -> str:
    def _shrink_fence(match: re.Match) -> str:
        blk = match.group(0)
        if len(blk) <= 420:
            return blk
        head = blk[:140].rstrip()
        tail = blk[-100:].lstrip()
        return f"{head}\n...（代码块原长 {len(blk)} 字符，已省略中间部分）...\n{tail}"

    cleaned = _FENCED_BLOCK_RE.sub(_shrink_fence, text or "").strip()
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].rstrip() + f"\n…（截断，原长 {len(cleaned)} 字符）"
    return cleaned


def _summarize_tool_calls(tool_calls: Any) -> Tuple[List[str], List[str]]:
    """Returns (compact_descriptions, touched_file_paths)."""
    descs: List[str] = []
    touched: List[str] = []
    if not isinstance(tool_calls, list):
        return descs, touched
    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        name = str(tc.get("name") or "").strip()
        args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        if name in ("edit_file", "write_file"):
            p = str(args.get("Path") or args.get("path") or "").strip()
            if p:
                if _is_sensitive_target(p):
                    descs.append(f"{name}(敏感文件已隐去)")
                else:
                    touched.append(p)
                    descs.append(f"{name}({p})")
        elif name == "run_command":
            summary = str(args.get("toolSummary") or "").strip()
            cmd = str(args.get("CommandLine") or "").strip().replace("\n", " ")[:120]
            if summary:
                descs.append(f"cmd[{summary}]: {cmd}")
            elif cmd:
                descs.append(f"cmd: {cmd}")
        elif name == "read_file":
            p = str(args.get("Path") or args.get("path") or "").strip()
            if p and not _is_sensitive_target(p):
                descs.append(f"read({os.path.basename(p)})")
        elif name in ("call_mcp_tool", "invoke_subagent"):
            sub_name = str(args.get("ToolName") or args.get("Role") or name).strip()
            descs.append(f"{name}({sub_name})")
        elif name:
            descs.append(name)
    return descs, touched


def distill_transcript_delta(
    transcript_path: Path,
    since_step: int = -1,
    max_chars: int = _MAX_DELTA_CHARS,
) -> Dict[str, Any]:
    """Distills transcript records with step_index > since_step into a bounded, redacted summary."""
    raw_items: List[Dict[str, Any]] = []
    if transcript_path and transcript_path.is_file():
        with open(transcript_path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if not isinstance(obj, dict):
                    continue
                step_idx = obj.get("step_index")
                if not isinstance(step_idx, int):
                    continue
                if step_idx <= since_step:
                    continue
                raw_items.append(obj)

    last_step_seen = max((it.get("step_index", -1) for it in raw_items), default=since_step)

    # Anchor from the latest CHECKPOINT inside this delta if present
    checkpoint_summary = ""
    checkpoint_step = -1
    last_cp_pos = -1
    for i, it in enumerate(raw_items):
        if it.get("type") == "CHECKPOINT":
            last_cp_pos = i
            checkpoint_step = int(it.get("step_index", -1))
    if last_cp_pos >= 0:
        cp_text = str(raw_items[last_cp_pos].get("content") or "")
        checkpoint_summary = _collapse_large_blocks(cp_text, limit=3000)
        raw_items = raw_items[last_cp_pos + 1:]

    entries: List[str] = []
    user_goals: List[str] = []
    conclusions: List[str] = []
    errors: List[str] = []
    touched_files: List[str] = []
    seen_files = set()
    redacted_total = 0

    def _clean(txt: str) -> str:
        nonlocal redacted_total
        redacted, cnt = redact_secrets(txt)
        redacted_total += cnt
        return redacted

    if checkpoint_summary:
        entries.append(f"[CHECKPOINT step={checkpoint_step}] {_clean(checkpoint_summary)}")

    for it in raw_items:
        etype = str(it.get("type") or "")
        step = int(it.get("step_index", -1))

        if etype == "USER_INPUT":
            extracted = _extract_user_goal_text(str(it.get("content") or ""))
            content = _clean(_collapse_large_blocks(extracted, limit=_MAX_ITEM_CHARS))
            if content:
                user_goals.append(content)
                entries.append(f"[USER step={step}] {content}")

        elif etype == "PLANNER_RESPONSE":
            content = str(it.get("content") or "").strip()
            tcs, touched = _summarize_tool_calls(it.get("tool_calls"))
            for fp in touched:
                if fp not in seen_files:
                    seen_files.add(fp)
                    touched_files.append(fp)
            parts: List[str] = []
            if content:
                c_txt = _clean(_collapse_large_blocks(content, limit=_MAX_ITEM_CHARS))
                parts.append(c_txt)
                conclusions.append(c_txt)
            if tcs:
                parts.append("工具调用: " + _clean("; ".join(tcs[:10])))
            if it.get("error"):
                err_txt = _clean(str(it["error"])[:_MAX_ERROR_CHARS])
                errors.append(f"step={step}: {err_txt}")
                parts.append(f"ERROR: {err_txt}")
            if parts:
                entries.append(f"[MODEL step={step}] " + " | ".join(parts))

        elif etype == "GENERIC":
            exit_code = it.get("exit_code")
            err = str(it.get("error") or "").strip()
            content = str(it.get("content") or "")
            has_nonzero = exit_code is not None and int(exit_code or 0) != 0
            tail = content[-400:] if content else ""
            has_fail_kw = any(kw in tail.lower() for kw in _FAIL_KEYWORDS) and len(content) < 4000
            if err or has_nonzero:
                snippet = _clean((err or tail)[:_MAX_ERROR_CHARS])
                errors.append(f"step={step} exit={exit_code}: {snippet}")
                entries.append(f"[TOOL_ERR step={step} exit={exit_code}] {snippet}")
            elif "agenthub" in content.lower() and ("## " in content or "综合结论" in content):
                entries.append(f"[EXT_REVIEW step={step}] {_clean(content[:600])}")
            elif has_fail_kw and ("traceback" in tail.lower() or "assertionerror" in tail.lower() or "error:" in tail.lower()):
                snippet = _clean(tail[:_MAX_ERROR_CHARS])
                errors.append(f"step={step}: {snippet}")
                entries.append(f"[TOOL_WARN step={step}] {snippet}")

        elif etype == "ERROR_MESSAGE":
            err_code = it.get("error_code") or ""
            err = _clean(str(it.get("error") or "")[:300])
            if err or err_code:
                errors.append(f"step={step} code={err_code}: {err}")
                entries.append(f"[ERROR step={step} code={err_code}] {err}")

    # Enforce hard character budget: keep checkpoint + first user goal + most recent entries
    serialized = "\n".join(entries)
    if len(serialized) > max_chars:
        kept_head: List[str] = []
        head_budget = min(2200, max_chars // 3)
        for line in entries:
            if line.startswith("[CHECKPOINT") or (line.startswith("[USER") and not any(x.startswith("[USER") for x in kept_head)):
                if sum(len(x) + 1 for x in kept_head) + len(line) <= head_budget:
                    kept_head.append(line)
        tail_lines: List[str] = []
        rem = max_chars - sum(len(x) + 1 for x in kept_head) - 64
        for line in reversed(entries):
            if line in kept_head:
                continue
            if len(line) + 1 <= rem:
                tail_lines.append(line)
                rem -= len(line) + 1
            else:
                if rem > 120:
                    tail_lines.append(line[:rem - 12] + "…")
                break
        tail_lines.reverse()
        combined = kept_head + ["…（中间步骤已按预算裁剪）…"] + tail_lines
        serialized = "\n".join(combined)[:max_chars]

    return {
        "since_step": since_step,
        "last_step_seen": last_step_seen,
        "checkpoint_step": checkpoint_step,
        "checkpoint_summary": checkpoint_summary,
        "delta_text": serialized,
        "item_count": len(entries),
        "user_goals": user_goals[:5],
        "conclusions": conclusions[-4:],
        "errors": errors[-6:],
        "touched_files": touched_files[:40],
        "redacted_count": redacted_total,
    }


def detect_handoff_reference(
    transcript_path: Path,
    current_conv_id: str,
    same_project_sessions: List[Dict[str, Any]],
) -> Optional[str]:
    """Detects if early USER_INPUT in this window references a same-project session's HANDOFF.md."""
    if not transcript_path or not transcript_path.is_file():
        return None
    if not same_project_sessions:
        return None

    # Build lookup of full IDs and >=8-char prefixes belonging ONLY to this project
    by_full = {s["conversation_id"]: s["conversation_id"] for s in same_project_sessions if s.get("conversation_id") and s["conversation_id"] != current_conv_id}
    if not by_full:
        return None

    checked = 0
    try:
        with open(transcript_path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if checked >= 3:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if obj.get("type") != "USER_INPUT":
                    continue
                checked += 1
                text = str(obj.get("content") or "")
                for match in _HANDOFF_REF_RE.finditer(text):
                    ref_id = match.group(1)
                    if ref_id in by_full:
                        return ref_id
                    for full_id in by_full:
                        if full_id.startswith(ref_id) or ref_id.startswith(full_id[:8]):
                            return full_id
    except Exception:
        return None
    return None


def pick_compressor_agent(cfg: Dict[str, Any]) -> Tuple[Optional[str], str]:
    """Selects a healthy CLI compressor agent + model spec (prefers configured agent, defaults zcode)."""
    preferred = str(cfg.get("compressor_agent") or "zcode").strip().lower()
    explicit_model = str(cfg.get("compressor_model") or "").strip()
    budgets = list_budgets()
    known = set(get_agent_order())
    now_iso = utc_now()

    def _is_usable(aid: str) -> bool:
        if aid not in known or aid == "antigravity":
            return False
        b = budgets.get(aid) or {}
        if not b.get("enabled", True):
            return False
        cd = b.get("cooldown_until")
        if cd and str(cd) > now_iso:
            return False
        if not locate_cli(aid):
            return False
        if aid == "zcode" and not _zcode_is_ready():
            return False
        return True

    if preferred and preferred != "auto":
        if _is_usable(preferred):
            return preferred, explicit_model
        # Explicit agent unavailable -> fall back to healthy auto list without explicit agent's model
        for cand in AUTO_PREFERENCE_ORDER:
            if cand != preferred and _is_usable(cand):
                return cand, ""
        return None, ""

    for cand in AUTO_PREFERENCE_ORDER:
        if _is_usable(cand):
            return cand, (explicit_model if cand == "zcode" else "")
    return None, ""


def _build_metadata_header(
    session: Dict[str, Any],
    *,
    last_step: int,
    compressor_label: str,
    redacted_count: int,
    source_tag: str,
) -> str:
    title = session.get("title") or session["conversation_id"][:8]
    proj = session.get("project_name") or session.get("project_id") or "未归类项目"
    ws = session.get("workspace_path") or "(无工作区路径)"
    tokens = int(session.get("context_tokens") or 0)
    level = session.get("alert_level") or "green"
    chain_line = ""
    if session.get("parent_conv_id"):
        chain_line = f"\n> 任务接力链：第 {session.get('chain_depth', 2)} 窗 · 延续自 `{session['parent_conv_id'][:8]}`（根会话 `{str(session.get('chain_root_id') or '')[:8]}`）"
    return (
        f"# 会话交接单：{title}\n"
        f"> 所属项目：{proj} | 工作区：`{ws}`\n"
        f"> 来源会话：`{session['conversation_id']}` | 覆盖进度：Step 0 ~ Step {max(0, last_step)} | 当前水位：{tokens:,} tokens ({level}){chain_line}\n"
        f"> 生成方式：{compressor_label} (`{source_tag}`) | 更新时间：{utc_now()} | 脱敏处理：{redacted_count} 处\n"
    )


def build_local_fallback_handoff(
    session: Dict[str, Any],
    prev_md: str,
    delta: Dict[str, Any],
    parent_md: str = "",
) -> str:
    """Zero-dependency deterministic fallback summary when external CLIs are unavailable/failed."""
    goals = delta.get("user_goals") or []
    conclusions = delta.get("conclusions") or []
    touched = delta.get("touched_files") or []
    errors = delta.get("errors") or []

    dedup_goals: List[str] = []
    for raw_g in goals:
        g_clean = _extract_user_goal_text(raw_g)
        first_ln = g_clean.splitlines()[0].strip()[:240] if g_clean else ""
        if first_ln and (not dedup_goals or dedup_goals[-1] != first_ln):
            dedup_goals.append(first_ln)
    goal_lines = "\n".join(f"- {g}" for g in dedup_goals[-3:]) if dedup_goals else "- 请结合上一版交接单或用户最新指令继续推进。"
    if not dedup_goals and (parent_md or prev_md):
        goal_lines = "- 延续上一版/上游窗口既定核心目标（详见下方历史摘录）。"

    file_lines = "\n".join(f"- `{fp}`" for fp in touched[:20]) if touched else "- 本段增量未检测到直接文件编辑记录。"
    err_lines = "\n".join(f"- {e[:260]}" for e in errors[-5:]) if errors else "- 本段增量无显著报错。"
    conc_lines = "\n".join(f"- {_truncate_at_line(c, 360)}" for c in conclusions[-2:]) if conclusions else "- 暂无额外文字结论（以工具改动与上一版交接单为准）。"

    latest_goal_hint = f"并围绕目标「{dedup_goals[-1][:80]}」" if dedup_goals else ""
    first_action = f"先检查上述改动文件与当前工作区状态，{latest_goal_hint}确认上一窗最新进度后直接推进未完待办。"
    if touched:
        first_action = f"先读取最近修改的文件 `{touched[-1]}` 并核对状态，{latest_goal_hint}继续处理未完待办或验证改动。"

    carry_note = ""
    base = prev_md or parent_md
    if base:
        snippet = base.strip()
        if len(snippet) > 1200:
            snippet = snippet[:1200] + "\n…"
        carry_note = f"\n\n---\n### 附：承接的历史交接单摘录\n{snippet}\n"

    return (
        "## 1. 当前核心目标\n"
        f"{goal_lines}\n\n"
        "## 2. 已确认的架构与关键决策\n"
        f"{conc_lines}\n\n"
        "## 3. 已修改 / 涉及的关键文件与进展\n"
        f"{file_lines}\n\n"
        "## 4. 未完待办（按优先级）\n"
        "1. [ ] 核对最近改动与报错，确认当前阶段验收结果。\n"
        "2. [ ] 根据用户最新需求继续完成剩余实现或验证。\n\n"
        "## 5. 踩过的坑与约束（新窗口务必遵守）\n"
        f"{err_lines}\n\n"
        "## 6. 建议新窗口首句执行动作\n"
        f"{first_action}"
        f"{carry_note}\n"
    )


def _build_compression_prompt(
    session: Dict[str, Any],
    base_md: str,
    delta: Dict[str, Any],
    *,
    is_relay_seed: bool,
) -> str:
    proj = session.get("project_name") or "未归类项目"
    ws = session.get("workspace_path") or ""
    title = session.get("title") or session["conversation_id"][:8]
    base_label = "【上游接力窗口的交接单（请继承其核心背景与约束，并融入本窗口新进展）】" if is_relay_seed else "【上一版交接单（请在其基础上增量更新，不要丢掉仍有效的决策与待办）】"
    base_block = f"{base_label}\n{base_md[:_MAX_BASE_MD_CHARS]}\n" if base_md.strip() else "【上一版交接单】无（这是本任务链的首版交接单）。\n"
    touched = "\n".join(f"- {p}" for p in (delta.get("touched_files") or [])[:25]) or "（无）"
    return (
        "你是 Agent Hub 的外置上下文压缩 Sidecar。请将下面同一项目会话的增量记录压缩为一份高密度、零废话、可直接交接给新 Antigravity 窗口的中文 Markdown 交接单正文。\n"
        "要求：\n"
        "1. 严格按以下 6 个二级标题输出（不要输出多余开场白或 metadata 引用头，总长度控制在 2200 字以内）：\n"
        "   - ## 1. 当前核心目标\n"
        "   - ## 2. 已确认的架构与关键决策\n"
        "   - ## 3. 已修改 / 涉及的关键文件与进展\n"
        "   - ## 4. 未完待办（按优先级）\n"
        "   - ## 5. 踩过的坑与约束（新窗口务必遵守）\n"
        "   - ## 6. 建议新窗口首句执行动作\n"
        "2. 保留精确文件路径、关键配置值、用户拍板的决策和未解决报错；删除寒暄与重复过程。\n"
        "3. 如果出现 CHECKPOINT，请以其为新基座，不要把已完成的旧账误写为待办。\n"
        "4. 不要编造未在输入中出现的路径或结论；不要输出任何密钥或 Token。\n\n"
        f"项目：{proj} | 工作区：{ws}\n"
        f"窗口标题：{title} | 本段新增区间：Step > {delta.get('since_step', -1)} ~ Step {delta.get('last_step_seen', -1)}\n\n"
        f"{base_block}\n"
        f"【本段涉及修改的文件】\n{touched}\n\n"
        f"【本段清洗后的增量轨迹】\n{delta.get('delta_text') or '（本段无新增有效步骤）'}\n"
    )


def _strip_leading_h1_meta(body: str) -> str:
    txt = (body or "").strip()
    m = re.search(r"(^##\s+1\..*)", txt, flags=re.MULTILINE | re.DOTALL)
    if m:
        return m.group(1).strip()
    return txt


def compress_session(
    conv_id: str,
    *,
    force_full: bool = False,
    manual: bool = False,
    db: Optional[Path] = None,
    runner: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Runs incremental (or full) sanitized compression for a single Antigravity conversation."""
    lock = _get_conv_lock(conv_id)
    if not lock.acquire(blocking=False):
        return {"ok": False, "busy": True, "error": "该窗口正在压缩中，请稍候"}
    try:
        session = get_watchdog_session(conv_id, db=db)
        if not session:
            return {"ok": False, "error": f"未找到监控会话: {conv_id}"}
        if not manual and session.get("archived"):
            return {"ok": True, "skipped": True, "reason": "archived", "conversation_id": conv_id}

        cfg = get_watchdog_config(db=db)
        tpath = Path(session["transcript_path"]) if session.get("transcript_path") else None
        if not tpath or not tpath.is_file():
            update_watchdog_session(conv_id, db=db, compress_status="error", compress_error="未找到 transcript.jsonl")
            return {"ok": False, "error": "未找到 transcript.jsonl"}

        hp = handoff_file_for(session.get("project_id") or "", session.get("workspace_path") or "", conv_id)
        prev_md = hp.read_text(encoding="utf-8", errors="replace") if (hp.is_file() and not force_full) else ""

        # If first compression on a relay-chain window, seed from same-project parent HANDOFF.md
        parent_md = ""
        is_relay_seed = False
        if not prev_md and session.get("parent_conv_id"):
            parent_sess = get_watchdog_session(session["parent_conv_id"], db=db)
            if parent_sess and parent_sess.get("handoff_path"):
                pp = Path(parent_sess["handoff_path"])
                if pp.is_file():
                    parent_md = pp.read_text(encoding="utf-8", errors="replace")
                    is_relay_seed = bool(parent_md.strip())

        since_step = -1 if (force_full or not prev_md) else int(session.get("last_compressed_step", -1))
        if not force_full and int(session.get("last_checkpoint_step", -1)) > since_step:
            since_step = int(session.get("last_checkpoint_step", -1)) - 1

        update_watchdog_session(conv_id, db=db, compress_status="running", compress_error="")
        delta = distill_transcript_delta(tpath, since_step=since_step, max_chars=_MAX_DELTA_CHARS)

        if not manual and delta.get("item_count", 0) == 0 and prev_md:
            update_watchdog_session(conv_id, db=db, compress_status="ready")
            return {"ok": True, "skipped": True, "handoff_path": str(hp)}

        base_md = prev_md or parent_md
        agent_id, model_spec = pick_compressor_agent(cfg)
        used_label = "local-fallback"
        source_tag = "fallback_local"
        compress_status = "fallback"
        compress_error = ""
        body_md = ""
        extra_redacted = 0

        if agent_id:
            prompt = _build_compression_prompt(session, base_md, delta, is_relay_seed=is_relay_seed)
            exec_fn = runner or run_agent
            try:
                res = exec_fn(
                    agent_id,
                    prompt,
                    cwd=None,
                    mode="readonly",
                    allow_read_tools=False,
                    model=(model_spec or None),
                    idle_timeout_sec=45,
                    max_timeout_sec=90,
                )
                out_text = str(getattr(res, "output_text", "") or "").strip()
                ok = bool(getattr(res, "ok", False))
                if ok and len(out_text) >= 60:
                    clean_out, extra_redacted = redact_secrets(_strip_leading_h1_meta(out_text))
                    body_md = clean_out
                    used_label = f"{agent_id}/{model_spec}" if model_spec else agent_id
                    source_tag = "external_cli"
                    compress_status = "ready"
                else:
                    err_raw = str(getattr(res, "error_text", "") or "返回内容过短或失败").strip()
                    compress_error = err_raw[:240]
            except Exception as exc:
                compress_error = str(exc)[:240]
        else:
            compress_error = "当前无可用外部压缩 CLI，已自动使用本地规则摘要"

        if not body_md:
            body_md = build_local_fallback_handoff(session, prev_md, delta, parent_md=parent_md)
            used_label = "local-fallback"
            source_tag = "fallback_local"
            compress_status = "fallback"

        total_redacted = int(delta.get("redacted_count", 0)) + extra_redacted
        last_step = max(int(delta.get("last_step_seen", -1)), int(session.get("latest_step_index", -1)))
        header = _build_metadata_header(
            session,
            last_step=last_step,
            compressor_label=used_label,
            redacted_count=total_redacted,
            source_tag=source_tag,
        )
        full_md = header + "\n" + body_md.strip() + "\n"
        _atomic_write_text(hp, full_md, backup_prev=True)

        new_version = int(session.get("handoff_version") or 0) + 1
        updated = update_watchdog_session(
            conv_id,
            db=db,
            compress_status=compress_status,
            last_compressed_step=last_step,
            last_compressed_tokens=int(session.get("context_tokens") or 0),
            last_compressed_at=utc_now(),
            compressor_used=used_label,
            handoff_path=str(hp),
            handoff_version=new_version,
            redacted_count=int(session.get("redacted_count") or 0) + total_redacted,
            compress_error=compress_error,
        )
        if updated:
            _update_project_latest_index(updated)
            events.publish(
                "handoff_ready",
                {
                    "conversation_id": conv_id,
                    "title": updated.get("title") or "",
                    "project_id": updated.get("project_id") or "",
                    "project_name": updated.get("project_name") or "",
                    "handoff_path": str(hp),
                    "handoff_version": new_version,
                    "compress_status": compress_status,
                    "compressor_used": used_label,
                    "last_compressed_step": last_step,
                    "prompt": build_handoff_prompt(conv_id, str(hp), updated.get("title") or ""),
                },
            )
        return {
            "ok": True,
            "conversation_id": conv_id,
            "handoff_path": str(hp),
            "handoff_version": new_version,
            "compress_status": compress_status,
            "compressor_used": used_label,
            "redacted_count": total_redacted,
            "compress_error": compress_error,
            "prompt": build_handoff_prompt(conv_id, str(hp), (updated or session).get("title") or ""),
            "session": updated,
        }
    finally:
        lock.release()


def enqueue_compression(conv_id: str, *, force_full: bool = False, manual: bool = False, db: Optional[Path] = None) -> None:
    """Queues an async compression task on the isolated single-worker executor."""
    def _job() -> None:
        try:
            compress_session(conv_id, force_full=force_full, manual=manual, db=db)
        except Exception as exc:
            try:
                update_watchdog_session(conv_id, db=db, compress_status="error", compress_error=str(exc)[:240])
            except Exception:
                pass

    _COMPRESS_EXECUTOR.submit(_job)


def read_handoff_bundle(conv_id: str, db: Optional[Path] = None) -> Dict[str, Any]:
    """Reads HANDOFF.md, optional HANDOFF.prev.md, and returns the 2-line handoff prompt."""
    session = get_watchdog_session(conv_id, db=db)
    if not session:
        return {"ok": False, "error": f"未找到会话: {conv_id}"}
    hp_str = session.get("handoff_path") or str(
        handoff_file_for(session.get("project_id") or "", session.get("workspace_path") or "", conv_id)
    )
    hp = Path(hp_str)
    prev_p = hp.with_name("HANDOFF.prev.md")
    exists = hp.is_file()
    md = hp.read_text(encoding="utf-8", errors="replace") if exists else ""
    prev_md = prev_p.read_text(encoding="utf-8", errors="replace") if prev_p.is_file() else ""
    return {
        "ok": True,
        "exists": exists,
        "handoff_path": str(hp),
        "markdown": md,
        "prev_markdown": prev_md,
        "prompt": build_handoff_prompt(conv_id, str(hp), session.get("title") or ""),
        "session": session,
    }


def launch_handoff_to_antigravity(conv_id: str, *, open_app: bool = True, copy_prompt: bool = True, db: Optional[Path] = None) -> Dict[str, Any]:
    """Ensures HANDOFF.md exists (local fallback if needed), copies 2-line prompt, and activates Antigravity."""
    session = get_watchdog_session(conv_id, db=db)
    if not session:
        return {"ok": False, "error": f"未找到会话: {conv_id}"}

    hp_str = session.get("handoff_path") or ""
    if not hp_str or not Path(hp_str).is_file():
        res = compress_session(conv_id, manual=True, db=db, runner=lambda *a, **kw: type("R", (), {"ok": False, "output_text": "", "error_text": "快速本地交接快照"})())
        if not res.get("ok"):
            return res
        hp_str = res["handoff_path"]
        session = res.get("session") or session

    prompt = build_handoff_prompt(conv_id, hp_str, session.get("title") or "")
    copied = False
    activated = False
    if copy_prompt:
        try:
            proc = subprocess.run(
                ["pbcopy"],
                input=prompt.encode("utf-8"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
            copied = proc.returncode == 0
        except Exception:
            copied = False

    if open_app and os.environ.get("AGENTHUB_DISABLE_OPEN_APP") != "1":
        try:
            proc = subprocess.run(
                ["open", "-a", "Antigravity"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=4,
            )
            activated = proc.returncode == 0
        except Exception:
            activated = False

    _record_recent_handoff_launch(session, hp_str)
    proj_name = str(session.get("project_name") or "").strip()
    if proj_name:
        tip = f"已复制交接指令并切到 Antigravity（目标项目：{proj_name}）；⌘N 新窗 → ⌘V 粘贴最稳（跨项目也精准），10 分钟内直接输入 /handoff 也会自动识别本次目标"
    else:
        tip = "已复制交接指令并切到 Antigravity；⌘N 新窗 → ⌘V 粘贴最稳，或 10 分钟内直接输入 /handoff"

    return {
        "ok": True,
        "conversation_id": conv_id,
        "title": session.get("title") or "",
        "project_name": proj_name,
        "workspace_path": session.get("workspace_path") or "",
        "handoff_path": hp_str,
        "prompt": prompt,
        "copied": copied,
        "activated": activated,
        "tip": tip,
    }
