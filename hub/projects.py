"""Hybrid project directory discovery (Antigravity workspaces + run history + pinned favorites)."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .db import list_projects, list_recent_run_project_paths, list_watchdog_sessions
from .watchdog import antigravity_root

_IGNORED_PREFIXES = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders")
_IGNORED_SUBSTRINGS = (
    "/.gemini/antigravity/worktrees/",
    "/.agenthub-worktrees/",
)


def _normalize_dir(raw: str) -> str:
    try:
        return str(Path(raw).expanduser().resolve()).rstrip("/") or "/"
    except Exception:
        return str(raw or "").strip().rstrip("/")


def _is_ignored_auto_dir(path: str) -> bool:
    norm = path.rstrip("/")
    if not norm or norm == "/":
        return True
    home = str(Path.home().resolve()).rstrip("/")
    if norm == home:
        return True
    for pref in _IGNORED_PREFIXES:
        if norm == pref or norm.startswith(pref + "/"):
            return True
    for sub in _IGNORED_SUBSTRINGS:
        if sub in norm or norm.endswith(sub.rstrip("/")):
            return True
    return False


def _parse_ts_epoch(raw: Optional[str]) -> float:
    if not raw:
        return 0.0
    s = str(raw).strip()
    if not s:
        return 0.0
    try:
        s_norm = s.replace(" ", "T").replace("Z", "+00:00")
        if "." in s_norm:
            dot_idx = s_norm.index(".")
            tz_pos = len(s_norm)
            for ch in ("+", "-"):
                p = s_norm.find(ch, dot_idx)
                if p != -1 and p < tz_pos:
                    tz_pos = p
            frac = s_norm[dot_idx + 1 : tz_pos][:6]
            s_norm = s_norm[: dot_idx + 1] + frac + s_norm[tz_pos:]
        dt = datetime.fromisoformat(s_norm)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return float(dt.timestamp())
    except Exception:
        return 0.0


def _read_antigravity_workspaces(agy_root: Optional[Path] = None) -> List[Dict[str, Any]]:
    root = agy_root or antigravity_root()
    db_file = root / "conversation_summaries.db"
    if not db_file.is_file():
        return []
    uri = f"file:{urllib.parse.quote(str(db_file))}?mode=ro"
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        rows = conn.execute(
            """
            SELECT workspace_uris, last_modified_time, not_fully_idle, status
            FROM conversation_summaries
            WHERE workspace_uris IS NOT NULL AND trim(workspace_uris) != ''
            ORDER BY not_fully_idle DESC, last_modified_time DESC
            LIMIT 80
            """
        ).fetchall()
    except Exception:
        return []
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    merged: Dict[str, Dict[str, Any]] = {}
    for ws_raw, last_mod, not_idle, status in rows:
        try:
            uris = json.loads(ws_raw)
        except Exception:
            continue
        if not isinstance(uris, list):
            continue
        is_active = bool(not_idle) or str(status or "").upper() in (
            "RUNNING", "ACTIVE", "CASCADE_RUN_STATUS_RUNNING"
        )
        mod_str = str(last_mod or "").strip()
        mod_epoch = _parse_ts_epoch(mod_str)
        for u in uris:
            if not isinstance(u, str) or not u.startswith("file://"):
                continue
            parsed = urllib.parse.urlparse(u)
            raw_path = urllib.parse.unquote(parsed.path).rstrip("/")
            if not raw_path:
                continue
            norm = _normalize_dir(raw_path)
            cur = merged.get(norm)
            if cur is None:
                merged[norm] = {
                    "path": norm,
                    "is_active": is_active,
                    "last_used_at": mod_str,
                    "last_epoch": mod_epoch,
                }
            else:
                if is_active:
                    cur["is_active"] = True
                if mod_epoch > cur["last_epoch"]:
                    cur["last_epoch"] = mod_epoch
                    cur["last_used_at"] = mod_str
    items = list(merged.values())
    items.sort(key=lambda x: (0 if x["is_active"] else 1, -float(x["last_epoch"])))
    return items


def discover_project_directories(
    *,
    db: Optional[Path] = None,
    agy_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Aggregates pinned favorites, Antigravity active workspaces, and recent run directories."""
    home_str = str(Path.home().resolve()).rstrip("/")
    entries: Dict[str, Dict[str, Any]] = {}

    def _ensure_entry(norm_path: str, name: Optional[str] = None) -> Dict[str, Any]:
        item = entries.get(norm_path)
        if item is None:
            short = (
                "~" + norm_path[len(home_str) :]
                if norm_path.startswith(home_str + "/")
                else norm_path
            )
            item = {
                "path": norm_path,
                "name": (name or "").strip() or os.path.basename(norm_path) or norm_path,
                "shortPath": short,
                "isGit": os.path.exists(os.path.join(norm_path, ".git")),
                "pinned": False,
                "sources": [],
                "activeInAntigravity": False,
                "lastUsedAt": "",
                "_epoch": 0.0,
            }
            entries[norm_path] = item
        elif name and name.strip() and not item["name"]:
            item["name"] = name.strip()
        return item

    def _add_source(item: Dict[str, Any], src: str) -> None:
        if src not in item["sources"]:
            item["sources"].append(src)

    def _bump_time(item: Dict[str, Any], ts_str: str) -> None:
        ep = _parse_ts_epoch(ts_str)
        if ep > item["_epoch"]:
            item["_epoch"] = ep
            item["lastUsedAt"] = ts_str

    # 1. Pinned / manually managed projects (pinned entries are always kept if directory exists)
    for proj in list_projects(db=db):
        raw_p = str(proj.get("path") or "").strip()
        if not raw_p:
            continue
        norm = _normalize_dir(raw_p)
        if not os.path.isdir(norm):
            continue
        is_pinned = bool(proj.get("pinned"))
        if not is_pinned and _is_ignored_auto_dir(norm):
            continue
        item = _ensure_entry(norm, name=proj.get("name"))
        if is_pinned:
            item["pinned"] = True
            _add_source(item, "pinned")
        _bump_time(item, str(proj.get("updated_at") or ""))

    # 2. Antigravity workspaces (DB + active watchdog sessions)
    agy_items = _read_antigravity_workspaces(agy_root=agy_root)
    active_agy_candidates: List[Tuple[int, float, str]] = []
    for aw in agy_items:
        norm = aw["path"]
        if not os.path.isdir(norm) or _is_ignored_auto_dir(norm):
            continue
        item = _ensure_entry(norm)
        _add_source(item, "antigravity")
        if aw.get("is_active"):
            item["activeInAntigravity"] = True
        _bump_time(item, str(aw.get("last_used_at") or ""))
        active_agy_candidates.append(
            (0 if aw.get("is_active") else 1, -float(aw.get("last_epoch") or 0.0), norm)
        )

    try:
        wd_sessions = list_watchdog_sessions(limit=40, include_archived=False, db=db)
    except Exception:
        wd_sessions = []
    for s in wd_sessions:
        ws = str(s.get("workspace_path") or "").strip()
        if not ws:
            continue
        norm = _normalize_dir(ws)
        if not os.path.isdir(norm) or _is_ignored_auto_dir(norm):
            continue
        item = _ensure_entry(norm)
        _add_source(item, "antigravity")
        if s.get("is_busy"):
            item["activeInAntigravity"] = True
        _bump_time(item, str(s.get("last_modified_at") or ""))
        active_agy_candidates.append(
            (0 if s.get("is_busy") else 1, -_parse_ts_epoch(s.get("last_modified_at")), norm)
        )

    # 3. Historical run project directories
    for raw_p, last_at in list_recent_run_project_paths(limit=40, db=db):
        norm = _normalize_dir(raw_p)
        if not os.path.isdir(norm) or _is_ignored_auto_dir(norm):
            continue
        item = _ensure_entry(norm)
        _add_source(item, "history")
        _bump_time(item, last_at)

    ranked = list(entries.values())
    ranked.sort(
        key=lambda x: (
            0 if x["pinned"] else 1,
            0 if x["activeInAntigravity"] else 1,
            -float(x["_epoch"]),
            x["name"].lower(),
        )
    )

    public_items: List[Dict[str, Any]] = []
    for it in ranked:
        public_items.append(
            {
                "path": it["path"],
                "name": it["name"],
                "shortPath": it["shortPath"],
                "isGit": it["isGit"],
                "pinned": it["pinned"],
                "sources": it["sources"],
                "activeInAntigravity": it["activeInAntigravity"],
                "lastUsedAt": it["lastUsedAt"],
            }
        )

    active_agy_project = ""
    if active_agy_candidates:
        active_agy_candidates.sort()
        active_agy_project = active_agy_candidates[0][2]

    return {
        "projects": public_items,
        "activeAntigravityProject": active_agy_project,
    }


def browse_directory_osascript(initial_path: Optional[str] = None) -> Dict[str, Any]:
    """Opens native macOS folder picker via osascript (fallback when running in regular browser)."""
    init_dir = ""
    if initial_path and str(initial_path).strip():
        cand = _normalize_dir(str(initial_path).strip())
        if os.path.isdir(cand):
            init_dir = cand
    script = (
        "on run argv\n"
        "  try\n"
        "    if (count of argv) > 0 and (item 1 of argv) is not \"\" then\n"
        "      set startAlias to POSIX file (item 1 of argv) as alias\n"
        "      set chosen to choose folder with prompt \"选择项目目录\" default location startAlias\n"
        "    else\n"
        "      set chosen to choose folder with prompt \"选择项目目录\"\n"
        "    end if\n"
        "    return POSIX path of chosen\n"
        "  on error number -128\n"
        "    return \"__CANCELLED__\"\n"
        "  end try\n"
        "end run"
    )
    try:
        proc = subprocess.run(
            ["osascript", "-", init_dir],
            input=script,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=120,
        )
    except Exception as exc:
        return {"ok": False, "error": f"唤起目录选择器失败：{exc}"}
    out = (proc.stdout or "").strip()
    if out == "__CANCELLED__" or proc.returncode != 0:
        if out == "__CANCELLED__" or "-128" in (proc.stderr or ""):
            return {"ok": False, "cancelled": True}
        return {"ok": False, "error": (proc.stderr or "未选择目录").strip()[:200]}
    chosen = out.rstrip("/") or "/"
    if not os.path.isdir(chosen):
        return {"ok": False, "error": "所选目录无效"}
    return {"ok": True, "path": chosen}
