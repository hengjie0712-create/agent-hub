"""Agent Hub v0.9 unified orchestration, Pet Companion chat, cross-agent memory & proactive feedback, context watchdog/handoff, long-running/loop engine, declarative provider registry, telemetry, Studio server, and MCP engine."""

from __future__ import annotations

import os
import platform
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import providers as _providers


def _load_version() -> str:
    candidates = [
        Path(__file__).resolve().parent.parent / "VERSION",
        Path(__file__).resolve().parent / "VERSION",
    ]
    for cand in candidates:
        try:
            if cand.is_file():
                val = cand.read_text(encoding="utf-8").strip()
                if val:
                    return val
        except OSError:
            pass
    return "0.9.0"


VERSION = _load_version()
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 17890

AGENT_ORDER: List[str] = []
AGENT_META: Dict[str, Dict[str, Any]] = {}

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")


def reload_registry() -> List[str]:
    """Refreshes AGENT_ORDER and AGENT_META in place from built-in and user provider manifests."""
    reg = _providers.reload_registry()
    order = list(reg.keys())
    meta = {pid: _providers.build_agent_meta(m) for pid, m in reg.items()}
    AGENT_ORDER[:] = order
    AGENT_META.clear()
    AGENT_META.update(meta)
    return list(AGENT_ORDER)


def get_agent_order(force: bool = False) -> List[str]:
    reg = _providers.load_registry(force=force)
    order = list(reg.keys())
    if order != AGENT_ORDER:
        AGENT_ORDER[:] = order
        AGENT_META.clear()
        AGENT_META.update({pid: _providers.build_agent_meta(m) for pid, m in reg.items()})
    return list(AGENT_ORDER)


def get_agent_meta(force: bool = False) -> Dict[str, Dict[str, Any]]:
    get_agent_order(force=force)
    return dict(AGENT_META)


reload_registry()


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text or "")


def data_dir() -> Path:
    override = os.environ.get("AGENTHUB_DATA_DIR")
    path = Path(override).expanduser() if override else (Path.home() / ".agenthub")
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    return data_dir() / "hub.db"


def resolve_python() -> str:
    uv_glob = sorted(
        (Path.home() / ".local/share/uv/python").glob("cpython-3.*/bin/python3*"),
        reverse=True,
    )
    for cand in uv_glob:
        if cand.is_file() and os.access(cand, os.X_OK) and not cand.name.endswith("-config"):
            return str(cand)
    return shutil.which("python3") or sys.executable


def _workspace_root() -> Path:
    return Path(__file__).resolve().parent.parent


def resolve_agenthub_bin() -> Optional[str]:
    env_bin = os.environ.get("AGENTHUB_BIN")
    if env_bin and os.path.isfile(env_bin) and os.access(env_bin, os.X_OK):
        return env_bin

    app_bin = Path("/Applications/AgentHub.app/Contents/MacOS/AgentHub")
    if app_bin.is_file() and os.access(app_bin, os.X_OK):
        return str(app_bin)

    root = _workspace_root()
    arch = platform.machine().lower()
    candidates: List[Path] = []

    env_build = os.environ.get("AGENTHUB_BUILD_DIR")
    if env_build:
        candidates.append(Path(env_build) / "release/AgentHub")
        candidates.append(Path(env_build) / "out/Products/Release/AgentHub")

    if arch in ("x86_64", "amd64"):
        candidates.extend([
            root / ".build/x86_64-apple-macosx/release/AgentHub",
            root / ".build/arm64-apple-macosx/release/AgentHub",
        ])
    else:
        candidates.extend([
            root / ".build/arm64-apple-macosx/release/AgentHub",
            root / ".build/x86_64-apple-macosx/release/AgentHub",
        ])
    candidates.append(root / ".build/release/AgentHub")

    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)

    build_dir = root / ".build"
    if build_dir.is_dir():
        for cand in build_dir.rglob("Products/Release/AgentHub"):
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
    return None
