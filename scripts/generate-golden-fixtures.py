#!/usr/bin/env python3
"""Generates deterministic synthetic golden fixtures for all 5 remaining built-in Swift providers.

Leaves existing `.claude` and `.codex` fixtures untouched and updates `tests/fixtures/golden/expected.json`.
Zero personal data; SQLite files use DELETE journal mode so no -wal/-shm sidecars are left behind.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "golden"
EPOCH_SEC = 1766448000
EPOCH_MS = EPOCH_SEC * 1000


def _encode_varint(n: int) -> bytes:
    out = bytearray()
    val = int(n)
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _pb_varint_field(field_no: int, val: int) -> bytes:
    return _encode_varint((field_no << 3) | 0) + _encode_varint(val)


def _pb_bytes_field(field_no: int, payload: bytes) -> bytes:
    return _encode_varint((field_no << 3) | 2) + _encode_varint(len(payload)) + payload


def _fresh_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    for suf in ("", "-wal", "-shm"):
        p = Path(str(path) + suf)
        if p.exists():
            p.unlink()
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=DELETE;")
    return conn


def gen_antigravity() -> dict:
    base = ROOT / ".gemini" / "antigravity"
    sum_db = _fresh_db(base / "conversation_summaries.db")
    sum_db.execute(
        """
        CREATE TABLE conversation_summaries (
            conversation_id TEXT PRIMARY KEY,
            title TEXT,
            preview TEXT,
            last_modified_time TEXT,
            status TEXT,
            not_fully_idle INTEGER,
            workspace_uris TEXT,
            parent_conversation_id TEXT,
            nesting_depth INTEGER
        )
        """
    )
    sum_db.execute(
        "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "conv-demo-1",
            "Demo Refactor",
            "",
            "2026-12-23T08:00:00Z",
            "IDLE",
            0,
            '["file:///Users/demo/acme-api"]',
            "",
            0,
        ),
    )
    sum_db.commit()
    sum_db.close()

    conv_db = _fresh_db(base / "conversations" / "conv-demo-1.db")
    conv_db.execute("CREATE TABLE steps (metadata BLOB)")
    for inp, cached, out, reas in ((200, 500, 100, 30), (100, 200, 50, 10)):
        ts_msg = _pb_varint_field(1, EPOCH_SEC) + _pb_varint_field(2, 0)
        usage_msg = (
            _pb_varint_field(2, inp)
            + _pb_varint_field(3, out)
            + _pb_varint_field(5, cached)
            + _pb_varint_field(10, reas)
        )
        meta = _pb_bytes_field(1, ts_msg) + _pb_bytes_field(9, usage_msg)
        conv_db.execute("INSERT INTO steps (metadata) VALUES (?)", (meta,))
    conv_db.commit()
    conv_db.close()

    return {
        "calls": 2,
        "input": 300,
        "cached": 700,
        "cacheWrite": 0,
        "output": 150,
        "reasoning": 40,
        "total": 1150,
        "windows": [],
    }


def gen_zcode() -> dict:
    tasks_db = _fresh_db(ROOT / ".zcode" / "v2" / "tasks-index.sqlite")
    tasks_db.execute("CREATE TABLE projects (project_id TEXT, name TEXT)")
    tasks_db.execute(
        """
        CREATE TABLE tasks (
            task_id TEXT,
            title TEXT,
            cli_title TEXT,
            workspace_path TEXT,
            task_status TEXT,
            updated_at INTEGER,
            pinned INTEGER,
            project_id TEXT,
            deleted INTEGER,
            archived INTEGER
        )
        """
    )
    tasks_db.execute("INSERT INTO projects VALUES ('proj-demo', 'acme-api')")
    tasks_db.execute(
        "INSERT INTO tasks VALUES ('task-demo-1', 'Demo Audit', '', '/Users/demo/acme-api', 'idle', ?, 0, 'proj-demo', 0, 0)",
        (EPOCH_MS,),
    )
    tasks_db.commit()
    tasks_db.close()

    rt_db = _fresh_db(ROOT / ".zcode" / "cli" / "db" / "db.sqlite")
    rt_db.execute("CREATE TABLE session_runtime_presence (session_id TEXT)")
    rt_db.execute("CREATE TABLE turn_usage (session_id TEXT, status TEXT)")
    rt_db.execute(
        """
        CREATE TABLE model_usage (
            started_at INTEGER,
            input_tokens INTEGER,
            output_tokens INTEGER,
            reasoning_tokens INTEGER,
            cache_creation_input_tokens INTEGER,
            cache_read_input_tokens INTEGER,
            status TEXT
        )
        """
    )
    rt_db.executemany(
        "INSERT INTO model_usage VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (EPOCH_MS, 500, 120, 20, 50, 200, "completed"),
            (EPOCH_MS + 60000, 300, 80, 10, 0, 100, "completed"),
        ],
    )
    rt_db.commit()
    rt_db.close()

    return {
        "calls": 2,
        "input": 450,
        "cached": 300,
        "cacheWrite": 50,
        "output": 200,
        "reasoning": 30,
        "total": 1000,
        "windows": [],
    }


def gen_workbuddy() -> dict:
    db = _fresh_db(ROOT / ".workbuddy" / "workbuddy.db")
    db.execute(
        """
        CREATE TABLE sessions (
            id TEXT,
            custom_title TEXT,
            title TEXT,
            cwd TEXT,
            updated_at INTEGER,
            status TEXT,
            deleted_at INTEGER,
            is_background_automation INTEGER
        )
        """
    )
    db.execute("CREATE TABLE session_usage (session_id TEXT, credit_json TEXT)")
    db.execute(
        "INSERT INTO sessions VALUES ('sess-demo-1', '', 'Demo Analysis', '/Users/demo/acme-api', ?, 'idle', NULL, 0)",
        (EPOCH_MS,),
    )
    db.execute("INSERT INTO session_usage VALUES ('sess-demo-1', '{\"chat\": 12.5}')")
    db.commit()
    db.close()

    jsonl = ROOT / ".workbuddy" / "projects" / "demo-proj" / "sess-demo-1.jsonl"
    jsonl.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        {
            "timestamp": EPOCH_MS,
            "message": {"usage": {"input_tokens": 400, "cache_read_input_tokens": 150, "output_tokens": 90}},
        },
        {
            "timestamp": EPOCH_MS + 60000,
            "message": {"usage": {"input_tokens": 200, "cache_read_input_tokens": 50, "output_tokens": 60}},
        },
    ]
    jsonl.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")

    return {
        "calls": 2,
        "input": 400,
        "cached": 200,
        "cacheWrite": 0,
        "output": 150,
        "reasoning": 0,
        "total": 750,
        "windows": [],
    }


def gen_minimax() -> dict:
    db = _fresh_db(ROOT / ".minimax" / "v2" / "sqlite" / "runtime-state.sqlite")
    db.execute(
        """
        CREATE TABLE local_runtime_sessions (
            session_id TEXT,
            title TEXT,
            status TEXT,
            workspace_dir TEXT,
            updated_at_ms INTEGER,
            created_at_ms INTEGER,
            archived INTEGER,
            visibility TEXT,
            session_kind TEXT
        )
        """
    )
    db.execute(
        """
        CREATE TABLE local_runtime_token_usage (
            ts INTEGER,
            input_tokens INTEGER,
            output_tokens INTEGER,
            reasoning_tokens INTEGER,
            cache_read_tokens INTEGER,
            cache_write_tokens INTEGER,
            cost_usd REAL
        )
        """
    )
    db.execute(
        "INSERT INTO local_runtime_sessions VALUES ('mm-demo-1', 'Demo Review', 'idle', '/Users/demo/acme-api', ?, ?, 0, 'visible', 'conversation')",
        (EPOCH_MS, EPOCH_MS),
    )
    db.executemany(
        "INSERT INTO local_runtime_token_usage VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (EPOCH_MS, 180, 90, 20, 60, 10, 0.01),
            (EPOCH_MS + 60000, 120, 60, 10, 40, 0, 0.005),
        ],
    )
    db.commit()
    db.close()

    return {
        "calls": 2,
        "input": 300,
        "cached": 100,
        "cacheWrite": 10,
        "output": 150,
        "reasoning": 30,
        "total": 560,
        "windows": [],
    }


def gen_qoder() -> dict:
    db = _fresh_db(ROOT / "Library" / "Application Support" / "com.qodercn.app.stable" / "main.sqlite")
    db.execute(
        """
        CREATE TABLE chat_sessions (
            session_id TEXT,
            title TEXT,
            cwd TEXT,
            updated_at INTEGER,
            created_at INTEGER,
            deleted_at INTEGER,
            archived INTEGER,
            session_kind TEXT
        )
        """
    )
    db.execute("CREATE TABLE chat_session_active_turns (session_id TEXT)")
    db.execute(
        """
        CREATE TABLE chat_session_messages (
            turn_id TEXT,
            message_id TEXT,
            turn_total_tokens INTEGER,
            turn_credits REAL,
            turn_started_at INTEGER,
            created_at INTEGER
        )
        """
    )
    db.execute(
        "INSERT INTO chat_sessions VALUES ('qd-demo-1', 'Demo Check', '/Users/demo/acme-api', ?, ?, NULL, 0, 'standard')",
        (EPOCH_MS, EPOCH_MS),
    )
    db.executemany(
        "INSERT INTO chat_session_messages VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("turn-1", "msg-1a", 300, 1.0, EPOCH_MS, EPOCH_MS),
            ("turn-1", "msg-1b", 450, 1.5, EPOCH_MS, EPOCH_MS),
            ("turn-2", "msg-2a", 250, 0.8, EPOCH_MS + 60000, EPOCH_MS + 60000),
        ],
    )
    db.commit()
    db.close()

    return {
        "calls": 2,
        "input": 0,
        "cached": 0,
        "cacheWrite": 0,
        "output": 0,
        "reasoning": 0,
        "total": 700,
        "windows": [],
    }


def main() -> None:
    expected_path = ROOT / "expected.json"
    expected = json.loads(expected_path.read_text(encoding="utf-8"))
    expected["antigravity"] = gen_antigravity()
    expected["zcode"] = gen_zcode()
    expected["workbuddy"] = gen_workbuddy()
    expected["minimax"] = gen_minimax()
    expected["qoder"] = gen_qoder()
    expected_path.write_text(json.dumps(expected, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"updated {expected_path} with {len(expected)} providers")


if __name__ == "__main__":
    main()
