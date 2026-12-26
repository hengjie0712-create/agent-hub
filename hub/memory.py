"""Read-only cross-agent local memory indexer with secret redaction and SQLite FTS5 search."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from .db import _ensure_db, utc_now, with_write_retry
from .handoff import distill_transcript_delta, redact_secrets
from .logging_util import get_logger

_LOG = get_logger("memory")

DEFAULT_MEMORY_AGENTS = [
    "antigravity", "claude", "codex", "workbuddy", "zcode", "minimax", "qoder", "hub",
]
_MAX_SUMMARY_CHARS = 900
_MAX_TITLE_CHARS = 120
_MAX_LIST_ITEMS = 6
_MAX_FILE_READ_BYTES = 128 * 1024

_TODO_RE = re.compile(
    r"(?:^\s*(?:[-*]\s*)?\[\s\]\s+.+|"
    r"\b(?:TODO|FIXME)\b[:\s]+.+|"
    r"(?:待办|下一步|还需要|尚未完成|稍后补|回头补|未完|记得去?)[:：\s]*.+)",
    re.IGNORECASE,
)
_ERR_RE = re.compile(
    r"(?:traceback|exception|error:|assertionerror|errno|timeout|timed out|failed|rate.?limit|429|报错|失败|超时|异常)",
    re.IGNORECASE,
)
_XML_TAG_RE = re.compile(r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|environment_context|system-reminder)[\s\S]*?</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|environment_context|system-reminder)>", re.IGNORECASE)
_TAG_LINE_RE = re.compile(r"^\s*</?[A-Za-z0-9_:-]+(?:\s+[^>]*)?>\s*$")
_SKIP_PROMPT_PREFIXES = (
    "<command-name", "<local-command", "<command-message", "<system-reminder",
    "<user-prompt-submit-hook", "<environment_context", "[Request interrupted",
)


def _clean_text(raw: str, limit: int = _MAX_SUMMARY_CHARS) -> str:
    if not raw:
        return ""
    s = _XML_TAG_RE.sub("", str(raw))
    s = s.replace("<USER_REQUEST>", "").replace("</USER_REQUEST>", "")
    lines = [ln.strip() for ln in s.splitlines() if ln.strip() and not _TAG_LINE_RE.match(ln)]
    joined = " ".join(lines)
    joined = re.sub(r"\s+", " ", joined).strip()
    redacted, _ = redact_secrets(joined)
    if len(redacted) > limit:
        return redacted[:limit].rstrip() + "…"
    return redacted


def _extract_todos_and_errors(texts: Iterable[str]) -> Tuple[List[str], List[str]]:
    todos: List[str] = []
    errors: List[str] = []
    seen_t: Set[str] = set()
    seen_e: Set[str] = set()
    for block in texts:
        if not block:
            continue
        for raw_ln in str(block).splitlines():
            ln = raw_ln.strip()
            if not ln or len(ln) < 6 or len(ln) > 280:
                continue
            if _TODO_RE.search(ln):
                cleaned = _clean_text(ln, limit=180)
                key = cleaned.lower()[:60]
                if cleaned and key not in seen_t and len(todos) < _MAX_LIST_ITEMS:
                    seen_t.add(key)
                    todos.append(cleaned)
            if _ERR_RE.search(ln):
                cleaned = _clean_text(ln, limit=180)
                key = cleaned.lower()[:60]
                if cleaned and key not in seen_e and len(errors) < _MAX_LIST_ITEMS:
                    seen_e.add(key)
                    errors.append(cleaned)
    return todos, errors


def _entry_id(source_agent: str, source_session_id: str) -> str:
    digest = hashlib.sha1(f"{source_agent}:{source_session_id}".encode("utf-8", errors="ignore")).hexdigest()[:16]
    return f"mem_{digest}"


def _iso_from_ts(ts: Any) -> str:
    if ts is None:
        return utc_now()
    if isinstance(ts, (int, float)):
        val = float(ts)
        if val > 10_000_000_000:
            val /= 1000.0
        try:
            return datetime.fromtimestamp(val, tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        except Exception:
            return utc_now()
    s = str(ts).strip()
    if not s:
        return utc_now()
    s_norm = s.replace(" ", "T").replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s_norm)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except Exception:
        return utc_now()


def _project_from_path(path_str: str) -> Tuple[str, str]:
    p = (path_str or "").strip().rstrip("/")
    if not p:
        return "", ""
    return os.path.basename(p) or p, p


def _decode_workspace_uri(raw: Optional[str]) -> Tuple[str, str]:
    if not raw:
        return "", ""
    try:
        items = json.loads(raw)
        if isinstance(items, list):
            for u in items:
                if isinstance(u, str) and u.startswith("file://"):
                    ws = urllib.parse.unquote(urllib.parse.urlparse(u).path).rstrip("/")
                    if ws:
                        return os.path.basename(ws) or ws, ws
    except Exception:
        pass
    return "", ""


def _read_tail_lines(path: Path, max_bytes: int = _MAX_FILE_READ_BYTES) -> List[str]:
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
                raw = fh.read(max_bytes)
                text = raw.decode("utf-8", errors="replace")
                lines = text.splitlines()
                return lines[1:] if len(lines) > 1 else lines
            raw = fh.read(size)
        return raw.decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []


def _read_head_lines(path: Path, limit: int = 30) -> List[str]:
    out: List[str] = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for ln in fh:
                out.append(ln)
                if len(out) >= limit:
                    break
    except OSError:
        pass
    return out


def _open_sqlite_ro(path: Path) -> Optional[sqlite3.Connection]:
    if not path.is_file():
        return None
    uri = f"file:{urllib.parse.quote(str(path))}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        return conn
    except Exception as exc:
        _LOG.debug("sqlite ro open failed for %s: %s", path.name, exc)
        return None


def _has_fts5(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_entries_fts' LIMIT 1"
        ).fetchone()
        return row is not None
    except Exception:
        return False


def _cursor_unchanged(conn: sqlite3.Connection, source_key: str, path: Path) -> Tuple[bool, int, float]:
    try:
        st = os.stat(path)
        inode = int(st.st_ino)
        mtime = float(st.st_mtime)
    except OSError:
        return True, 0, 0.0
    row = conn.execute(
        "SELECT inode, mtime FROM memory_cursors WHERE source_key = ?",
        (source_key,),
    ).fetchone()
    if row and int(row["inode"] or 0) == inode and abs(float(row["mtime"] or 0.0) - mtime) < 0.01:
        return True, inode, mtime
    return False, inode, mtime


def _save_cursor(conn: sqlite3.Connection, source_key: str, inode: int, offset: int, mtime: float) -> None:
    conn.execute(
        """
        INSERT INTO memory_cursors (source_key, inode, offset, mtime, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(source_key) DO UPDATE SET
            inode = excluded.inode,
            offset = excluded.offset,
            mtime = excluded.mtime,
            updated_at = excluded.updated_at
        """,
        (source_key, int(inode), int(offset), float(mtime), utc_now()),
    )


def _upsert_entry(conn: sqlite3.Connection, entry: Dict[str, Any], use_fts: bool) -> None:
    eid = _entry_id(entry["source_agent"], entry["source_session_id"])
    proj_name = _clean_text(entry.get("project_name") or "", limit=80)
    proj_path = str(entry.get("project_path") or "").strip()
    title = _clean_text(entry.get("title") or "", limit=_MAX_TITLE_CHARS) or f"{entry['source_agent']} 会话"
    summary = _clean_text(entry.get("summary_text") or "", limit=_MAX_SUMMARY_CHARS)
    todos = [_clean_text(x, limit=180) for x in (entry.get("open_todos") or []) if str(x).strip()][:_MAX_LIST_ITEMS]
    errors = [_clean_text(x, limit=180) for x in (entry.get("errors") or []) if str(x).strip()][:_MAX_LIST_ITEMS]
    tags = [str(x).strip()[:40] for x in (entry.get("tags") or []) if str(x).strip()][:8]
    sess_upd = _iso_from_ts(entry.get("session_updated_at"))
    now = utc_now()

    conn.execute(
        """
        INSERT INTO memory_entries (
            id, source_agent, source_session_id, project_name, project_path,
            title, summary_text, open_todos_json, errors_json, tags_json,
            session_updated_at, indexed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(source_agent, source_session_id) DO UPDATE SET
            project_name = excluded.project_name,
            project_path = excluded.project_path,
            title = excluded.title,
            summary_text = excluded.summary_text,
            open_todos_json = excluded.open_todos_json,
            errors_json = excluded.errors_json,
            tags_json = excluded.tags_json,
            session_updated_at = excluded.session_updated_at,
            indexed_at = excluded.indexed_at
        """,
        (
            eid,
            entry["source_agent"],
            str(entry["source_session_id"]),
            proj_name,
            proj_path,
            title,
            summary,
            json.dumps(todos, ensure_ascii=False),
            json.dumps(errors, ensure_ascii=False),
            json.dumps(tags, ensure_ascii=False),
            sess_upd,
            now,
        ),
    )
    if use_fts:
        try:
            conn.execute("DELETE FROM memory_entries_fts WHERE entry_id = ?", (eid,))
            conn.execute(
                """
                INSERT INTO memory_entries_fts (entry_id, source_agent, project_name, title, summary_text, open_todos, errors)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (eid, entry["source_agent"], proj_name, title, summary, " | ".join(todos), " | ".join(errors)),
            )
        except sqlite3.OperationalError as exc:
            _LOG.debug("FTS5 upsert skipped for %s: %s", eid, exc)


def _is_excluded(project_name: str, project_path: str, excludes: List[str]) -> bool:
    if not excludes:
        return False
    hay = f"{project_name} {project_path}".lower()
    for ex in excludes:
        tok = str(ex or "").strip().lower()
        if tok and tok in hay:
            return True
    return False


# ---------------------------------------------------------------------------
# Per-agent read-only extractors (zero credentials touched)
# ---------------------------------------------------------------------------

def _scan_antigravity(home: Path, limit: int, conn: sqlite3.Connection, force: bool, excludes: List[str]) -> List[Dict[str, Any]]:
    root = home / ".gemini" / "antigravity"
    override = os.environ.get("AGENTHUB_ANTIGRAVITY_DIR")
    if override and home == Path.home():
        root = Path(override).expanduser()
    src_conn = _open_sqlite_ro(root / "conversation_summaries.db")
    if not src_conn:
        return []
    out: List[Dict[str, Any]] = []
    try:
        rows = src_conn.execute(
            """
            SELECT conversation_id, title, preview, last_modified_time, workspace_uris
            FROM conversation_summaries
            WHERE coalesce(parent_conversation_id, '') = ''
              AND coalesce(nesting_depth, 0) = 0
              AND coalesce(killed, 0) = 0
            ORDER BY last_modified_time DESC
            LIMIT ?
            """,
            (max(1, limit),),
        ).fetchall()
    except Exception as exc:
        _LOG.debug("antigravity summary read error: %s", exc)
        return []
    finally:
        src_conn.close()

    for r in rows:
        cid = str(r["conversation_id"] or "").strip()
        if not cid:
            continue
        proj_name, proj_path = _decode_workspace_uri(r["workspace_uris"])
        if _is_excluded(proj_name, proj_path, excludes):
            continue
        tpath = root / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
        cursor_key = f"antigravity:{cid}"
        if tpath.is_file():
            unchanged, ino, mtime = _cursor_unchanged(conn, cursor_key, tpath)
            if unchanged and not force:
                continue
            try:
                delta = distill_transcript_delta(tpath, since_step=-1, max_chars=6000)
                goals = delta.get("user_goals") or []
                concs = delta.get("conclusions") or []
                errs = list(delta.get("errors") or [])
                todos, extra_errs = _extract_todos_and_errors(list(goals) + list(concs))
                errors = (errs + extra_errs)[:_MAX_LIST_ITEMS]
                summary_parts = []
                if goals:
                    summary_parts.append("目标：" + goals[0][:240])
                if concs:
                    summary_parts.append("结论：" + concs[-1][:360])
                summary = " | ".join(summary_parts) or str(r["preview"] or "")
                _save_cursor(conn, cursor_key, ino, int(delta.get("last_step_seen", -1)), mtime)
            except Exception as exc:
                _LOG.debug("antigravity transcript distill error (%s): %s", cid[:8], exc)
                continue
        else:
            summary = str(r["preview"] or "")
            todos, errors = _extract_todos_and_errors([summary])
        title = str(r["title"] or "").strip() or (summary[:60] if summary else f"会话 {cid[:8]}")
        out.append({
            "source_agent": "antigravity",
            "source_session_id": cid,
            "project_name": proj_name,
            "project_path": proj_path,
            "title": title,
            "summary_text": summary,
            "open_todos": todos,
            "errors": errors,
            "tags": ["antigravity"],
            "session_updated_at": r["last_modified_time"],
        })
    return out


def _scan_claude(home: Path, limit: int, conn: sqlite3.Connection, force: bool, excludes: List[str]) -> List[Dict[str, Any]]:
    projects_dir = home / ".claude" / "projects"
    if not projects_dir.is_dir():
        return []
    files: List[Tuple[float, Path]] = []
    for p in projects_dir.rglob("*.jsonl"):
        try:
            files.append((p.stat().st_mtime, p))
        except OSError:
            continue
    files.sort(key=lambda x: x[0], reverse=True)
    out: List[Dict[str, Any]] = []
    for mtime, p in files[: max(1, limit)]:
        sid = p.stem
        ckey = f"claude:{p}"
        unchanged, ino, mt = _cursor_unchanged(conn, ckey, p)
        if unchanged and not force:
            continue
        cwd = ""
        user_msgs: List[str] = []
        asst_msgs: List[str] = []
        for raw_ln in _read_head_lines(p, 25) + _read_tail_lines(p):
            raw_ln = raw_ln.strip()
            if not raw_ln:
                continue
            try:
                obj = json.loads(raw_ln)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            if not cwd and obj.get("cwd"):
                cwd = str(obj["cwd"])
            if obj.get("sessionId"):
                sid = str(obj["sessionId"])
            tp = obj.get("type")
            msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
            content = msg.get("content")
            text = ""
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                parts = [str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
                text = " ".join(parts)
            text = text.strip()
            if not text:
                continue
            if tp == "user" and not obj.get("isMeta") and not text.startswith(_SKIP_PROMPT_PREFIXES):
                user_msgs.append(text[:400])
            elif tp == "assistant":
                asst_msgs.append(text[:500])
        if not user_msgs and not asst_msgs:
            continue
        proj_name, proj_path = _project_from_path(cwd)
        if not proj_name:
            proj_name = p.parent.name.split("-")[-1] if p.parent.name else ""
        if _is_excluded(proj_name, proj_path, excludes):
            continue
        todos, errors = _extract_todos_and_errors(user_msgs[-3:] + asst_msgs[-3:])
        title = user_msgs[0][:80] if user_msgs else (proj_name or f"Claude {sid[:8]}")
        summary = " | ".join(
            [x for x in [
                ("目标：" + user_msgs[0][:240]) if user_msgs else "",
                ("结论：" + asst_msgs[-1][:360]) if asst_msgs else "",
            ] if x]
        )
        _save_cursor(conn, ckey, ino, 0, mt)
        out.append({
            "source_agent": "claude",
            "source_session_id": sid,
            "project_name": proj_name,
            "project_path": proj_path,
            "title": title,
            "summary_text": summary,
            "open_todos": todos,
            "errors": errors,
            "tags": ["claude"],
            "session_updated_at": mtime,
        })
    return out


def _scan_codex(home: Path, limit: int, conn: sqlite3.Connection, force: bool, excludes: List[str]) -> List[Dict[str, Any]]:
    codex_dir = home / ".codex"
    if not codex_dir.is_dir():
        return []
    titles: Dict[str, str] = {}
    idx_file = codex_dir / "session_index.jsonl"
    if idx_file.is_file():
        for raw_ln in _read_tail_lines(idx_file, max_bytes=256 * 1024):
            try:
                obj = json.loads(raw_ln)
                if isinstance(obj, dict) and obj.get("id") and obj.get("thread_name"):
                    titles[str(obj["id"])] = str(obj["thread_name"])
            except Exception:
                continue

    files: List[Tuple[float, Path]] = []
    for sub in ("sessions", "archived_sessions"):
        d = codex_dir / sub
        if d.is_dir():
            for p in d.rglob("*.jsonl"):
                try:
                    files.append((p.stat().st_mtime, p))
                except OSError:
                    continue
    files.sort(key=lambda x: x[0], reverse=True)
    out: List[Dict[str, Any]] = []
    for mtime, p in files[: max(1, limit)]:
        ckey = f"codex:{p}"
        unchanged, ino, mt = _cursor_unchanged(conn, ckey, p)
        if unchanged and not force:
            continue
        sid = p.stem
        cwd = ""
        user_msgs: List[str] = []
        asst_msgs: List[str] = []
        for raw_ln in _read_head_lines(p, 15) + _read_tail_lines(p):
            raw_ln = raw_ln.strip()
            if not raw_ln:
                continue
            try:
                obj = json.loads(raw_ln)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
            if obj.get("type") == "session_meta":
                sid = str(payload.get("id") or payload.get("session_id") or sid)
                if payload.get("cwd"):
                    cwd = str(payload["cwd"])
            elif obj.get("type") == "response_item" and payload.get("type") == "message":
                role = payload.get("role")
                content = payload.get("content")
                if isinstance(content, list):
                    txt = " ".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("text"))
                else:
                    txt = str(content or "")
                txt = txt.strip()
                if not txt or txt.startswith("<"):
                    continue
                if role == "user":
                    user_msgs.append(txt[:400])
                elif role == "assistant":
                    asst_msgs.append(txt[:500])
        if not user_msgs and not asst_msgs and sid not in titles:
            continue
        proj_name, proj_path = _project_from_path(cwd)
        if _is_excluded(proj_name, proj_path, excludes):
            continue
        todos, errors = _extract_todos_and_errors(user_msgs[-3:] + asst_msgs[-3:])
        title = titles.get(sid) or (user_msgs[0][:80] if user_msgs else f"Codex {sid[:8]}")
        summary = " | ".join(
            [x for x in [
                ("目标：" + user_msgs[0][:240]) if user_msgs else "",
                ("结论：" + asst_msgs[-1][:360]) if asst_msgs else "",
            ] if x]
        ) or title
        _save_cursor(conn, ckey, ino, 0, mt)
        out.append({
            "source_agent": "codex",
            "source_session_id": sid,
            "project_name": proj_name,
            "project_path": proj_path,
            "title": title,
            "summary_text": summary,
            "open_todos": todos,
            "errors": errors,
            "tags": ["codex"],
            "session_updated_at": mtime,
        })
    return out


def _scan_workbuddy(home: Path, limit: int, conn: sqlite3.Connection, force: bool, excludes: List[str]) -> List[Dict[str, Any]]:
    roots = [home / ".workbuddy" / "projects", home / ".codebuddy" / "projects"]
    files: List[Tuple[float, Path]] = []
    for root in roots:
        if root.is_dir():
            for p in root.rglob("*.jsonl"):
                try:
                    files.append((p.stat().st_mtime, p))
                except OSError:
                    continue
    files.sort(key=lambda x: x[0], reverse=True)
    out: List[Dict[str, Any]] = []
    for mtime, p in files[: max(1, limit)]:
        ckey = f"workbuddy:{p}"
        unchanged, ino, mt = _cursor_unchanged(conn, ckey, p)
        if unchanged and not force:
            continue
        user_msgs: List[str] = []
        asst_msgs: List[str] = []
        cwd = ""
        for raw_ln in _read_head_lines(p, 15) + _read_tail_lines(p):
            try:
                obj = json.loads(raw_ln)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            if not cwd and obj.get("cwd"):
                cwd = str(obj["cwd"])
            msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
            role = str(msg.get("role") or obj.get("role") or "")
            content = msg.get("content")
            if isinstance(content, list):
                txt = " ".join(str(b.get("text") or "") for b in content if isinstance(b, dict) and b.get("text"))
            else:
                txt = str(content or "")
            txt = txt.strip()
            if not txt:
                continue
            if role == "user":
                user_msgs.append(txt[:360])
            elif role == "assistant":
                asst_msgs.append(txt[:460])
        if not user_msgs and not asst_msgs:
            continue
        proj_name, proj_path = _project_from_path(cwd)
        if _is_excluded(proj_name, proj_path, excludes):
            continue
        todos, errors = _extract_todos_and_errors(user_msgs[-3:] + asst_msgs[-3:])
        title = user_msgs[0][:80] if user_msgs else p.stem[:60]
        summary = " | ".join(
            [x for x in [
                ("目标：" + user_msgs[0][:240]) if user_msgs else "",
                ("结论：" + asst_msgs[-1][:360]) if asst_msgs else "",
            ] if x]
        )
        _save_cursor(conn, ckey, ino, 0, mt)
        out.append({
            "source_agent": "workbuddy",
            "source_session_id": p.stem,
            "project_name": proj_name,
            "project_path": proj_path,
            "title": title,
            "summary_text": summary,
            "open_todos": todos,
            "errors": errors,
            "tags": ["workbuddy"],
            "session_updated_at": mtime,
        })
    return out


def _scan_zcode(home: Path, limit: int, conn: sqlite3.Connection, force: bool, excludes: List[str]) -> List[Dict[str, Any]]:
    # Strictly read-only on tasks-index.sqlite; NEVER touches credentials or provider_config under ~/.zcode/v2/.
    db_file = home / ".zcode" / "v2" / "tasks-index.sqlite"
    src = _open_sqlite_ro(db_file)
    if not src:
        return []
    out: List[Dict[str, Any]] = []
    try:
        rows = src.execute(
            """
            SELECT t.task_id, t.title, t.cli_title, t.workspace_path, t.updated_at,
                   coalesce(p.name, '') AS project_name
            FROM tasks t
            LEFT JOIN projects p ON p.project_id = t.project_id
            WHERE t.deleted = 0 AND t.archived = 0
            ORDER BY t.updated_at DESC
            LIMIT ?
            """,
            (max(1, limit),),
        ).fetchall()
    except Exception as exc:
        _LOG.debug("zcode tasks-index read skipped: %s", exc)
        return []
    finally:
        src.close()

    for r in rows:
        tid = str(r["task_id"] or "").strip()
        title = str(r["title"] or r["cli_title"] or "").strip()
        if not tid or not title:
            continue
        ws = str(r["workspace_path"] or "").strip()
        proj_name = str(r["project_name"] or "").strip() or (os.path.basename(ws) if ws else "")
        if _is_excluded(proj_name, ws, excludes):
            continue
        todos, errors = _extract_todos_and_errors([title])
        out.append({
            "source_agent": "zcode",
            "source_session_id": tid,
            "project_name": proj_name,
            "project_path": ws,
            "title": title,
            "summary_text": f"ZCode 任务：{title}",
            "open_todos": todos,
            "errors": errors,
            "tags": ["zcode"],
            "session_updated_at": r["updated_at"],
        })
    return out


def _scan_minimax(home: Path, limit: int, conn: sqlite3.Connection, force: bool, excludes: List[str]) -> List[Dict[str, Any]]:
    src = _open_sqlite_ro(home / ".minimax" / "v2" / "sqlite" / "runtime-state.sqlite")
    if not src:
        return []
    out: List[Dict[str, Any]] = []
    try:
        rows = src.execute(
            """
            SELECT session_id, title, workspace_dir, updated_at_ms
            FROM local_runtime_sessions
            WHERE archived = 0 AND visibility = 'visible' AND session_kind = 'conversation'
            ORDER BY updated_at_ms DESC
            LIMIT ?
            """,
            (max(1, limit),),
        ).fetchall()
    except Exception as exc:
        _LOG.debug("minimax sqlite read skipped: %s", exc)
        return []
    finally:
        src.close()

    for r in rows:
        sid = str(r["session_id"] or "").strip()
        title = str(r["title"] or "").strip()
        if not sid or not title:
            continue
        ws = str(r["workspace_dir"] or "").strip()
        proj_name, proj_path = _project_from_path(ws)
        if _is_excluded(proj_name, proj_path, excludes):
            continue
        todos, errors = _extract_todos_and_errors([title])
        out.append({
            "source_agent": "minimax",
            "source_session_id": sid,
            "project_name": proj_name,
            "project_path": proj_path,
            "title": title,
            "summary_text": f"MiniMax 会话：{title}",
            "open_todos": todos,
            "errors": errors,
            "tags": ["minimax"],
            "session_updated_at": r["updated_at_ms"],
        })
    return out


def _scan_qoder(home: Path, limit: int, conn: sqlite3.Connection, force: bool, excludes: List[str]) -> List[Dict[str, Any]]:
    src = _open_sqlite_ro(home / "Library" / "Application Support" / "com.qodercn.app.stable" / "main.sqlite")
    if not src:
        return []
    out: List[Dict[str, Any]] = []
    try:
        rows = src.execute(
            """
            SELECT session_id, title, cwd, updated_at
            FROM chat_sessions
            WHERE deleted_at IS NULL AND archived = 0 AND session_kind = 'standard'
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (max(1, limit),),
        ).fetchall()
    except Exception as exc:
        _LOG.debug("qoder sqlite read skipped: %s", exc)
        return []
    finally:
        src.close()

    for r in rows:
        sid = str(r["session_id"] or "").strip()
        title = str(r["title"] or "").strip()
        if not sid or not title:
            continue
        proj_name, proj_path = _project_from_path(str(r["cwd"] or ""))
        if _is_excluded(proj_name, proj_path, excludes):
            continue
        out.append({
            "source_agent": "qoder",
            "source_session_id": sid,
            "project_name": proj_name,
            "project_path": proj_path,
            "title": title,
            "summary_text": f"Qoder 会话：{title}",
            "open_todos": [],
            "errors": [],
            "tags": ["qoder"],
            "session_updated_at": r["updated_at"],
        })
    return out


def _scan_hub_runs(conn: sqlite3.Connection, limit: int, excludes: List[str]) -> List[Dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT id, title, prompt, project_path, status, synthesis_text, updated_at
        FROM runs
        WHERE status IN ('succeeded', 'failed')
        ORDER BY updated_at DESC
        LIMIT ?
        """,
        (max(1, limit),),
    ).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        rid = str(r["id"])
        proj_name, proj_path = _project_from_path(str(r["project_path"] or ""))
        if _is_excluded(proj_name, proj_path, excludes):
            continue
        step_rows = conn.execute(
            "SELECT agent_id, output_text, error_text, status FROM run_steps WHERE run_id = ? ORDER BY round_num DESC LIMIT 3",
            (rid,),
        ).fetchall()
        texts = [str(r["prompt"] or ""), str(r["synthesis_text"] or "")]
        for sr in step_rows:
            if sr["output_text"]:
                texts.append(str(sr["output_text"])[:500])
            if sr["error_text"]:
                texts.append(str(sr["error_text"])[:300])
        todos, errors = _extract_todos_and_errors(texts)
        if r["status"] == "failed" and not errors:
            errors.append(f"任务 {r['title']} 执行失败")
        summary = " | ".join([x for x in [
            f"状态：{r['status']}",
            str(r["synthesis_text"] or "")[:240] or str(r["prompt"] or "")[:240],
        ] if x])
        out.append({
            "source_agent": "hub",
            "source_session_id": rid,
            "project_name": proj_name,
            "project_path": proj_path,
            "title": str(r["title"] or rid),
            "summary_text": summary,
            "open_todos": todos,
            "errors": errors,
            "tags": ["hub", str(r["status"])],
            "session_updated_at": r["updated_at"],
        })
    return out


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _load_memory_prefs(conn: sqlite3.Connection) -> Tuple[bool, Set[str], List[str]]:
    try:
        row = conn.execute(
            "SELECT memory_enabled, memory_agents_json, memory_exclude_projects_json FROM companion_config WHERE id = 1"
        ).fetchone()
    except sqlite3.OperationalError:
        return True, set(DEFAULT_MEMORY_AGENTS), []
    if not row:
        return True, set(DEFAULT_MEMORY_AGENTS), []
    enabled = bool(row["memory_enabled"])
    try:
        agents = json.loads(row["memory_agents_json"] or "[]")
        if not isinstance(agents, list):
            agents = list(DEFAULT_MEMORY_AGENTS)
    except Exception:
        agents = list(DEFAULT_MEMORY_AGENTS)
    try:
        excludes = json.loads(row["memory_exclude_projects_json"] or "[]")
        if not isinstance(excludes, list):
            excludes = []
    except Exception:
        excludes = []
    return enabled, {str(a).strip().lower() for a in agents}, [str(e) for e in excludes]


def index_all_memories(
    *,
    home: Optional[Path] = None,
    limit_per_agent: int = 25,
    force: bool = False,
    db: Optional[Path] = None,
) -> Dict[str, Any]:
    """Incrementally indexes local read-only transcripts from enabled agents into SQLite + FTS5."""
    conn = _ensure_db(db)
    enabled, allowed_agents, excludes = _load_memory_prefs(conn)
    if not enabled:
        return {"ok": True, "disabled": True, "indexed": 0, "by_agent": {}, "total": memory_stats(db=db)["total"]}

    target_home = Path(home).expanduser() if home else Path.home()
    use_fts = _has_fts5(conn)
    scanners = {
        "antigravity": lambda: _scan_antigravity(target_home, limit_per_agent, conn, force, excludes),
        "claude": lambda: _scan_claude(target_home, limit_per_agent, conn, force, excludes),
        "codex": lambda: _scan_codex(target_home, limit_per_agent, conn, force, excludes),
        "workbuddy": lambda: _scan_workbuddy(target_home, limit_per_agent, conn, force, excludes),
        "zcode": lambda: _scan_zcode(target_home, limit_per_agent, conn, force, excludes),
        "minimax": lambda: _scan_minimax(target_home, limit_per_agent, conn, force, excludes),
        "qoder": lambda: _scan_qoder(target_home, limit_per_agent, conn, force, excludes),
        "hub": lambda: _scan_hub_runs(conn, limit_per_agent, excludes),
    }

    by_agent: Dict[str, int] = {}
    total_indexed = 0
    for aid, fn in scanners.items():
        if aid not in allowed_agents:
            continue
        try:
            entries = fn()
        except Exception as exc:
            _LOG.warning("memory scan failed for %s: %s", aid, exc)
            entries = []
        if not entries:
            by_agent[aid] = 0
            continue

        def _write_batch(batch: List[Dict[str, Any]] = entries) -> None:
            for item in batch:
                _upsert_entry(conn, item, use_fts=use_fts)
            conn.commit()

        with_write_retry(_write_batch)
        by_agent[aid] = len(entries)
        total_indexed += len(entries)

    stats = memory_stats(db=db)
    return {
        "ok": True,
        "indexed": total_indexed,
        "by_agent": by_agent,
        "total": stats["total"],
        "fts5": use_fts,
    }


def _row_to_memory(row: sqlite3.Row) -> Dict[str, Any]:
    def _load_list(raw: Any) -> List[str]:
        try:
            val = json.loads(raw or "[]")
            return [str(x) for x in val] if isinstance(val, list) else []
        except Exception:
            return []

    return {
        "id": row["id"],
        "source_agent": row["source_agent"],
        "source_session_id": row["source_session_id"],
        "project_name": row["project_name"] or "",
        "project_path": row["project_path"] or "",
        "title": row["title"] or "",
        "summary_text": row["summary_text"] or "",
        "open_todos": _load_list(row["open_todos_json"]),
        "errors": _load_list(row["errors_json"]),
        "tags": _load_list(row["tags_json"]),
        "session_updated_at": row["session_updated_at"],
        "indexed_at": row["indexed_at"],
    }


def _fts_query_string(raw: str) -> str:
    tokens = [re.sub(r"[^A-Za-z0-9\u4e00-\u9fff_-]", "", tok) for tok in (raw or "").split()]
    tokens = [t for t in tokens if t]
    if not tokens:
        return ""
    return " OR ".join(f'"{t}"*' for t in tokens[:8])


def search_memories(
    query: str = "",
    *,
    agent: Optional[str] = None,
    project: Optional[str] = None,
    limit: int = 12,
    db: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    conn = _ensure_db(db)
    safe_lim = max(1, min(int(limit), 100))
    q = (query or "").strip()

    if q and _has_fts5(conn):
        match_expr = _fts_query_string(q)
        if match_expr:
            try:
                clauses = ["memory_entries_fts MATCH ?"]
                params: List[Any] = [match_expr]
                if agent:
                    clauses.append("m.source_agent = ?")
                    params.append(str(agent))
                if project:
                    clauses.append("(m.project_name LIKE ? OR m.project_path LIKE ?)")
                    like_p = f"%{project}%"
                    params.extend([like_p, like_p])
                params.append(safe_lim)
                rows = conn.execute(
                    f"""
                    SELECT m.* FROM memory_entries_fts f
                    JOIN memory_entries m ON m.id = f.entry_id
                    WHERE {' AND '.join(clauses)}
                    ORDER BY m.session_updated_at DESC
                    LIMIT ?
                    """,
                    params,
                ).fetchall()
                if rows:
                    return [_row_to_memory(r) for r in rows]
            except sqlite3.OperationalError:
                pass

    # Fallback LIKE search (also handles CJK substring matches cleanly)
    clauses = []
    params = []
    if q:
        like_q = f"%{q}%"
        clauses.append("(title LIKE ? OR summary_text LIKE ? OR project_name LIKE ? OR open_todos_json LIKE ? OR errors_json LIKE ?)")
        params.extend([like_q, like_q, like_q, like_q, like_q])
    if agent:
        clauses.append("source_agent = ?")
        params.append(str(agent))
    if project:
        like_p = f"%{project}%"
        clauses.append("(project_name LIKE ? OR project_path LIKE ?)")
        params.extend([like_p, like_p])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(safe_lim)
    rows = conn.execute(
        f"SELECT * FROM memory_entries {where} ORDER BY session_updated_at DESC LIMIT ?",
        params,
    ).fetchall()
    return [_row_to_memory(r) for r in rows]


def delete_memory(entry_id: str, db: Optional[Path] = None) -> Dict[str, Any]:
    conn = _ensure_db(db)
    use_fts = _has_fts5(conn)

    def _del() -> int:
        cur = conn.execute("DELETE FROM memory_entries WHERE id = ?", (str(entry_id),))
        if use_fts:
            try:
                conn.execute("DELETE FROM memory_entries_fts WHERE entry_id = ?", (str(entry_id),))
            except sqlite3.OperationalError:
                pass
        conn.commit()
        return int(cur.rowcount or 0)

    deleted = with_write_retry(_del)
    return {"ok": deleted > 0, "deleted": deleted}


def clear_all_memories(db: Optional[Path] = None) -> Dict[str, Any]:
    conn = _ensure_db(db)
    use_fts = _has_fts5(conn)

    def _clear() -> int:
        cur = conn.execute("DELETE FROM memory_entries")
        conn.execute("DELETE FROM memory_cursors")
        if use_fts:
            try:
                conn.execute("DELETE FROM memory_entries_fts")
            except sqlite3.OperationalError:
                pass
        conn.commit()
        return int(cur.rowcount or 0)

    deleted = with_write_retry(_clear)
    return {"ok": True, "deleted": deleted}


def memory_stats(db: Optional[Path] = None) -> Dict[str, Any]:
    conn = _ensure_db(db)
    total_row = conn.execute("SELECT COUNT(*) AS c FROM memory_entries").fetchone()
    rows = conn.execute(
        "SELECT source_agent, COUNT(*) AS c FROM memory_entries GROUP BY source_agent"
    ).fetchall()
    return {
        "total": int(total_row["c"] or 0) if total_row else 0,
        "by_agent": {str(r["source_agent"]): int(r["c"] or 0) for r in rows},
        "fts5": _has_fts5(conn),
    }
