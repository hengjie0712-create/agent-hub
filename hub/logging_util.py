"""Structured rotating file logging with secret redaction and sanitized diagnostics."""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import sys
import threading
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, List, Optional

_LOCK = threading.Lock()
_CONFIGURED_PATH: Optional[str] = None
_LOG_MAX_BYTES = 5 * 1024 * 1024
_LOG_BACKUP_COUNT = 3

_REDACT_RULES = [
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"(?i)\b(authorization\s*:\s*)(?:bearer|basic|token)\s+[^\s'\";,\r\n]{6,}"), r"\1[REDACTED_AUTH]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-+/=]{12,}"), "Bearer [REDACTED_TOKEN]"),
    (re.compile(r"(?i)\b(cookie\s*:\s*)[^\r\n]{8,}"), r"\1[REDACTED_COOKIE]"),
    (re.compile(r"\b(?:sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{22,}|AIza[0-9A-Za-z\-_]{25,}|xox[baprs]-[A-Za-z0-9\-]{16,}|AKIA[0-9A-Z]{16})\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"(?i)\b([A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE_KEY)[A-Z0-9_]*)\s*([:=])\s*['\"]?([^\s'\",;]{8,})['\"]?"), r"\1\2[REDACTED_ENV]"),
]


def redact_log_text(text: str) -> str:
    if not text:
        return ""
    out = str(text)
    for pattern, repl in _REDACT_RULES:
        out = pattern.sub(repl, out)
    return out


class _RedactingFilter(logging.Filter):
    """Scrubs potential secrets from log messages and formatted exception text."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = redact_log_text(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
            if record.exc_text:
                record.exc_text = redact_log_text(record.exc_text)
        except Exception:
            pass
        return True


def log_dir() -> Path:
    """Returns ~/Library/Logs/AgentHub, or $AGENTHUB_DATA_DIR/logs when isolated."""
    override = os.environ.get("AGENTHUB_DATA_DIR")
    if override:
        path = Path(override).expanduser() / "logs"
    else:
        path = Path.home() / "Library" / "Logs" / "AgentHub"
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_file_path() -> Path:
    return log_dir() / "daemon.log"


def get_logger(name: str = "agenthub") -> logging.Logger:
    """Returns a rotating, redacting logger safe for concurrent threads and tests."""
    global _CONFIGURED_PATH
    target = log_file_path()
    target_key = str(target)
    root = logging.getLogger("agenthub")

    with _LOCK:
        if _CONFIGURED_PATH != target_key:
            for old in list(root.handlers):
                try:
                    old.close()
                except Exception:
                    pass
                root.removeHandler(old)
            level_name = str(os.environ.get("AGENTHUB_LOG_LEVEL") or "INFO").upper()
            root.setLevel(getattr(logging, level_name, logging.INFO))
            root.propagate = False
            try:
                handler = RotatingFileHandler(
                    str(target),
                    maxBytes=_LOG_MAX_BYTES,
                    backupCount=_LOG_BACKUP_COUNT,
                    encoding="utf-8",
                )
                handler.setFormatter(logging.Formatter(
                    "%(asctime)s [%(levelname)s] %(name)s (pid=%(process)d): %(message)s",
                    datefmt="%Y-%m-%dT%H:%M:%S%z",
                ))
                handler.addFilter(_RedactingFilter())
                root.addHandler(handler)
            except OSError:
                root.addHandler(logging.NullHandler())
            _CONFIGURED_PATH = target_key

    if name == "agenthub" or name.startswith("agenthub."):
        return logging.getLogger(name)
    return logging.getLogger(f"agenthub.{name}")


def read_log_tail(max_lines: int = 80, max_bytes: int = 32768) -> List[str]:
    path = log_file_path()
    if not path.is_file():
        return []
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            raw = fh.read(max_bytes)
        text = raw.decode("utf-8", errors="replace")
        lines = [redact_log_text(ln) for ln in text.splitlines() if ln.strip()]
        return lines[-max(1, min(int(max_lines), 300)):]
    except OSError:
        return []


def collect_diagnostics(db: Optional[Path] = None) -> Dict[str, Any]:
    """Builds a sanitized, zero-secret diagnostics snapshot for troubleshooting."""
    from . import VERSION, data_dir, db_path, get_agent_order
    from .db import _ensure_db

    target_db = Path(db).expanduser() if db else db_path()
    runtime: Dict[str, Any] = {}
    rt_file = data_dir() / "runtime.json"
    if rt_file.is_file():
        try:
            loaded = json.loads(rt_file.read_text(encoding="utf-8", errors="replace"))
            if isinstance(loaded, dict):
                runtime = loaded
        except Exception:
            runtime = {}

    db_counts: Dict[str, int] = {}
    try:
        conn = _ensure_db(target_db)
        for tbl in (
            "runs", "run_steps", "worktrees", "events", "watchdog_sessions",
            "companion_threads", "companion_messages", "memory_entries", "proactive_insights",
            "schema_migrations",
        ):
            try:
                row = conn.execute(f"SELECT COUNT(*) AS c FROM {tbl}").fetchone()
                db_counts[tbl] = int(row["c"] or 0) if row else 0
            except Exception:
                db_counts[tbl] = -1
    except Exception:
        pass

    providers_status: List[Dict[str, Any]] = []
    try:
        from .adapters import _zcode_is_ready, locate_cli
        for aid in get_agent_order():
            loc = locate_cli(aid)
            needs_setup = (aid == "zcode" and not _zcode_is_ready()) if loc else False
            providers_status.append({
                "id": aid,
                "cliAvailable": bool(loc),
                "needsSetup": needs_setup,
            })
    except Exception:
        pass

    return {
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "version": VERSION,
        "pid": os.getpid(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": sys.version.split()[0],
        "pythonExecutable": sys.executable,
        "logPath": str(log_file_path()),
        "dbPath": str(target_db),
        "dbExists": target_db.is_file(),
        "runtime": runtime,
        "dbCounts": db_counts,
        "providers": providers_status,
        "recentLogTail": read_log_tail(max_lines=60),
    }


def export_diagnostics_file(db: Optional[Path] = None) -> Dict[str, Any]:
    snap = collect_diagnostics(db=db)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    out = log_dir() / f"diagnostics-{stamp}.json"
    out.write_text(json.dumps(snap, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(out, 0o600)
    except OSError:
        pass
    return {"ok": True, "path": str(out), "diagnostics": snap}
