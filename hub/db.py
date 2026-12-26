"""Pooled, orphan-safe SQLite store for Agent Hub budgets, cooldowns, and runs."""

from __future__ import annotations

import json
import os
import random
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple, TypeVar

from . import AGENT_META, AGENT_ORDER, db_path, events, get_agent_meta, get_agent_order
from .logging_util import get_logger

_LOG = get_logger("db")
_T = TypeVar("_T")

_INIT_LOCK = threading.Lock()
_INITIALIZED_PATHS: Set[str] = set()
_THREAD_LOCAL = threading.local()
_RECOVER_REASON = "进程中断或超时已自动回收"
_DEFAULT_STALE_MINUTES = 15
_EVENTS_KEEP_ROWS = 500


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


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


def _is_pid_alive(pid: Optional[int]) -> bool:
    if pid is None:
        return True
    try:
        pid_int = int(pid)
    except Exception:
        return False
    if pid_int <= 0:
        return False
    try:
        os.kill(pid_int, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False


def _resolve_target(path: Optional[Path] = None) -> Tuple[Path, str]:
    target = Path(path).expanduser() if path else db_path()
    key = str(target.resolve()) if target.exists() else str(target.absolute())
    return target, key


def _get_conn(path: Optional[Path] = None) -> sqlite3.Connection:
    target, key = _resolve_target(path)
    conns: Dict[str, sqlite3.Connection] = getattr(_THREAD_LOCAL, "conns", None)
    if conns is None:
        conns = {}
        _THREAD_LOCAL.conns = conns

    conn = conns.get(key)
    if conn is not None:
        if not target.exists():
            try:
                conn.close()
            except Exception:
                pass
            conns.pop(key, None)
            _INITIALIZED_PATHS.discard(key)
        else:
            return conn

    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=15000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conns[key] = conn
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, col_def: str) -> bool:
    cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")
        return True
    return False


def with_write_retry(fn: Callable[[], _T], *, retries: int = 4, base_delay: float = 0.05) -> _T:
    """Retries transient SQLite BUSY/LOCKED errors across concurrent hub/MCP/worker processes."""
    last_exc: Optional[sqlite3.OperationalError] = None
    for attempt in range(max(1, int(retries) + 1)):
        try:
            return fn()
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if ("locked" in msg or "busy" in msg) and attempt < retries:
                last_exc = exc
                sleep_s = base_delay * (2 ** attempt) + random.uniform(0.0, base_delay)
                time.sleep(min(sleep_s, 0.8))
                continue
            raise
    if last_exc is not None:
        raise last_exc
    return fn()


def _apply_schema_migrations(conn: sqlite3.Connection, now: str) -> None:
    """Applies numbered idempotent schema migrations tracked in `schema_migrations`."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """
    )
    applied = {
        int(row["version"])
        for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }

    if 1 not in applied:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS companion_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                routing_mode TEXT NOT NULL DEFAULT 'economy',
                preferred_agent TEXT NOT NULL DEFAULT '',
                preferred_model TEXT NOT NULL DEFAULT '',
                daily_budget_usd REAL NOT NULL DEFAULT 0.50,
                min_quota_pct REAL NOT NULL DEFAULT 30.0,
                memory_enabled INTEGER NOT NULL DEFAULT 1,
                memory_agents_json TEXT NOT NULL DEFAULT '["antigravity","claude","codex","workbuddy","zcode","minimax","qoder","hub"]',
                memory_exclude_projects_json TEXT NOT NULL DEFAULT '[]',
                proactive_enabled INTEGER NOT NULL DEFAULT 1,
                proactive_interval_min INTEGER NOT NULL DEFAULT 180,
                proactive_max_per_day INTEGER NOT NULL DEFAULT 2,
                quiet_hours_start INTEGER NOT NULL DEFAULT 23,
                quiet_hours_end INTEGER NOT NULL DEFAULT 8,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS companion_threads (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                project_path TEXT NOT NULL DEFAULT '',
                routing_mode TEXT NOT NULL DEFAULT 'economy',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS companion_messages (
                id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL REFERENCES companion_threads(id) ON DELETE CASCADE,
                role TEXT NOT NULL,
                content TEXT NOT NULL DEFAULT '',
                mode TEXT NOT NULL DEFAULT 'chat',
                agent_id TEXT NOT NULL DEFAULT '',
                model_spec TEXT NOT NULL DEFAULT '',
                run_id TEXT,
                status TEXT NOT NULL DEFAULT 'done',
                est_cost_usd REAL NOT NULL DEFAULT 0.0,
                memory_refs_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_companion_threads_upd ON companion_threads(updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_companion_msgs_thread ON companion_messages(thread_id, created_at ASC);
            CREATE INDEX IF NOT EXISTS idx_companion_msgs_run ON companion_messages(run_id);
            """
        )
        conn.execute(
            "INSERT OR IGNORE INTO companion_config (id, updated_at) VALUES (1, ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (1, 'v09_companion_tables', ?)",
            (now,),
        )

    if 2 not in applied:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS memory_cursors (
                source_key TEXT PRIMARY KEY,
                inode INTEGER NOT NULL DEFAULT 0,
                offset INTEGER NOT NULL DEFAULT 0,
                mtime REAL NOT NULL DEFAULT 0.0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS memory_entries (
                id TEXT PRIMARY KEY,
                source_agent TEXT NOT NULL,
                source_session_id TEXT NOT NULL,
                project_name TEXT NOT NULL DEFAULT '',
                project_path TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                summary_text TEXT NOT NULL DEFAULT '',
                open_todos_json TEXT NOT NULL DEFAULT '[]',
                errors_json TEXT NOT NULL DEFAULT '[]',
                tags_json TEXT NOT NULL DEFAULT '[]',
                session_updated_at TEXT,
                indexed_at TEXT NOT NULL,
                UNIQUE(source_agent, source_session_id)
            );

            CREATE INDEX IF NOT EXISTS idx_mem_agent_upd ON memory_entries(source_agent, session_updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_mem_proj ON memory_entries(project_name);
            """
        )
        try:
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS memory_entries_fts USING fts5(
                    entry_id UNINDEXED,
                    source_agent,
                    project_name,
                    title,
                    summary_text,
                    open_todos,
                    errors
                )
                """
            )
        except sqlite3.OperationalError as exc:
            _LOG.warning("SQLite FTS5 unavailable, using LIKE search fallback: %s", exc)
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (2, 'v09_memory_tables', ?)",
            (now,),
        )

    if 3 not in applied:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS proactive_insights (
                id TEXT PRIMARY KEY,
                dedup_key TEXT UNIQUE NOT NULL,
                category TEXT NOT NULL,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                suggested_prompt TEXT NOT NULL DEFAULT '',
                suggested_project TEXT NOT NULL DEFAULT '',
                source_refs_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'unread',
                feedback TEXT NOT NULL DEFAULT '',
                model_used TEXT NOT NULL DEFAULT 'local-rules',
                created_at TEXT NOT NULL,
                shown_at TEXT,
                acted_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_insights_status_created ON proactive_insights(status, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_insights_cat ON proactive_insights(category, created_at DESC);
            """
        )
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (3, 'v09_proactive_tables', ?)",
            (now,),
        )

    if 4 not in applied:
        run_cols = {row[1] for row in conn.execute("PRAGMA table_info(runs)").fetchall()}
        for col, ddl in (
            ("outcome", "ALTER TABLE runs ADD COLUMN outcome TEXT NOT NULL DEFAULT ''"),
            ("coverage_json", "ALTER TABLE runs ADD COLUMN coverage_json TEXT NOT NULL DEFAULT '{}'"),
            ("stop_reason", "ALTER TABLE runs ADD COLUMN stop_reason TEXT NOT NULL DEFAULT ''"),
            ("selection_mode", "ALTER TABLE runs ADD COLUMN selection_mode TEXT NOT NULL DEFAULT 'auto'"),
        ):
            if col not in run_cols:
                conn.execute(ddl)
        cfg_cols = {row[1] for row in conn.execute("PRAGMA table_info(companion_config)").fetchall()}
        for col, ddl in (
            ("memory_cross_project", "ALTER TABLE companion_config ADD COLUMN memory_cross_project INTEGER NOT NULL DEFAULT 0"),
            ("proactive_allow_external_polish", "ALTER TABLE companion_config ADD COLUMN proactive_allow_external_polish INTEGER NOT NULL DEFAULT 0"),
        ):
            if col not in cfg_cols:
                conn.execute(ddl)
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (4, 'v091_trust_outcomes_privacy', ?)",
            (now,),
        )

    if 5 not in applied:
        run_cols = {row[1] for row in conn.execute("PRAGMA table_info(runs)").fetchall()}
        for col, ddl in (
            ("verify_cmd", "ALTER TABLE runs ADD COLUMN verify_cmd TEXT NOT NULL DEFAULT ''"),
            ("verification_json", "ALTER TABLE runs ADD COLUMN verification_json TEXT NOT NULL DEFAULT '{}'"),
        ):
            if col not in run_cols:
                conn.execute(ddl)
        wt_cols = {row[1] for row in conn.execute("PRAGMA table_info(worktrees)").fetchall()}
        for col, ddl in (
            ("verification_status", "ALTER TABLE worktrees ADD COLUMN verification_status TEXT NOT NULL DEFAULT ''"),
            ("verification_json", "ALTER TABLE worktrees ADD COLUMN verification_json TEXT NOT NULL DEFAULT '{}'"),
        ):
            if col not in wt_cols:
                conn.execute(ddl)
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (5, 'v010_verification_harness', ?)",
            (now,),
        )


def reconcile_stale_runs(db: Optional[Path] = None, stale_minutes: int = _DEFAULT_STALE_MINUTES) -> int:
    """Marks orphaned queued/running runs as failed without ever killing live long-running owners or paused runs."""
    conn = _get_conn(db)
    rows = conn.execute(
        "SELECT id, owner_pid, updated_at, synthesis_text, status FROM runs WHERE status IN ('queued', 'running')"
    ).fetchall()
    if not rows:
        return 0

    cutoff = datetime.now(timezone.utc) - timedelta(minutes=max(1, int(stale_minutes)))
    now = utc_now()
    recovered = 0
    for row in rows:
        pid = row["owner_pid"]
        # Never kill a run whose owner process is still alive (supports multi-hour single-agent runs).
        if pid is not None and _is_pid_alive(pid):
            continue
        upd = _parse_iso_utc(row["updated_at"])
        pid_dead = pid is not None and not _is_pid_alive(pid)
        is_stale = pid is None and upd is not None and upd < cutoff
        if not pid_dead and not is_stale:
            continue

        rid = row["id"]
        synth = row["synthesis_text"] or ""
        if not synth.strip():
            conn.execute(
                "UPDATE runs SET status = 'failed', synthesis_text = ?, updated_at = ?, finished_at = ? WHERE id = ?",
                (_RECOVER_REASON, now, now, rid),
            )
        else:
            conn.execute(
                "UPDATE runs SET status = 'failed', updated_at = ?, finished_at = ? WHERE id = ?",
                (now, now, rid),
            )
        conn.execute(
            """
            UPDATE run_steps
            SET status = 'failed',
                error_text = CASE WHEN trim(error_text) = '' THEN ? ELSE error_text END,
                finished_at = COALESCE(finished_at, ?),
                last_activity_at = COALESCE(last_activity_at, ?)
            WHERE run_id = ? AND status IN ('queued', 'running')
            """,
            (_RECOVER_REASON, now, now, rid),
        )
        recovered += 1

    if recovered:
        conn.commit()
    return recovered


def init_db(path: Optional[Path] = None) -> Path:
    target, key = _resolve_target(path)
    with _INIT_LOCK:
        conn = _get_conn(target)
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                path TEXT NOT NULL UNIQUE,
                description TEXT NOT NULL DEFAULT '',
                preferred_agents TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'active',
                pinned INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS budgets (
                agent_id TEXT PRIMARY KEY,
                daily_token_limit INTEGER NOT NULL DEFAULT 0,
                weekly_token_limit INTEGER NOT NULL DEFAULT 0,
                monthly_credit_limit REAL NOT NULL DEFAULT 0,
                cooldown_until TEXT,
                cooldown_reason TEXT,
                default_model TEXT NOT NULL DEFAULT '',
                role_hint TEXT NOT NULL DEFAULT '',
                system_prompt TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1,
                dormant INTEGER NOT NULL DEFAULT 0,
                quota_preset TEXT NOT NULL DEFAULT '',
                calibration_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                title TEXT NOT NULL,
                prompt TEXT NOT NULL,
                project_id TEXT,
                project_path TEXT,
                mode TEXT NOT NULL DEFAULT 'readonly',
                rounds_planned INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'queued',
                agents_json TEXT NOT NULL DEFAULT '[]',
                roles_json TEXT NOT NULL DEFAULT '{}',
                synthesizer TEXT NOT NULL DEFAULT 'auto',
                synthesis_text TEXT NOT NULL DEFAULT '',
                owner_pid INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT
            );

            CREATE TABLE IF NOT EXISTS run_steps (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                round_num INTEGER NOT NULL,
                round_label TEXT NOT NULL DEFAULT '',
                agent_id TEXT NOT NULL,
                role_label TEXT NOT NULL DEFAULT '',
                model TEXT NOT NULL DEFAULT '',
                worktree_path TEXT,
                command_preview TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'queued',
                exit_code INTEGER,
                output_text TEXT NOT NULL DEFAULT '',
                error_text TEXT NOT NULL DEFAULT '',
                diff_summary TEXT NOT NULL DEFAULT '',
                duration_ms INTEGER NOT NULL DEFAULT 0,
                started_at TEXT,
                last_activity_at TEXT,
                finished_at TEXT
            );

            CREATE TABLE IF NOT EXISTS worktrees (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                project_path TEXT NOT NULL,
                worktree_path TEXT NOT NULL,
                branch_name TEXT NOT NULL,
                base_branch TEXT NOT NULL DEFAULT 'HEAD',
                base_commit TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                diff_stat TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                merged_at TEXT,
                cleaned_at TEXT
            );

            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                origin_pid INTEGER NOT NULL DEFAULT 0,
                event_type TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_runs_created ON runs(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);
            CREATE INDEX IF NOT EXISTS idx_runs_project ON runs(project_path);
            CREATE INDEX IF NOT EXISTS idx_steps_run ON run_steps(run_id, round_num, agent_id);
            CREATE INDEX IF NOT EXISTS idx_steps_status ON run_steps(status, agent_id);
            CREATE INDEX IF NOT EXISTS idx_worktrees_run ON worktrees(run_id, agent_id);
            CREATE INDEX IF NOT EXISTS idx_worktrees_status ON worktrees(status);

            CREATE TABLE IF NOT EXISTS watchdog_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                enabled INTEGER NOT NULL DEFAULT 1,
                poll_interval_sec INTEGER NOT NULL DEFAULT 3,
                yellow_tokens INTEGER NOT NULL DEFAULT 300000,
                red_tokens INTEGER NOT NULL DEFAULT 400000,
                yellow_avg_latency_sec INTEGER NOT NULL DEFAULT 45,
                red_step_latency_sec INTEGER NOT NULL DEFAULT 90,
                yellow_inflight_sec INTEGER NOT NULL DEFAULT 60,
                red_inflight_sec INTEGER NOT NULL DEFAULT 110,
                auto_compress INTEGER NOT NULL DEFAULT 1,
                compressor_agent TEXT NOT NULL DEFAULT 'zcode',
                compressor_model TEXT NOT NULL DEFAULT '',
                notify_enabled INTEGER NOT NULL DEFAULT 1,
                notify_yellow INTEGER NOT NULL DEFAULT 0,
                notify_red INTEGER NOT NULL DEFAULT 1,
                notify_cooldown_min INTEGER NOT NULL DEFAULT 20,
                archive_after_days INTEGER NOT NULL DEFAULT 3,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS watchdog_sessions (
                conversation_id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                project_id TEXT NOT NULL DEFAULT '',
                project_name TEXT NOT NULL DEFAULT '',
                workspace_path TEXT NOT NULL DEFAULT '',
                model TEXT NOT NULL DEFAULT '',
                is_busy INTEGER NOT NULL DEFAULT 0,
                last_modified_at TEXT,
                transcript_path TEXT NOT NULL DEFAULT '',
                transcript_inode INTEGER NOT NULL DEFAULT 0,
                transcript_offset INTEGER NOT NULL DEFAULT 0,
                latest_step_index INTEGER NOT NULL DEFAULT -1,
                last_checkpoint_step INTEGER NOT NULL DEFAULT -1,
                context_tokens INTEGER NOT NULL DEFAULT 0,
                recent_latencies_json TEXT NOT NULL DEFAULT '[]',
                avg_latency_sec REAL NOT NULL DEFAULT 0,
                max_latency_sec REAL NOT NULL DEFAULT 0,
                inflight_sec REAL NOT NULL DEFAULT 0,
                alert_level TEXT NOT NULL DEFAULT 'green',
                alert_reasons_json TEXT NOT NULL DEFAULT '[]',
                last_alert_level TEXT NOT NULL DEFAULT 'green',
                last_alert_at TEXT,
                last_alert_tokens INTEGER NOT NULL DEFAULT 0,
                muted_until TEXT,
                mute_until_checkpoint INTEGER NOT NULL DEFAULT 0,
                parent_conv_id TEXT NOT NULL DEFAULT '',
                chain_root_id TEXT NOT NULL DEFAULT '',
                chain_depth INTEGER NOT NULL DEFAULT 1,
                chain_link_source TEXT NOT NULL DEFAULT '',
                compress_status TEXT NOT NULL DEFAULT 'idle',
                last_compressed_step INTEGER NOT NULL DEFAULT -1,
                last_compressed_tokens INTEGER NOT NULL DEFAULT 0,
                last_compressed_at TEXT,
                compressor_used TEXT NOT NULL DEFAULT '',
                handoff_path TEXT NOT NULL DEFAULT '',
                handoff_version INTEGER NOT NULL DEFAULT 0,
                redacted_count INTEGER NOT NULL DEFAULT 0,
                compress_error TEXT NOT NULL DEFAULT '',
                archived INTEGER NOT NULL DEFAULT 0,
                archived_at TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_wd_sessions_modified ON watchdog_sessions(last_modified_at DESC);
            CREATE INDEX IF NOT EXISTS idx_wd_sessions_project ON watchdog_sessions(project_id, workspace_path);
            """
        )
        # Idempotent schema migrations for pre-v0.4 / pre-v0.5 / pre-v0.7 databases
        _ensure_column(conn, "runs", "owner_pid", "INTEGER")
        _ensure_column(conn, "runs", "execution_profile", "TEXT NOT NULL DEFAULT 'standard'")
        _ensure_column(conn, "runs", "loop_config_json", "TEXT NOT NULL DEFAULT '{}'")
        _ensure_column(conn, "runs", "control_state", "TEXT NOT NULL DEFAULT 'running'")
        _ensure_column(conn, "runs", "pause_reason", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "runs", "steering_queue_json", "TEXT NOT NULL DEFAULT '[]'")
        _ensure_column(conn, "run_steps", "last_activity_at", "TEXT")
        _ensure_column(conn, "run_steps", "phase_meta_json", "TEXT NOT NULL DEFAULT '{}'")
        dormant_added = _ensure_column(conn, "budgets", "dormant", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "budgets", "quota_preset", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "budgets", "calibration_json", "TEXT NOT NULL DEFAULT '{}'")
        _ensure_column(conn, "budgets", "system_prompt", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "budgets", "priority_dispatch", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "budgets", "priority_order", "INTEGER NOT NULL DEFAULT 0")
        archive_col_added = _ensure_column(conn, "watchdog_config", "archive_after_days", "INTEGER NOT NULL DEFAULT 3")
        _ensure_column(conn, "watchdog_sessions", "archived", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "watchdog_sessions", "archived_at", "TEXT")

        now = utc_now()
        conn.execute(
            "INSERT OR IGNORE INTO watchdog_config (id, updated_at) VALUES (1, ?)",
            (now,),
        )
        # One-time upgrade for databases created with old v0.8.0 factory defaults
        if archive_col_added:
            conn.execute(
                """
                UPDATE watchdog_config
                SET yellow_tokens = 300000,
                    red_tokens = 400000,
                    notify_yellow = 0,
                    archive_after_days = 3,
                    updated_at = ?
                WHERE id = 1
                  AND yellow_tokens = 220000
                  AND red_tokens = 350000
                  AND notify_yellow = 1
                """,
                (now,),
            )
        mig_key = "watchdog_thresholds_300k_400k_v1"
        if not conn.execute("SELECT 1 FROM meta WHERE key = ?", (mig_key,)).fetchone():
            conn.execute(
                """
                UPDATE watchdog_config
                SET yellow_tokens = 300000,
                    red_tokens = 400000,
                    updated_at = ?
                WHERE id = 1
                  AND (
                    (yellow_tokens = 220000 AND red_tokens = 350000)
                    OR (yellow_tokens = 450000 AND red_tokens = 650000)
                    OR (yellow_tokens = 300000 AND red_tokens = 500000)
                  )
                """,
                (now,),
            )
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (mig_key, now))
        if dormant_added:
            conn.execute(
                "UPDATE budgets SET dormant = 1, updated_at = ? WHERE agent_id = 'qoder'",
                (now,),
            )
        meta_map = get_agent_meta()
        for agent_id in get_agent_order():
            meta = meta_map[agent_id]
            default_dormant = 1 if meta.get("default_dormant", False) else 0
            conn.execute(
                """
                INSERT OR IGNORE INTO budgets (
                    agent_id, daily_token_limit, weekly_token_limit, monthly_credit_limit,
                    cooldown_until, cooldown_reason, default_model, role_hint,
                    enabled, dormant, quota_preset, updated_at
                ) VALUES (?, 0, 0, 0, NULL, NULL, '', ?, 1, ?, '', ?)
                """,
                (agent_id, meta["default_role"], default_dormant, now),
            )
        _apply_schema_migrations(conn, now)
        conn.commit()
        _INITIALIZED_PATHS.add(key)

    reconcile_stale_runs(target)
    return target


def _ensure_db(path: Optional[Path] = None) -> sqlite3.Connection:
    target, key = _resolve_target(path)
    if key not in _INITIALIZED_PATHS or not target.exists():
        init_db(target)
    return _get_conn(target)


# ---------------------------------------------------------------------------
# Budgets & Cooldowns
# ---------------------------------------------------------------------------

def _row_to_budget(row: sqlite3.Row) -> Dict[str, Any]:
    keys = row.keys()
    cal: Dict[str, Any] = {}
    if "calibration_json" in keys and row["calibration_json"]:
        try:
            parsed = json.loads(row["calibration_json"])
            if isinstance(parsed, dict):
                cal = parsed
        except Exception:
            cal = {}
    return {
        "agent_id": row["agent_id"],
        "daily_token_limit": int(row["daily_token_limit"] or 0),
        "weekly_token_limit": int(row["weekly_token_limit"] or 0),
        "monthly_credit_limit": float(row["monthly_credit_limit"] or 0.0),
        "cooldown_until": row["cooldown_until"],
        "cooldown_reason": row["cooldown_reason"] or "",
        "default_model": row["default_model"] or "",
        "role_hint": row["role_hint"] or AGENT_META.get(row["agent_id"], {}).get("default_role", ""),
        "system_prompt": (row["system_prompt"] or "") if "system_prompt" in keys else "",
        "enabled": bool(row["enabled"]),
        "dormant": bool(row["dormant"]) if "dormant" in keys else False,
        "quota_preset": (row["quota_preset"] or "") if "quota_preset" in keys else "",
        "calibration": cal,
        "priority_dispatch": bool(row["priority_dispatch"]) if "priority_dispatch" in keys else False,
        "priority_order": int(row["priority_order"] or 0) if "priority_order" in keys else 0,
        "updated_at": row["updated_at"],
    }


def list_budgets(path: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    conn = _ensure_db(path)
    rows = conn.execute("SELECT * FROM budgets").fetchall()
    return {row["agent_id"]: _row_to_budget(row) for row in rows}


def update_budget(
    agent_id: str,
    *,
    daily_token_limit: Optional[int] = None,
    weekly_token_limit: Optional[int] = None,
    monthly_credit_limit: Optional[float] = None,
    default_model: Optional[str] = None,
    role_hint: Optional[str] = None,
    system_prompt: Optional[str] = None,
    enabled: Optional[bool] = None,
    dormant: Optional[bool] = None,
    quota_preset: Optional[str] = None,
    calibration: Optional[Dict[str, Any]] = None,
    priority_dispatch: Optional[bool] = None,
    db: Optional[Path] = None,
) -> Dict[str, Any]:
    conn = _ensure_db(db)
    existing = conn.execute("SELECT * FROM budgets WHERE agent_id = ?", (agent_id,)).fetchone()
    now = utc_now()
    if not existing:
        meta = get_agent_meta().get(agent_id, {})
        default_dormant = (1 if meta.get("default_dormant", False) else 0) if dormant is None else (1 if dormant else 0)
        eff_enabled = 1 if (True if enabled is None else enabled) else 0
        eff_prio = 0
        eff_ord = 0
        if priority_dispatch is True and eff_enabled == 1 and default_dormant == 0:
            eff_prio = 1
            eff_ord = int(conn.execute("SELECT COALESCE(MAX(priority_order), 0) + 1 FROM budgets WHERE priority_dispatch = 1").fetchone()[0] or 1)
        conn.execute(
            """
            INSERT INTO budgets (
                agent_id, daily_token_limit, weekly_token_limit, monthly_credit_limit,
                default_model, role_hint, system_prompt, enabled, dormant, quota_preset,
                calibration_json, priority_dispatch, priority_order, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                agent_id,
                max(0, int(daily_token_limit or 0)),
                max(0, int(weekly_token_limit or 0)),
                max(0.0, float(monthly_credit_limit or 0.0)),
                (default_model or "").strip(),
                (role_hint or meta.get("default_role", "")).strip(),
                (system_prompt or "").strip()[:8000],
                eff_enabled,
                default_dormant,
                (quota_preset or "").strip(),
                json.dumps(calibration, ensure_ascii=False) if isinstance(calibration, dict) else "{}",
                eff_prio,
                eff_ord,
                now,
            ),
        )
    else:
        updates: List[str] = ["updated_at = ?"]
        params: List[Any] = [now]
        if daily_token_limit is not None:
            updates.append("daily_token_limit = ?")
            params.append(max(0, int(daily_token_limit)))
        if weekly_token_limit is not None:
            updates.append("weekly_token_limit = ?")
            params.append(max(0, int(weekly_token_limit)))
        if monthly_credit_limit is not None:
            updates.append("monthly_credit_limit = ?")
            params.append(max(0.0, float(monthly_credit_limit)))
        if default_model is not None:
            updates.append("default_model = ?")
            params.append(default_model.strip())
        if role_hint is not None:
            updates.append("role_hint = ?")
            params.append(role_hint.strip())
        if system_prompt is not None:
            updates.append("system_prompt = ?")
            params.append(str(system_prompt).strip()[:8000])
        if enabled is not None:
            updates.append("enabled = ?")
            params.append(1 if enabled else 0)
        if dormant is not None:
            updates.append("dormant = ?")
            params.append(1 if dormant else 0)
        if quota_preset is not None:
            updates.append("quota_preset = ?")
            params.append(quota_preset.strip())
        if calibration is not None:
            updates.append("calibration_json = ?")
            params.append(json.dumps(calibration, ensure_ascii=False) if isinstance(calibration, dict) else "{}")
        if priority_dispatch is True:
            already_prio = bool(existing["priority_dispatch"]) if "priority_dispatch" in existing.keys() else False
            cur_ord = int(existing["priority_order"] or 0) if "priority_order" in existing.keys() else 0
            if not already_prio or cur_ord <= 0:
                next_ord = int(
                    conn.execute("SELECT COALESCE(MAX(priority_order), 0) + 1 FROM budgets WHERE priority_dispatch = 1").fetchone()[0] or 1
                )
            else:
                next_ord = cur_ord
            updates.append("priority_dispatch = ?")
            params.append(1)
            updates.append("priority_order = ?")
            params.append(next_ord)
        elif priority_dispatch is False or dormant is True or enabled is False:
            updates.append("priority_dispatch = ?")
            params.append(0)
            updates.append("priority_order = ?")
            params.append(0)
        params.append(agent_id)
        conn.execute(f"UPDATE budgets SET {', '.join(updates)} WHERE agent_id = ?", params)
    conn.commit()
    row = conn.execute("SELECT * FROM budgets WHERE agent_id = ?", (agent_id,)).fetchone()
    result = _row_to_budget(row)
    events.publish("budget_update", result)
    return result


def list_priority_agents(db: Optional[Path] = None) -> List[str]:
    conn = _ensure_db(db)
    rows = conn.execute(
        """
        SELECT agent_id FROM budgets
        WHERE priority_dispatch = 1 AND enabled = 1 AND COALESCE(dormant, 0) = 0
        ORDER BY priority_order ASC, agent_id ASC
        """
    ).fetchall()
    return [str(r["agent_id"]) for r in rows]


def _row_to_project(row: sqlite3.Row) -> Dict[str, Any]:
    try:
        pref = json.loads(row["preferred_agents"] or "[]")
        if not isinstance(pref, list):
            pref = []
    except Exception:
        pref = []
    return {
        "id": row["id"],
        "name": row["name"],
        "path": row["path"],
        "description": row["description"] or "",
        "preferred_agents": pref,
        "status": row["status"] or "active",
        "pinned": bool(row["pinned"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_projects(db: Optional[Path] = None) -> List[Dict[str, Any]]:
    conn = _ensure_db(db)
    rows = conn.execute(
        "SELECT * FROM projects ORDER BY pinned DESC, updated_at DESC, name ASC"
    ).fetchall()
    return [_row_to_project(r) for r in rows]


def set_project_pinned(
    path: str,
    pinned: bool,
    *,
    name: Optional[str] = None,
    db: Optional[Path] = None,
) -> Dict[str, Any]:
    norm = str(Path(path).expanduser().resolve()).rstrip("/") or "/"
    conn = _ensure_db(db)
    now = utc_now()
    existing = conn.execute("SELECT * FROM projects WHERE path = ?", (norm,)).fetchone()
    if existing:
        next_name = (name or "").strip() or existing["name"] or os.path.basename(norm) or norm
        conn.execute(
            "UPDATE projects SET name = ?, pinned = ?, updated_at = ? WHERE path = ?",
            (next_name, 1 if pinned else 0, now, norm),
        )
    else:
        pid = f"proj_{uuid.uuid4().hex[:10]}"
        proj_name = (name or "").strip() or os.path.basename(norm) or norm
        conn.execute(
            """
            INSERT INTO projects (id, name, path, description, preferred_agents, status, pinned, created_at, updated_at)
            VALUES (?, ?, ?, '', '[]', 'active', ?, ?, ?)
            """,
            (pid, proj_name, norm, 1 if pinned else 0, now, now),
        )
    conn.commit()
    row = conn.execute("SELECT * FROM projects WHERE path = ?", (norm,)).fetchone()
    return _row_to_project(row)


def list_recent_run_project_paths(limit: int = 40, db: Optional[Path] = None) -> List[Tuple[str, str]]:
    conn = _ensure_db(db)
    safe_lim = max(1, min(int(limit), 200))
    rows = conn.execute(
        """
        SELECT project_path, MAX(created_at) AS last_at
        FROM runs
        WHERE project_path IS NOT NULL AND trim(project_path) != ''
        GROUP BY project_path
        ORDER BY last_at DESC
        LIMIT ?
        """,
        (safe_lim,),
    ).fetchall()
    return [(str(r["project_path"]), str(r["last_at"] or "")) for r in rows]


def set_cooldown(agent_id: str, until_iso: str, reason: str, db: Optional[Path] = None) -> None:
    conn = _ensure_db(db)
    now = utc_now()
    short_reason = reason[:400]
    conn.execute(
        "UPDATE budgets SET cooldown_until = ?, cooldown_reason = ?, updated_at = ? WHERE agent_id = ?",
        (until_iso, short_reason, now, agent_id),
    )
    conn.commit()
    events.publish(
        "budget_update",
        {
            "agent_id": agent_id,
            "cooldown_until": until_iso,
            "cooldown_reason": short_reason,
            "cooldown_active": True,
            "updated_at": now,
        },
    )


def clear_cooldown(agent_id: str, db: Optional[Path] = None) -> None:
    conn = _ensure_db(db)
    now = utc_now()
    conn.execute(
        "UPDATE budgets SET cooldown_until = NULL, cooldown_reason = NULL, updated_at = ? WHERE agent_id = ?",
        (now, agent_id),
    )
    conn.commit()
    events.publish(
        "budget_update",
        {
            "agent_id": agent_id,
            "cooldown_until": None,
            "cooldown_reason": "",
            "cooldown_active": False,
            "updated_at": now,
        },
    )


# ---------------------------------------------------------------------------
# Runs & Steps
# ---------------------------------------------------------------------------

def _row_to_step(row: sqlite3.Row) -> Dict[str, Any]:
    keys = row.keys()
    try:
        phase_meta = json.loads(row["phase_meta_json"] or "{}") if "phase_meta_json" in keys else {}
        if not isinstance(phase_meta, dict):
            phase_meta = {}
    except Exception:
        phase_meta = {}
    return {
        "id": row["id"],
        "run_id": row["run_id"],
        "round_num": int(row["round_num"]),
        "round_label": row["round_label"] or f"Round {row['round_num']}",
        "agent_id": row["agent_id"],
        "role_label": row["role_label"] or "",
        "model": row["model"] or "",
        "worktree_path": row["worktree_path"],
        "command_preview": row["command_preview"] or "",
        "status": row["status"],
        "exit_code": row["exit_code"],
        "output_text": row["output_text"] or "",
        "error_text": row["error_text"] or "",
        "diff_summary": row["diff_summary"] or "",
        "duration_ms": int(row["duration_ms"] or 0),
        "phase_meta": phase_meta,
        "started_at": row["started_at"],
        "last_activity_at": row["last_activity_at"] if "last_activity_at" in keys else None,
        "finished_at": row["finished_at"],
    }


def _row_to_run(row: sqlite3.Row, include_steps: bool = False, conn: Optional[sqlite3.Connection] = None) -> Dict[str, Any]:
    keys = row.keys()
    try:
        agents = json.loads(row["agents_json"] or "[]")
    except Exception:
        agents = []
    try:
        roles = json.loads(row["roles_json"] or "{}")
    except Exception:
        roles = {}
    try:
        loop_cfg = json.loads(row["loop_config_json"] or "{}") if "loop_config_json" in keys else {}
        if not isinstance(loop_cfg, dict):
            loop_cfg = {}
    except Exception:
        loop_cfg = {}
    try:
        steering = json.loads(row["steering_queue_json"] or "[]") if "steering_queue_json" in keys else []
        if not isinstance(steering, list):
            steering = []
    except Exception:
        steering = []
    try:
        coverage = json.loads(row["coverage_json"] or "{}") if "coverage_json" in keys else {}
        if not isinstance(coverage, dict):
            coverage = {}
    except Exception:
        coverage = {}
    try:
        verification = json.loads(row["verification_json"] or "{}") if "verification_json" in keys else {}
        if not isinstance(verification, dict):
            verification = {}
    except Exception:
        verification = {}
    out: Dict[str, Any] = {
        "id": row["id"],
        "kind": row["kind"],
        "title": row["title"],
        "prompt": row["prompt"],
        "project_id": row["project_id"],
        "project_path": row["project_path"],
        "mode": row["mode"],
        "rounds_planned": int(row["rounds_planned"] or 1),
        "status": row["status"],
        "outcome": (row["outcome"] or "") if "outcome" in keys else "",
        "coverage": coverage,
        "stop_reason": (row["stop_reason"] or "") if "stop_reason" in keys else "",
        "selection_mode": (row["selection_mode"] or "auto") if "selection_mode" in keys else "auto",
        "verify_cmd": (row["verify_cmd"] or "") if "verify_cmd" in keys else "",
        "verification": verification,
        "agents": agents,
        "roles": roles,
        "synthesizer": row["synthesizer"] or "auto",
        "synthesis_text": row["synthesis_text"] or "",
        "owner_pid": row["owner_pid"] if "owner_pid" in keys else None,
        "execution_profile": (row["execution_profile"] or "standard") if "execution_profile" in keys else "standard",
        "loop_config": loop_cfg,
        "control_state": (row["control_state"] or "running") if "control_state" in keys else "running",
        "pause_reason": (row["pause_reason"] or "") if "pause_reason" in keys else "",
        "steering_queue": steering,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "finished_at": row["finished_at"],
    }
    if include_steps and conn is not None:
        srows = conn.execute(
            "SELECT * FROM run_steps WHERE run_id = ? ORDER BY round_num ASC, rowid ASC",
            (row["id"],),
        ).fetchall()
        out["steps"] = [_row_to_step(s) for s in srows]
    return out


def create_run(
    *,
    kind: str,
    title: str,
    prompt: str,
    agents: List[str],
    project_id: Optional[str] = None,
    project_path: Optional[str] = None,
    mode: str = "readonly",
    rounds_planned: int = 1,
    roles: Optional[Dict[str, str]] = None,
    synthesizer: str = "auto",
    status: str = "queued",
    run_id: Optional[str] = None,
    owner_pid: Optional[int] = None,
    execution_profile: str = "standard",
    loop_config: Optional[Dict[str, Any]] = None,
    control_state: str = "running",
    pause_reason: str = "",
    selection_mode: str = "auto",
    verify_cmd: str = "",
    db: Optional[Path] = None,
) -> Dict[str, Any]:
    rid = run_id or f"run_{uuid.uuid4().hex[:10]}"
    now = utc_now()
    pid = os.getpid() if owner_pid is None else owner_pid
    prof = execution_profile if execution_profile in ("standard", "long", "loop") else "standard"
    ctrl = control_state if control_state in ("running", "pausing", "paused", "stopped") else "running"
    sel_mode = selection_mode if selection_mode in ("strict", "prefer", "auto") else "auto"
    conn = _ensure_db(db)
    conn.execute(
        """
        INSERT INTO runs (
            id, kind, title, prompt, project_id, project_path, mode, rounds_planned,
            status, agents_json, roles_json, synthesizer, synthesis_text, owner_pid,
            execution_profile, loop_config_json, control_state, pause_reason, steering_queue_json,
            outcome, coverage_json, stop_reason, selection_mode, verify_cmd, verification_json,
            created_at, updated_at, finished_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, '[]', '', '{}', '', ?, ?, '{}', ?, ?, NULL)
        """,
        (
            rid,
            kind,
            title.strip() or "未命名任务",
            prompt,
            project_id,
            str(Path(project_path).expanduser().resolve()) if project_path else None,
            mode,
            int(rounds_planned),
            status,
            json.dumps(agents, ensure_ascii=False),
            json.dumps(roles or {}, ensure_ascii=False),
            synthesizer,
            pid,
            prof,
            json.dumps(loop_config or {}, ensure_ascii=False),
            ctrl,
            pause_reason or "",
            sel_mode,
            (verify_cmd or "").strip(),
            now,
            now,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM runs WHERE id = ?", (rid,)).fetchone()
    return _row_to_run(row, include_steps=True, conn=conn)


def is_run_cancelled_db(run_id: str, db: Optional[Path] = None) -> bool:
    """Returns True if cancellation was persisted in SQLite (even by another process)."""
    try:
        conn = _ensure_db(db)
        row = conn.execute("SELECT status, control_state FROM runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            return False
        return str(row["status"] or "") == "cancelled" or str(row["control_state"] or "") == "stopped"
    except Exception:
        return False


def update_run(
    run_id: str,
    db: Optional[Path] = None,
    guard_not_cancelled: bool = False,
    **fields: Any,
) -> Optional[Dict[str, Any]]:
    allowed = {
        "status",
        "synthesis_text",
        "finished_at",
        "rounds_planned",
        "synthesizer",
        "title",
        "agents_json",
        "roles_json",
        "owner_pid",
        "execution_profile",
        "loop_config_json",
        "control_state",
        "pause_reason",
        "steering_queue_json",
        "outcome",
        "coverage_json",
        "stop_reason",
        "selection_mode",
        "verify_cmd",
        "verification_json",
    }
    updates = ["updated_at = ?"]
    params: List[Any] = [utc_now()]
    for key, val in fields.items():
        if key not in allowed:
            continue
        updates.append(f"{key} = ?")
        params.append(val)
    params.append(run_id)
    where = "id = ?"
    if guard_not_cancelled and str(fields.get("status") or "") in ("succeeded", "failed", "partial"):
        where = "id = ? AND status != 'cancelled' AND control_state != 'stopped'"
    conn = _ensure_db(db)
    conn.execute(f"UPDATE runs SET {', '.join(updates)} WHERE {where}", params)
    conn.commit()
    row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    return _row_to_run(row, include_steps=True, conn=conn) if row else None


def touch_run_heartbeat(run_id: str, db: Optional[Path] = None) -> None:
    """Lightweight heartbeat keeping runs.updated_at fresh during quiet long-running steps."""
    conn = _ensure_db(db)
    conn.execute("UPDATE runs SET updated_at = ? WHERE id = ?", (utc_now(), run_id))
    conn.commit()


def enqueue_steering(run_id: str, instruction: str, db: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Appends a mid-flight user steering instruction to a run's queue."""
    clean = (instruction or "").strip()
    if not clean:
        return get_run(run_id, db=db)
    conn = _ensure_db(db)
    row = conn.execute("SELECT steering_queue_json FROM runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        return None
    try:
        items = json.loads(row["steering_queue_json"] or "[]")
        if not isinstance(items, list):
            items = []
    except Exception:
        items = []
    items.append({"text": clean, "created_at": utc_now()})
    updated = update_run(run_id, db=db, steering_queue_json=json.dumps(items, ensure_ascii=False))
    if updated:
        events.publish(
            "run_update",
            {
                "run_id": updated["id"],
                "status": updated["status"],
                "control_state": updated["control_state"],
                "steering_count": len(items),
                "updated_at": updated["updated_at"],
            },
        )
    return updated


def consume_steering(run_id: str, db: Optional[Path] = None) -> List[str]:
    """Atomically reads and clears queued steering instructions for the next round."""
    conn = _ensure_db(db)
    row = conn.execute("SELECT steering_queue_json FROM runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        return []
    try:
        items = json.loads(row["steering_queue_json"] or "[]")
        if not isinstance(items, list) or not items:
            return []
    except Exception:
        return []
    texts = [str(it.get("text") if isinstance(it, dict) else it).strip() for it in items]
    texts = [t for t in texts if t]
    conn.execute(
        "UPDATE runs SET steering_queue_json = '[]', updated_at = ? WHERE id = ?",
        (utc_now(), run_id),
    )
    conn.commit()
    return texts


def get_run(run_id: str, db: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    conn = _ensure_db(db)
    row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        return None
    return _row_to_run(row, include_steps=True, conn=conn)


def list_runs(
    limit: int = 30,
    project_path: Optional[str] = None,
    kind: Optional[str] = None,
    db: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    conn = _ensure_db(db)
    clauses: List[str] = []
    params: List[Any] = []
    if project_path:
        norm = str(Path(project_path).expanduser().resolve())
        clauses.append("r.project_path = ?")
        params.append(norm)
    if kind:
        clauses.append("r.kind = ?")
        params.append(kind)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(int(limit), 200)))

    rows = conn.execute(
        f"""
        SELECT r.*,
               COALESCE(st.total, 0) AS st_total,
               COALESCE(st.running, 0) AS st_running,
               COALESCE(st.succeeded, 0) AS st_succeeded,
               COALESCE(st.failed, 0) AS st_failed,
               COALESCE(st.max_round, 0) AS st_max_round
        FROM runs r
        LEFT JOIN (
            SELECT run_id,
                   COUNT(*) AS total,
                   SUM(CASE WHEN status IN ('queued','running') THEN 1 ELSE 0 END) AS running,
                   SUM(CASE WHEN status = 'succeeded' THEN 1 ELSE 0 END) AS succeeded,
                   SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                   MAX(round_num) AS max_round
            FROM run_steps
            GROUP BY run_id
        ) st ON st.run_id = r.id
        {where}
        ORDER BY r.created_at DESC
        LIMIT ?
        """,
        params,
    ).fetchall()

    results: List[Dict[str, Any]] = []
    for row in rows:
        item = _row_to_run(row, include_steps=False)
        item["step_summary"] = {
            "total": int(row["st_total"] or 0),
            "running": int(row["st_running"] or 0),
            "succeeded": int(row["st_succeeded"] or 0),
            "failed": int(row["st_failed"] or 0),
            "max_round": int(row["st_max_round"] or 0),
        }
        results.append(item)
    return results


def active_step_counts(db: Optional[Path] = None) -> Dict[str, int]:
    conn = _ensure_db(db)
    rows = conn.execute(
        """
        SELECT agent_id, COUNT(*) AS cnt
        FROM run_steps
        WHERE status IN ('queued', 'running')
        GROUP BY agent_id
        """
    ).fetchall()
    return {row["agent_id"]: int(row["cnt"] or 0) for row in rows}


def create_step(
    *,
    run_id: str,
    round_num: int,
    round_label: str,
    agent_id: str,
    role_label: str = "",
    model: str = "",
    worktree_path: Optional[str] = None,
    command_preview: str = "",
    status: str = "queued",
    db: Optional[Path] = None,
) -> Dict[str, Any]:
    sid = f"step_{uuid.uuid4().hex[:10]}"
    now = utc_now()
    conn = _ensure_db(db)
    conn.execute(
        """
        INSERT INTO run_steps (
            id, run_id, round_num, round_label, agent_id, role_label, model,
            worktree_path, command_preview, status, output_text, error_text,
            diff_summary, duration_ms, last_activity_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', '', 0, ?)
        """,
        (sid, run_id, round_num, round_label, agent_id, role_label, model, worktree_path, command_preview, status, now),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM run_steps WHERE id = ?", (sid,)).fetchone()
    return _row_to_step(row)


def update_step(step_id: str, db: Optional[Path] = None, **fields: Any) -> Optional[Dict[str, Any]]:
    allowed = {
        "status",
        "exit_code",
        "output_text",
        "error_text",
        "diff_summary",
        "duration_ms",
        "started_at",
        "last_activity_at",
        "finished_at",
        "command_preview",
        "worktree_path",
        "model",
        "phase_meta_json",
    }
    updates: List[str] = []
    params: List[Any] = []
    for key, val in fields.items():
        if key not in allowed:
            continue
        updates.append(f"{key} = ?")
        params.append(val)
    if not updates:
        return None
    params.append(step_id)
    conn = _ensure_db(db)
    conn.execute(f"UPDATE run_steps SET {', '.join(updates)} WHERE id = ?", params)
    conn.commit()
    row = conn.execute("SELECT * FROM run_steps WHERE id = ?", (step_id,)).fetchone()
    return _row_to_step(row) if row else None


# ---------------------------------------------------------------------------
# Worktrees
# ---------------------------------------------------------------------------

def _row_to_worktree(row: sqlite3.Row) -> Dict[str, Any]:
    keys = row.keys()
    try:
        verification = json.loads(row["verification_json"] or "{}") if "verification_json" in keys else {}
        if not isinstance(verification, dict):
            verification = {}
    except Exception:
        verification = {}
    return {
        "id": row["id"],
        "run_id": row["run_id"],
        "agent_id": row["agent_id"],
        "project_path": row["project_path"],
        "worktree_path": row["worktree_path"],
        "branch_name": row["branch_name"],
        "base_branch": row["base_branch"] or "HEAD",
        "base_commit": row["base_commit"] or "",
        "status": row["status"],
        "diff_stat": row["diff_stat"] or "",
        "verification_status": (row["verification_status"] or "") if "verification_status" in keys else "",
        "verification": verification,
        "created_at": row["created_at"],
        "merged_at": row["merged_at"],
        "cleaned_at": row["cleaned_at"],
    }


def create_worktree_record(
    *,
    run_id: str,
    agent_id: str,
    project_path: str,
    worktree_path: str,
    branch_name: str,
    base_branch: str = "HEAD",
    base_commit: str = "",
    status: str = "active",
    wt_id: Optional[str] = None,
    db: Optional[Path] = None,
) -> Dict[str, Any]:
    wid = wt_id or f"wt_{uuid.uuid4().hex[:10]}"
    now = utc_now()
    conn = _ensure_db(db)
    conn.execute(
        """
        INSERT INTO worktrees (
            id, run_id, agent_id, project_path, worktree_path, branch_name,
            base_branch, base_commit, status, diff_stat, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?)
        """,
        (wid, run_id, agent_id, project_path, worktree_path, branch_name, base_branch, base_commit, status, now),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM worktrees WHERE id = ?", (wid,)).fetchone()
    return _row_to_worktree(row)


def get_worktree(wt_id: str, db: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    conn = _ensure_db(db)
    row = conn.execute("SELECT * FROM worktrees WHERE id = ?", (wt_id,)).fetchone()
    return _row_to_worktree(row) if row else None

def list_worktrees(
    *,
    run_id: Optional[str] = None,
    project_path: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 100,
    db: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    conn = _ensure_db(db)
    clauses: List[str] = []
    params: List[Any] = []
    if run_id:
        clauses.append("run_id = ?")
        params.append(run_id)
    if project_path:
        clauses.append("project_path = ?")
        params.append(str(Path(project_path).expanduser().resolve()))
    if status:
        clauses.append("status = ?")
        params.append(status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(int(limit), 500)))
    rows = conn.execute(
        f"SELECT * FROM worktrees {where} ORDER BY created_at DESC LIMIT ?",
        params,
    ).fetchall()
    return [_row_to_worktree(r) for r in rows]


def update_worktree(wt_id: str, db: Optional[Path] = None, **fields: Any) -> Optional[Dict[str, Any]]:
    allowed = {"status", "diff_stat", "verification_status", "verification_json", "merged_at", "cleaned_at"}
    updates: List[str] = []
    params: List[Any] = []
    for key, val in fields.items():
        if key not in allowed:
            continue
        updates.append(f"{key} = ?")
        params.append(val)
    if not updates:
        return get_worktree(wt_id, db=db)
    params.append(wt_id)
    conn = _ensure_db(db)
    conn.execute(f"UPDATE worktrees SET {', '.join(updates)} WHERE id = ?", params)
    conn.commit()
    row = conn.execute("SELECT * FROM worktrees WHERE id = ?", (wt_id,)).fetchone()
    return _row_to_worktree(row) if row else None


# ---------------------------------------------------------------------------
# Cross-process Events Bus
# ---------------------------------------------------------------------------

def append_event(
    event_type: str,
    payload: Dict[str, Any],
    *,
    origin_pid: Optional[int] = None,
    created_at: Optional[float] = None,
    db: Optional[Path] = None,
) -> int:
    conn = _ensure_db(db)
    pid = os.getpid() if origin_pid is None else int(origin_pid)
    ts = float(time.time() if created_at is None else created_at)
    def _write() -> int:
        cur = conn.execute(
            "INSERT INTO events (origin_pid, event_type, payload_json, created_at) VALUES (?, ?, ?, ?)",
            (pid, str(event_type or "message"), json.dumps(payload or {}, ensure_ascii=False), ts),
        )
        seq_val = int(cur.lastrowid or 0)
        if seq_val > _EVENTS_KEEP_ROWS and (seq_val % 50 == 0):
            conn.execute("DELETE FROM events WHERE seq < ?", (seq_val - _EVENTS_KEEP_ROWS,))
        conn.commit()
        return seq_val

    return with_write_retry(_write)


def latest_event_seq(db: Optional[Path] = None) -> int:
    conn = _ensure_db(db)
    row = conn.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM events").fetchone()
    return int(row["m"] or 0) if row else 0


def read_events_since(
    after_seq: int,
    *,
    limit: int = 100,
    exclude_pid: Optional[int] = None,
    db: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    conn = _ensure_db(db)
    safe_lim = max(1, min(int(limit), 500))
    if exclude_pid is not None:
        rows = conn.execute(
            """
            SELECT seq, origin_pid, event_type, payload_json, created_at
            FROM events
            WHERE seq > ? AND origin_pid != ?
            ORDER BY seq ASC
            LIMIT ?
            """,
            (int(after_seq), int(exclude_pid), safe_lim),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT seq, origin_pid, event_type, payload_json, created_at
            FROM events
            WHERE seq > ?
            ORDER BY seq ASC
            LIMIT ?
            """,
            (int(after_seq), safe_lim),
        ).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        try:
            data = json.loads(r["payload_json"] or "{}")
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        out.append({
            "seq": int(r["seq"]),
            "origin_pid": int(r["origin_pid"]),
            "event": str(r["event_type"]),
            "data": data,
            "ts": float(r["created_at"]),
        })
    return out


# ---------------------------------------------------------------------------
# Antigravity Context Watchdog & Handoff Sidecar
# ---------------------------------------------------------------------------

def _row_to_watchdog_config(row: sqlite3.Row) -> Dict[str, Any]:
    keys = row.keys()
    return {
        "enabled": bool(row["enabled"]),
        "poll_interval_sec": int(row["poll_interval_sec"] or 3),
        "yellow_tokens": int(row["yellow_tokens"] or 300000),
        "red_tokens": int(row["red_tokens"] or 400000),
        "yellow_avg_latency_sec": int(row["yellow_avg_latency_sec"] or 45),
        "red_step_latency_sec": int(row["red_step_latency_sec"] or 90),
        "yellow_inflight_sec": int(row["yellow_inflight_sec"] or 60),
        "red_inflight_sec": int(row["red_inflight_sec"] or 110),
        "auto_compress": bool(row["auto_compress"]),
        "compressor_agent": str(row["compressor_agent"] or "zcode"),
        "compressor_model": str(row["compressor_model"] or ""),
        "notify_enabled": bool(row["notify_enabled"]),
        "notify_yellow": bool(row["notify_yellow"]),
        "notify_red": bool(row["notify_red"]),
        "notify_cooldown_min": int(row["notify_cooldown_min"] or 20),
        "archive_after_days": int(row["archive_after_days"] or 3) if "archive_after_days" in keys else 3,
        "updated_at": row["updated_at"],
    }


def _default_watchdog_config() -> Dict[str, Any]:
    return {
        "enabled": True,
        "poll_interval_sec": 3,
        "yellow_tokens": 300000,
        "red_tokens": 400000,
        "yellow_avg_latency_sec": 45,
        "red_step_latency_sec": 90,
        "yellow_inflight_sec": 60,
        "red_inflight_sec": 110,
        "auto_compress": True,
        "compressor_agent": "zcode",
        "compressor_model": "",
        "notify_enabled": True,
        "notify_yellow": False,
        "notify_red": True,
        "notify_cooldown_min": 20,
        "archive_after_days": 3,
        "updated_at": utc_now(),
    }


def get_watchdog_config(db: Optional[Path] = None) -> Dict[str, Any]:
    conn = _ensure_db(db)
    row = conn.execute("SELECT * FROM watchdog_config WHERE id = 1").fetchone()
    if not row:
        now = utc_now()
        conn.execute("INSERT OR IGNORE INTO watchdog_config (id, updated_at) VALUES (1, ?)", (now,))
        conn.commit()
        row = conn.execute("SELECT * FROM watchdog_config WHERE id = 1").fetchone()
    return _row_to_watchdog_config(row) if row else _default_watchdog_config()


def update_watchdog_config(db: Optional[Path] = None, **fields: Any) -> Dict[str, Any]:
    conn = _ensure_db(db)
    cur = get_watchdog_config(db=db)
    int_ranges = {
        "poll_interval_sec": (1, 60),
        "yellow_tokens": (20000, 2000000),
        "red_tokens": (30000, 3000000),
        "yellow_avg_latency_sec": (5, 600),
        "red_step_latency_sec": (10, 900),
        "yellow_inflight_sec": (10, 900),
        "red_inflight_sec": (15, 1200),
        "notify_cooldown_min": (1, 240),
        "archive_after_days": (1, 30),
    }
    bool_fields = {"enabled", "auto_compress", "notify_enabled", "notify_yellow", "notify_red"}
    updates: List[str] = []
    params: List[Any] = []
    merged: Dict[str, Any] = dict(cur)

    for k, val in fields.items():
        if val is None:
            continue
        if k in bool_fields:
            bval = 1 if bool(val) else 0
            updates.append(f"{k} = ?")
            params.append(bval)
            merged[k] = bool(bval)
        elif k in int_ranges:
            lo, hi = int_ranges[k]
            try:
                ival = max(lo, min(hi, int(val)))
            except (TypeError, ValueError):
                continue
            updates.append(f"{k} = ?")
            params.append(ival)
            merged[k] = ival
        elif k == "compressor_agent":
            sval = str(val).strip().lower() or "zcode"
            updates.append("compressor_agent = ?")
            params.append(sval)
            merged["compressor_agent"] = sval
        elif k == "compressor_model":
            sval = str(val).strip()
            updates.append("compressor_model = ?")
            params.append(sval)
            merged["compressor_model"] = sval

    # Ensure red threshold is always strictly above yellow threshold
    if merged["red_tokens"] <= merged["yellow_tokens"]:
        fixed = merged["yellow_tokens"] + 50000
        if "red_tokens = ?" in updates:
            idx = updates.index("red_tokens = ?")
            params[idx] = fixed
        else:
            updates.append("red_tokens = ?")
            params.append(fixed)
        merged["red_tokens"] = fixed

    if updates:
        now = utc_now()
        updates.append("updated_at = ?")
        params.append(now)
        conn.execute(f"UPDATE watchdog_config SET {', '.join(updates)} WHERE id = 1", params)
        conn.commit()
    result = get_watchdog_config(db=db)
    events.publish("watchdog_config", result)
    return result


def _row_to_watchdog_session(row: sqlite3.Row) -> Dict[str, Any]:
    try:
        latencies = json.loads(row["recent_latencies_json"] or "[]")
        if not isinstance(latencies, list):
            latencies = []
    except Exception:
        latencies = []
    try:
        reasons = json.loads(row["alert_reasons_json"] or "[]")
        if not isinstance(reasons, list):
            reasons = []
    except Exception:
        reasons = []
    muted_until = row["muted_until"]
    muted_active = False
    if muted_until:
        dt = _parse_iso_utc(muted_until)
        if dt and dt > datetime.now(timezone.utc):
            muted_active = True
    if bool(row["mute_until_checkpoint"]):
        muted_active = True
    return {
        "conversation_id": row["conversation_id"],
        "title": row["title"] or "",
        "project_id": row["project_id"] or "",
        "project_name": row["project_name"] or "",
        "workspace_path": row["workspace_path"] or "",
        "model": row["model"] or "",
        "is_busy": bool(row["is_busy"]),
        "last_modified_at": row["last_modified_at"],
        "transcript_path": row["transcript_path"] or "",
        "transcript_inode": int(row["transcript_inode"] or 0),
        "transcript_offset": int(row["transcript_offset"] or 0),
        "latest_step_index": int(row["latest_step_index"] if row["latest_step_index"] is not None else -1),
        "last_checkpoint_step": int(row["last_checkpoint_step"] if row["last_checkpoint_step"] is not None else -1),
        "context_tokens": int(row["context_tokens"] or 0),
        "recent_latencies": [round(float(x), 1) for x in latencies if isinstance(x, (int, float))],
        "avg_latency_sec": round(float(row["avg_latency_sec"] or 0.0), 1),
        "max_latency_sec": round(float(row["max_latency_sec"] or 0.0), 1),
        "inflight_sec": round(float(row["inflight_sec"] or 0.0), 1),
        "alert_level": row["alert_level"] or "green",
        "alert_reasons": [str(r) for r in reasons],
        "last_alert_level": row["last_alert_level"] or "green",
        "last_alert_at": row["last_alert_at"],
        "last_alert_tokens": int(row["last_alert_tokens"] or 0),
        "muted_until": muted_until,
        "mute_until_checkpoint": bool(row["mute_until_checkpoint"]),
        "muted_active": muted_active,
        "parent_conv_id": row["parent_conv_id"] or "",
        "chain_root_id": row["chain_root_id"] or row["conversation_id"],
        "chain_depth": int(row["chain_depth"] or 1),
        "chain_link_source": row["chain_link_source"] or "",
        "compress_status": row["compress_status"] or "idle",
        "last_compressed_step": int(row["last_compressed_step"] if row["last_compressed_step"] is not None else -1),
        "last_compressed_tokens": int(row["last_compressed_tokens"] or 0),
        "last_compressed_at": row["last_compressed_at"],
        "compressor_used": row["compressor_used"] or "",
        "handoff_path": row["handoff_path"] or "",
        "handoff_version": int(row["handoff_version"] or 0),
        "redacted_count": int(row["redacted_count"] or 0),
        "compress_error": row["compress_error"] or "",
        "archived": bool(row["archived"]) if "archived" in row.keys() else False,
        "archived_at": row["archived_at"] if "archived_at" in row.keys() else None,
        "updated_at": row["updated_at"],
    }


_WATCHDOG_SESSION_COLS = {
    "title", "project_id", "project_name", "workspace_path", "model", "is_busy",
    "last_modified_at", "transcript_path", "transcript_inode", "transcript_offset",
    "latest_step_index", "last_checkpoint_step", "context_tokens",
    "recent_latencies_json", "avg_latency_sec", "max_latency_sec", "inflight_sec",
    "alert_level", "alert_reasons_json", "last_alert_level", "last_alert_at",
    "last_alert_tokens", "muted_until", "mute_until_checkpoint",
    "parent_conv_id", "chain_root_id", "chain_depth", "chain_link_source",
    "compress_status", "last_compressed_step", "last_compressed_tokens",
    "last_compressed_at", "compressor_used", "handoff_path", "handoff_version",
    "redacted_count", "compress_error", "archived", "archived_at",
}


def get_watchdog_session(conversation_id: str, db: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    conn = _ensure_db(db)
    row = conn.execute(
        "SELECT * FROM watchdog_sessions WHERE conversation_id = ?",
        (str(conversation_id),),
    ).fetchone()
    return _row_to_watchdog_session(row) if row else None


def list_watchdog_sessions(
    project_id: Optional[str] = None,
    workspace_path: Optional[str] = None,
    limit: int = 30,
    include_archived: bool = False,
    db: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    conn = _ensure_db(db)
    clauses: List[str] = []
    params: List[Any] = []
    if not include_archived:
        clauses.append("COALESCE(archived, 0) = 0")
    if project_id:
        clauses.append("project_id = ?")
        params.append(str(project_id))
    if workspace_path:
        norm = str(Path(workspace_path).expanduser().resolve())
        clauses.append("(workspace_path = ? OR workspace_path = ?)")
        params.extend([norm, str(workspace_path).rstrip("/")])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(int(limit), 200)))
    rows = conn.execute(
        f"""
        SELECT * FROM watchdog_sessions
        {where}
        ORDER BY
            is_busy DESC,
            COALESCE(last_modified_at, '') DESC,
            CASE alert_level WHEN 'red' THEN 0 WHEN 'yellow' THEN 1 ELSE 2 END ASC
        LIMIT ?
        """,
        params,
    ).fetchall()
    return [_row_to_watchdog_session(r) for r in rows]


def archive_stale_watchdog_sessions(cutoff_iso: str, db: Optional[Path] = None) -> int:
    """Marks non-busy sessions older than cutoff_iso as archived so they stop being tailed or compressed."""
    conn = _ensure_db(db)
    now = utc_now()
    cur = conn.execute(
        """
        UPDATE watchdog_sessions
        SET archived = 1,
            archived_at = ?,
            is_busy = 0,
            updated_at = ?
        WHERE COALESCE(archived, 0) = 0
          AND is_busy = 0
          AND COALESCE(last_modified_at, updated_at, '') != ''
          AND COALESCE(last_modified_at, updated_at, '') < ?
        """,
        (now, now, str(cutoff_iso)),
    )
    conn.commit()
    return int(cur.rowcount or 0)


def archive_watchdog_sessions_by_ids(
    conversation_ids: Iterable[str],
    db: Optional[Path] = None,
) -> int:
    """Marks the specified watchdog sessions as archived immediately (e.g. synced from Antigravity)."""
    ids = list(dict.fromkeys(str(c).strip() for c in conversation_ids if str(c).strip()))
    if not ids:
        return 0
    conn = _ensure_db(db)
    now = utc_now()
    total = 0
    chunk_size = 500
    for i in range(0, len(ids), chunk_size):
        chunk = ids[i:i + chunk_size]
        placeholders = ", ".join(["?"] * len(chunk))
        cur = conn.execute(
            f"""
            UPDATE watchdog_sessions
            SET archived = 1,
                archived_at = ?,
                is_busy = 0,
                updated_at = ?
            WHERE COALESCE(archived, 0) = 0
              AND conversation_id IN ({placeholders})
            """,
            [now, now] + chunk,
        )
        total += int(cur.rowcount or 0)
    conn.commit()
    return total


def upsert_watchdog_session(
    conversation_id: str,
    data: Dict[str, Any],
    db: Optional[Path] = None,
) -> Dict[str, Any]:
    conn = _ensure_db(db)
    cid = str(conversation_id).strip()
    now = utc_now()
    existing = conn.execute(
        "SELECT conversation_id FROM watchdog_sessions WHERE conversation_id = ?",
        (cid,),
    ).fetchone()
    filtered = {k: v for k, v in (data or {}).items() if k in _WATCHDOG_SESSION_COLS}
    if not existing:
        cols = ["conversation_id", "updated_at"] + list(filtered.keys())
        vals: List[Any] = [cid, now] + list(filtered.values())
        placeholders = ", ".join(["?"] * len(cols))
        conn.execute(
            f"INSERT INTO watchdog_sessions ({', '.join(cols)}) VALUES ({placeholders})",
            vals,
        )
    elif filtered:
        sets = ["updated_at = ?"] + [f"{k} = ?" for k in filtered.keys()]
        vals = [now] + list(filtered.values()) + [cid]
        conn.execute(
            f"UPDATE watchdog_sessions SET {', '.join(sets)} WHERE conversation_id = ?",
            vals,
        )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM watchdog_sessions WHERE conversation_id = ?",
        (cid,),
    ).fetchone()
    return _row_to_watchdog_session(row)


def update_watchdog_session(
    conversation_id: str,
    db: Optional[Path] = None,
    **fields: Any,
) -> Optional[Dict[str, Any]]:
    conn = _ensure_db(db)
    cid = str(conversation_id).strip()
    filtered = {k: v for k, v in fields.items() if k in _WATCHDOG_SESSION_COLS}
    existing = conn.execute(
        "SELECT conversation_id FROM watchdog_sessions WHERE conversation_id = ?",
        (cid,),
    ).fetchone()
    if not existing:
        return None
    if filtered:
        sets = ["updated_at = ?"] + [f"{k} = ?" for k in filtered.keys()]
        vals: List[Any] = [utc_now()] + list(filtered.values()) + [cid]
        conn.execute(
            f"UPDATE watchdog_sessions SET {', '.join(sets)} WHERE conversation_id = ?",
            vals,
        )
        conn.commit()
    row = conn.execute(
        "SELECT * FROM watchdog_sessions WHERE conversation_id = ?",
        (cid,),
    ).fetchone()
    return _row_to_watchdog_session(row) if row else None
