"""Unified CLI adapters with live model catalogs, streaming NDJSON, idle timeouts, and safe cooldowns."""

from __future__ import annotations

import codecs
import json
import os
import re
import selectors
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from . import AGENT_ORDER, data_dir, get_agent_order, providers, strip_ansi
from .db import clear_cooldown, set_cooldown
from .timeouts import (
    PARTIAL_MIN_CHARS,
    ProcessLivenessTracker,
    TimeoutPolicy,
    compute_timeout_policy,
)

_PROC_LOCK = threading.Lock()
_ACTIVE_PROCS: Dict[str, List[subprocess.Popen]] = {}
_CANCELLED_RUNS: Set[str] = set()

_PROBE_LOCK = threading.Lock()
_VERSION_CACHE: Dict[Tuple[str, str], Tuple[float, Dict[str, object]]] = {}
_VERSION_CACHE_TTL = 300.0

_CATALOG_LOCK = threading.Lock()
_CATALOG_CACHE: Tuple[float, Dict[str, Dict[str, Any]]] = (0.0, {})
_CATALOG_TTL = 300.0

# The `zcode` launcher keeps the CLI's own login and model settings apart from the desktop app's.
# Never touch `~/.zcode/v2/` or run `zcode login` automatically.
_ZCODE_CLI_HOME = Path.home() / ".local/share/zcode-cli"
_ZCODE_NEEDS_LOGIN = (
    "ZCode 命令行尚未登录：在终端运行 `zcode login bigmodel` 并在浏览器里授权后即可使用"
    "（桌面版的登录不能复用）"
)

_EFFORT_WORDS = {
    "disabled", "enabled", "default", "minimal", "low", "medium",
    "high", "xhigh", "max", "ultra", "persistent",
}
_WORKBUDDY_CURATED = [
    "glm-5.3", "glm-5.4", "glm-5.3-flash", "kimi-k3.1-pro", "kimi-k3-2", "kimi-k3.2-flash",
    "minimax-m4", "deepseek-v4-pro", "deepseek-v4.1-flash", "qwen4-max",
    "step-5", "hy4std", "hy4flash",
]
_WORKBUDDY_EFFORTS = ["low", "medium", "high", "xhigh", "max"]
_MINIMAX_DEFAULT_MODELS = [
    "minimax/MiniMax-M4", "minimax/MiniMax-M3",
    "minimax/MiniMax-M3.1-Flash", "minimax/DeepSeek-Flash",
]
_MINIMAX_EFFORTS = ["default", "low", "medium", "high", "xhigh", "max"]
_CODEX_FALLBACK_EFFORTS = ["low", "medium", "high", "xhigh", "max"]
_QODER_CURATED = [
    "Auto", "Fast", "GLM-5.3", "GLM-5.4", "Qwen4-Max",
    "MiniMax-M4", "DeepSeek-V4-Pro", "Kimi-K3.1-Pro", "Step-5",
]
_QODER_EFFORTS = ["low", "medium", "high", "max"]
_CLAUDE_CURATED = ["claude-opus-4-6", "claude-sonnet-4-6", "claude-haiku-4-5"]
_CLAUDE_EFFORTS = ["low", "medium", "high", "max"]


@dataclass
class AgentExecutionResult:
    agent_id: str
    ok: bool
    exit_code: int
    output_text: str
    error_text: str
    duration_ms: int
    command_preview: str
    rate_limited: bool = False
    cooldown_until: Optional[str] = None
    cooldown_reason: str = ""
    timed_out: bool = False
    timeout_kind: Optional[str] = None  # "idle" | "wall" | None
    partial_preserved: bool = False
    extensions_used: int = 0
    timeout_policy_summary: str = ""
    last_phase: str = ""


_MINIMAL_ENV_KEYS = (
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE",
    "TERM", "TMPDIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
    "NO_COLOR", "CI",
)


def build_env(extra: Optional[Dict[str, str]] = None, *, minimal: bool = False) -> Dict[str, str]:
    if minimal:
        env = {k: os.environ[k] for k in _MINIMAL_ENV_KEYS if k in os.environ}
    else:
        env = dict(os.environ)
    home = str(Path.home())
    preferred = [
        f"{home}/.local/bin",
        f"{home}/.minimax-code/bin",
        f"{home}/.qoder-cn/entry",
        "/usr/local/bin",
        "/opt/homebrew/bin",
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
    ]
    current = env.get("PATH", "").split(":") if env.get("PATH") else []
    merged: List[str] = []
    for item in preferred + current:
        if item and item not in merged:
            merged.append(item)
    env["PATH"] = ":".join(merged)
    env["NO_COLOR"] = "1"
    env.setdefault("CI", "1")
    if extra:
        env.update(extra)
    return env


def _find_binary(name: str, fallbacks: List[str]) -> Optional[str]:
    for cand in fallbacks:
        p = Path(cand).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return shutil.which(name, path=build_env()["PATH"])


def locate_cli(agent_id: str) -> Optional[Tuple[List[str], Dict[str, str], str]]:
    """Returns (base_argv, extra_env, display_path) or None if CLI is unavailable."""
    home = str(Path.home())
    if agent_id == "zcode":
        zwrapper = Path(f"{home}/.local/bin/zcode")
        if zwrapper.is_file() and os.access(zwrapper, os.X_OK):
            return ([str(zwrapper)], {}, str(zwrapper))
        return None
    manifest = providers.get_provider(agent_id)
    if manifest:
        disc = manifest.get("discovery") or {}
        binary = str(disc.get("binary") or "").strip()
        fallbacks = [
            os.path.expanduser(str(p))
            for p in (disc.get("fallback_paths") or [])
            if str(p).strip()
        ]
        if binary:
            b = _find_binary(binary, fallbacks)
            return ([b], {}, b) if b else None
    return None


def _zcode_is_ready() -> bool:
    """Checks only ~/.local/share/zcode-cli/provider_config.json (never desktop ~/.zcode/v2/)."""
    cfg = _ZCODE_CLI_HOME / "provider_config.json"
    if not cfg.is_file():
        return False
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
        return bool((data.get("config") or {}).get("defaultModelSelection"))
    except Exception:
        return False


def _canonical_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


# ---------------------------------------------------------------------------
# Live Model Catalog (non-secret files only, cached 300s)
# ---------------------------------------------------------------------------

def _zcode_read_active_selection() -> Tuple[str, str, str]:
    provider_id = "account:bigmodel-individual-coding-plan"
    model_id = ""
    effort = ""
    cfg_path = _ZCODE_CLI_HOME / "provider_config.json"
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            sel = (data.get("config") or {}).get("defaultModelSelection") or {}
            if sel.get("providerId"):
                provider_id = str(sel["providerId"])
            if sel.get("modelId"):
                model_id = str(sel["modelId"]).strip()
            opts = sel.get("options") or {}
            if opts.get("reasoningLevel"):
                effort = str(opts["reasoningLevel"]).strip()
        except Exception:
            pass
    return provider_id, model_id, effort


def _zcode_reasoning_levels_from_data(model_id: str, mcr: Dict[str, Any]) -> List[str]:
    """Scan BOTH modelRules (regex inheritance in order) AND templateModelRules."""
    target = (model_id or "").strip()
    if not target:
        return []

    levels: List[str] = []
    # 1. modelRules: regex rules applied in order (later matching rules override earlier ones)
    for rule in mcr.get("modelRules") or []:
        if not isinstance(rule, dict):
            continue
        pattern = str(rule.get("modelMatch") or "").strip()
        if not pattern:
            continue
        try:
            matched = bool(re.search(pattern, target, flags=re.IGNORECASE))
        except re.error:
            matched = False
        if not matched:
            continue
        vals = (((rule.get("config") or {}).get("optionSpecs") or {}).get("reasoningLevel") or {}).get("values")
        if isinstance(vals, list) and vals:
            levels = [str(v).strip() for v in vals if str(v).strip()]

    # 2. templateModelRules: exact modelId match if modelRules had nothing (or supplies explicit list)
    target_low = target.lower()
    for rule in mcr.get("templateModelRules") or []:
        if not isinstance(rule, dict):
            continue
        if str(rule.get("modelId") or "").strip().lower() != target_low:
            continue
        vals = (((rule.get("config") or {}).get("optionSpecs") or {}).get("reasoningLevel") or {}).get("values")
        if isinstance(vals, list) and vals:
            levels = [str(v).strip() for v in vals if str(v).strip()]

    return levels


def _load_zcode_catalog() -> Dict[str, Any]:
    provider_id, active_model, active_effort = _zcode_read_active_selection()
    builtin_path = _ZCODE_CLI_HOME / "zcode-builtin.json"
    model_ids: List[str] = []
    mcr: Dict[str, Any] = {}

    if builtin_path.is_file():
        try:
            data = json.loads(builtin_path.read_text(encoding="utf-8"))
            cfg = data.get("config") or {}
            mcr = cfg.get("modelConfigRules") or {}
            for pr in (cfg.get("providerConfigRules") or {}).get("providerRules") or []:
                if not isinstance(pr, dict):
                    continue
                if pr.get("providerId") == provider_id:
                    for mid in (pr.get("config") or {}).get("builtinModelIds") or []:
                        ms = str(mid).strip()
                        if ms and ms not in model_ids:
                            model_ids.append(ms)
                    break
            for rule in mcr.get("builtinProviderModelRules") or []:
                if not isinstance(rule, dict):
                    continue
                if rule.get("providerId") != provider_id:
                    continue
                if (rule.get("config") or {}).get("enabled") is False:
                    continue
                ms = str(rule.get("modelId") or "").strip()
                if ms and ms not in model_ids:
                    model_ids.append(ms)
        except Exception:
            pass

    if not model_ids:
        model_ids = ["GLM-5.4", "GLM-5.3", "GLM-5.3-Flash", "GLM-5.2", "GLM-5-Turbo"]
    if active_model and active_model not in model_ids:
        model_ids.insert(0, active_model)

    options: List[Dict[str, Any]] = []
    for mid in model_ids:
        effs = _zcode_reasoning_levels_from_data(mid, mcr)
        if not effs:
            low = mid.lower()
            if "5.2" in low:
                effs = ["disabled", "high", "max"]
            elif "turbo" in low or "5.1" in low:
                effs = ["disabled", "enabled"]
            else:
                effs = ["low", "high", "max"]
        options.append({"id": mid, "label": mid, "efforts": effs})

    return {
        "options": options,
        "defaultModel": active_model or (options[0]["id"] if options else ""),
        "defaultEffort": active_effort or "",
    }


def _load_minimax_catalog() -> Dict[str, Any]:
    cfg_path = Path.home() / ".minimax/config.yaml"
    models: List[str] = []
    default_model = ""
    default_effort = "default"
    advisor_enabled: Optional[bool] = None
    default_advisor_enabled: Optional[bool] = None
    default_advisor_model = ""
    if cfg_path.is_file():
        try:
            lines = cfg_path.read_text(encoding="utf-8", errors="replace").splitlines()
            current_provider = "minimax"
            provider_indent: Optional[int] = None
            models_indent: Optional[int] = None
            in_thinking = False
            in_advisor = False
            in_default_advisor = False
            for ln in lines:
                low = ln.lower()
                # Strictly skip any credential/secret lines
                if any(s in low for s in ("apikey", "api_key", "token", "secret", "password", "authorization", "cookie", "bearer")):
                    continue
                stripped = ln.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                indent = len(ln) - len(ln.lstrip())

                if indent == 0:
                    in_thinking = False
                    in_advisor = False
                    in_default_advisor = False

                m_def = re.match(r"^defaultModel:\s*['\"]?([^'\"\s#]+)['\"]?", stripped)
                if m_def and indent == 0:
                    default_model = m_def.group(1).strip()
                    continue
                if re.match(r"^defaultModelThinking:\s*$", stripped) and indent == 0:
                    in_thinking = True
                    continue
                if in_thinking:
                    m_eff = re.match(r"^effort:\s*['\"]?([^'\"\s#]+)['\"]?", stripped)
                    if m_eff:
                        default_effort = m_eff.group(1).strip()
                        continue

                if re.match(r"^advisor:\s*$", stripped) and indent == 0:
                    in_advisor = True
                    continue
                if in_advisor:
                    m_ae = re.match(r"^enabled:\s*(true|false)\b", stripped, re.IGNORECASE)
                    if m_ae and indent == 2:
                        advisor_enabled = m_ae.group(1).lower() == "true"
                    continue

                if re.match(r"^defaultAdvisor:\s*$", stripped) and indent == 0:
                    in_default_advisor = True
                    continue
                if in_default_advisor:
                    if indent == 2:
                        m_dae = re.match(r"^enabled:\s*(true|false)\b", stripped, re.IGNORECASE)
                        if m_dae:
                            default_advisor_enabled = m_dae.group(1).lower() == "true"
                            continue
                        m_dam = re.match(r"^model:\s*['\"]?([^'\"\s#]+)['\"]?", stripped)
                        if m_dam:
                            default_advisor_model = m_dam.group(1).strip()
                            continue
                    continue

                if re.match(r"^provider:\s*$", stripped) and indent == 0:
                    provider_indent = 0
                    models_indent = None
                    continue
                if provider_indent is not None:
                    if indent == 0 and not stripped.startswith("provider:"):
                        provider_indent = None
                        models_indent = None
                        continue
                    if models_indent is None:
                        m_prov = re.match(r"^([A-Za-z0-9._-]+):\s*$", stripped)
                        if m_prov and indent == 2:
                            current_provider = m_prov.group(1)
                            continue
                        if re.match(r"^models:\s*$", stripped) and indent == 4:
                            models_indent = 4
                            continue
                    else:
                        if indent <= models_indent:
                            models_indent = None
                            m_prov = re.match(r"^([A-Za-z0-9._-]+):\s*$", stripped)
                            if m_prov and indent == 2:
                                current_provider = m_prov.group(1)
                            continue
                        m_mod = re.match(r"^([A-Za-z0-9._/-]+):\s*$", stripped)
                        if m_mod and indent == models_indent + 2:
                            name = m_mod.group(1)
                            full = name if "/" in name else f"{current_provider}/{name}"
                            if full not in models:
                                models.append(full)
        except Exception:
            pass

    for fallback in _MINIMAX_DEFAULT_MODELS:
        if fallback not in models:
            models.append(fallback)
    if default_model and default_model not in models:
        models.insert(0, default_model)
    if default_advisor_model and default_advisor_model not in models:
        models.append(default_advisor_model)

    if advisor_enabled is False or default_advisor_enabled is False:
        default_advisor = "off"
    elif (advisor_enabled is not False and default_advisor_enabled is not False) and default_advisor_model:
        default_advisor = default_advisor_model
    else:
        default_advisor = ""

    options = [{"id": mid, "label": mid.split("/", 1)[-1], "efforts": list(_MINIMAX_EFFORTS)} for mid in models]
    return {
        "options": options,
        "defaultModel": default_model or (options[0]["id"] if options else ""),
        "defaultEffort": default_effort,
        "supportsAdvisor": True,
        "defaultAdvisor": default_advisor,
        "advisorOptions": [dict(o) for o in options],
    }


def _load_codex_catalog() -> Dict[str, Any]:
    cache_path = Path.home() / ".codex/models_cache.json"
    cfg_path = Path.home() / ".codex/config.toml"
    default_model = ""
    default_effort = ""
    if cfg_path.is_file():
        try:
            for ln in cfg_path.read_text(encoding="utf-8", errors="replace").splitlines():
                m_mod = re.match(r'^\s*model\s*=\s*"([^"]+)"', ln)
                if m_mod:
                    default_model = m_mod.group(1).strip()
                    continue
                m_eff = re.match(r'^\s*model_reasoning_effort\s*=\s*"([^"]+)"', ln)
                if m_eff:
                    default_effort = m_eff.group(1).strip()
        except Exception:
            pass

    options: List[Dict[str, Any]] = []
    if cache_path.is_file():
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            raw_models = data.get("models") or []
            visible = [m for m in raw_models if isinstance(m, dict) and m.get("visibility") == "list"]
            source = visible or [m for m in raw_models if isinstance(m, dict)]
            for m in source:
                slug = str(m.get("slug") or "").strip()
                if not slug:
                    continue
                label = str(m.get("display_name") or slug).strip()
                srl = m.get("supported_reasoning_levels")
                effs: List[str] = []
                if isinstance(srl, list):
                    for item in srl:
                        val = item.get("effort") if isinstance(item, dict) else item
                        if val:
                            effs.append(str(val).strip())
                if not effs:
                    effs = list(_CODEX_FALLBACK_EFFORTS)
                options.append({"id": slug, "label": label, "efforts": effs})
        except Exception:
            pass

    if default_model and all(o["id"] != default_model for o in options):
        options.insert(0, {"id": default_model, "label": default_model, "efforts": list(_CODEX_FALLBACK_EFFORTS)})

    return {
        "options": options,
        "defaultModel": default_model or (options[0]["id"] if options else ""),
        "defaultEffort": default_effort,
    }


def _load_workbuddy_catalog() -> Dict[str, Any]:
    options = [{"id": mid, "label": mid, "efforts": list(_WORKBUDDY_EFFORTS)} for mid in _WORKBUDDY_CURATED]
    return {"options": options, "defaultModel": "", "defaultEffort": ""}


def _load_qoder_catalog() -> Dict[str, Any]:
    options = [{"id": mid, "label": mid, "efforts": list(_QODER_EFFORTS)} for mid in _QODER_CURATED]
    return {"options": options, "defaultModel": "Auto", "defaultEffort": ""}


def _load_claude_catalog() -> Dict[str, Any]:
    options = [{"id": mid, "label": mid, "efforts": list(_CLAUDE_EFFORTS)} for mid in _CLAUDE_CURATED]
    return {"options": options, "defaultModel": "claude-sonnet-4-6", "defaultEffort": ""}


def _load_manifest_catalog(manifest: Dict[str, Any]) -> Dict[str, Any]:
    mcfg = manifest.get("models") or {}
    default_effs = [str(e) for e in (mcfg.get("efforts") or [])] or ["low", "medium", "high"]
    options: List[Dict[str, Any]] = []
    for item in mcfg.get("options") or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        oid = str(item["id"]).strip()
        options.append({
            "id": oid,
            "label": str(item.get("label") or oid),
            "efforts": [str(e) for e in (item.get("efforts") or default_effs)],
        })
    return {
        "options": options,
        "defaultModel": str(mcfg.get("default_model") or ""),
        "defaultEffort": str(mcfg.get("default_effort") or ""),
    }


def get_model_catalog(force: bool = False) -> Dict[str, Dict[str, Any]]:
    """Returns cached live + declarative model catalogs for all registered providers (zero secrets)."""
    global _CATALOG_CACHE
    now = time.time()
    reg = providers.load_registry(force=force)
    with _CATALOG_LOCK:
        if (
            not force
            and _CATALOG_CACHE[1]
            and (now - _CATALOG_CACHE[0]) < _CATALOG_TTL
            and set(reg.keys()).issubset(set(_CATALOG_CACHE[1].keys()))
        ):
            return _CATALOG_CACHE[1]

    catalog: Dict[str, Dict[str, Any]] = {}
    for pid, manifest in reg.items():
        if pid == "zcode":
            catalog[pid] = _load_zcode_catalog()
        elif pid == "minimax":
            catalog[pid] = _load_minimax_catalog()
        elif pid == "codex":
            catalog[pid] = _load_codex_catalog()
        elif pid == "workbuddy":
            catalog[pid] = _load_manifest_catalog(manifest) if (manifest.get("models") or {}).get("options") else _load_workbuddy_catalog()
        elif pid == "qoder":
            catalog[pid] = _load_manifest_catalog(manifest) if (manifest.get("models") or {}).get("options") else _load_qoder_catalog()
        elif pid == "claude":
            catalog[pid] = _load_manifest_catalog(manifest) if (manifest.get("models") or {}).get("options") else _load_claude_catalog()
        else:
            catalog[pid] = _load_manifest_catalog(manifest)

    with _CATALOG_LOCK:
        _CATALOG_CACHE = (now, catalog)
    return catalog


def _snap_effort(effort: str, valid_efforts: List[str]) -> str:
    eff = (effort or "").strip().lower()
    if not eff or not valid_efforts:
        return eff
    if eff in valid_efforts:
        return eff
    if "disabled" in valid_efforts and "enabled" in valid_efforts and len(valid_efforts) == 2:
        return "disabled" if eff in ("disabled", "off", "none", "minimal") else "enabled"
    if eff in ("medium", "minimal") and "low" in valid_efforts:
        return "low"
    if eff in ("xhigh", "ultra", "persistent") and "high" in valid_efforts:
        return "high"
    if eff == "max" and "high" in valid_efforts:
        return "high"
    return valid_efforts[0]


_ADVISOR_ALIASES = {
    "m4": "minimax/MiniMax-M4",
    "m3": "minimax/MiniMax-M3",
    "m31flash": "minimax/MiniMax-M3.1-Flash",
    "ds": "minimax/DeepSeek-Flash",
    "deepseek": "minimax/DeepSeek-Flash",
    "deepseekflash": "minimax/DeepSeek-Flash",
}


def _agent_supports_advisor(agent_id: str, catalog_entry: Optional[Dict[str, Any]] = None) -> bool:
    if agent_id == "minimax":
        return True
    cat = catalog_entry if catalog_entry is not None else (get_model_catalog(force=False).get(agent_id) or {})
    return bool(cat.get("supportsAdvisor", False))


def _normalize_advisor_value(agent_id: str, raw_advisor: str, catalog_entry: Optional[Dict[str, Any]] = None) -> str:
    val = (raw_advisor or "").strip()
    if not val:
        return ""
    low = val.lower()
    if low in ("default", "inherit"):
        return ""
    if low in ("off", "none", "false", "disable", "disabled"):
        return "off"
    cat = catalog_entry if catalog_entry is not None else (get_model_catalog(force=False).get(agent_id) or {})
    options: List[Dict[str, Any]] = list(cat.get("advisorOptions") or cat.get("options") or [])
    key = _canonical_key(val)
    if agent_id == "minimax" and key in _ADVISOR_ALIASES:
        return _ADVISOR_ALIASES[key]
    for opt in options:
        oid = str(opt.get("id") or "")
        if oid.lower() == low:
            return oid
    for opt in options:
        oid = str(opt.get("id") or "")
        if _canonical_key(oid) == key or _canonical_key(oid.split("/", 1)[-1]) == key:
            return oid
    return val


def parse_model_spec_full(agent_id: str, raw_spec: str) -> Tuple[str, str, str, str]:
    """Parses flexible model specs into canonical (model_id, effort, context_window, advisor)."""
    spec = (raw_spec or "").strip()
    if not spec:
        return "", "", "", ""

    catalog = get_model_catalog(force=False).get(agent_id) or {}
    supports_advisor = _agent_supports_advisor(agent_id, catalog)
    advisor = ""
    if supports_advisor and "+" in spec:
        spec, raw_adv = spec.rsplit("+", 1)
        spec = spec.strip()
        advisor = _normalize_advisor_value(agent_id, raw_adv, catalog)

    ctx = ""
    if "@" in spec:
        spec, ctx = spec.rsplit("@", 1)
        spec, ctx = spec.strip(), ctx.strip()

    effort = ""
    if "$" in spec:
        model_id, effort = spec.split("$", 1)
        model_id, effort = model_id.strip(), effort.strip().lower()
    elif ":" in spec and agent_id != "minimax":
        left, right = spec.rsplit(":", 1)
        if right.strip().lower() in _EFFORT_WORDS:
            model_id, effort = left.strip(), right.strip().lower()
        else:
            model_id = spec
    else:
        parts = spec.split()
        if len(parts) >= 2 and parts[-1].lower() in _EFFORT_WORDS:
            model_id, effort = " ".join(parts[:-1]).strip(), parts[-1].lower()
        else:
            model_id = spec

    options: List[Dict[str, Any]] = catalog.get("options") or []

    matched_opt: Optional[Dict[str, Any]] = None
    if model_id and options:
        target_exact = model_id.lower()
        target_key = _canonical_key(model_id)
        if agent_id == "minimax" and target_key in _ADVISOR_ALIASES:
            alias_target = _ADVISOR_ALIASES[target_key].lower()
            for opt in options:
                if opt["id"].lower() == alias_target:
                    matched_opt = opt
                    model_id = opt["id"]
                    break
        # 1. Exact case-insensitive match
        if matched_opt is None:
            for opt in options:
                if opt["id"].lower() == target_exact:
                    matched_opt = opt
                    break
        # 2. Alphanumeric fuzzy match (glm5.3 / glm-5.3 -> GLM-5.3)
        if matched_opt is None:
            for opt in options:
                oid = opt["id"]
                if _canonical_key(oid) == target_key or _canonical_key(oid.split("/", 1)[-1]) == target_key:
                    matched_opt = opt
                    break
        if matched_opt is not None:
            model_id = matched_opt["id"]

    if agent_id == "zcode" and effort:
        valid = matched_opt.get("efforts") if matched_opt else []
        if not valid:
            builtin_path = _ZCODE_CLI_HOME / "zcode-builtin.json"
            if builtin_path.is_file():
                try:
                    data = json.loads(builtin_path.read_text(encoding="utf-8"))
                    mcr = (data.get("config") or {}).get("modelConfigRules") or {}
                    valid = _zcode_reasoning_levels_from_data(model_id, mcr)
                except Exception:
                    valid = []
        if valid:
            effort = _snap_effort(effort, valid)
    elif matched_opt and effort:
        valid = matched_opt.get("efforts") or []
        if valid and effort not in valid:
            effort = _snap_effort(effort, valid)
    elif agent_id == "claude" and effort:
        effort = _snap_effort(effort, _CLAUDE_EFFORTS)

    return model_id, effort, ctx, advisor


def parse_model_spec(agent_id: str, raw_spec: str) -> Tuple[str, str, str]:
    """Parses flexible model specs into canonical (model_id, effort, context_window).

    Examples:
      "glm5.3 high" -> ("GLM-5.3", "high", "") for zcode
      "glm-5.3$high" -> ("GLM-5.3", "high", "") for zcode
      "kimi-k3.1-pro$medium@600k" -> ("kimi-k3.1-pro", "medium", "600k") for workbuddy
      "gpt-6.3-astra$xhigh" -> ("gpt-6.3-astra", "xhigh", "") for codex
      "minimax/DeepSeek-Flash$xhigh+minimax/MiniMax-M4" -> ("minimax/DeepSeek-Flash", "xhigh", "") for minimax
    """
    m_id, effort, ctx, _ = parse_model_spec_full(agent_id, raw_spec)
    return m_id, effort, ctx


def normalize_model_spec(
    agent_id: str,
    raw_spec: str,
    effort: Optional[str] = None,
    advisor: Optional[str] = None,
) -> str:
    """Normalizes model + optional effort/advisor overrides into canonical AGENTHUB spec string."""
    catalog = get_model_catalog(force=False).get(agent_id) or {}
    supports_advisor = _agent_supports_advisor(agent_id, catalog)
    model_id, parsed_effort, ctx, parsed_advisor = parse_model_spec_full(agent_id, raw_spec)
    eff = (effort or "").strip().lower() or parsed_effort
    if advisor is None:
        adv = parsed_advisor if supports_advisor else ""
    else:
        adv = _normalize_advisor_value(agent_id, advisor, catalog) if supports_advisor else ""

    if not model_id:
        if not eff and not adv:
            return ""
        model_id = str(catalog.get("defaultModel") or "")
        if not model_id:
            return ""

    if eff:
        for opt in catalog.get("options") or []:
            if opt["id"].lower() == model_id.lower():
                eff = _snap_effort(eff, opt.get("efforts") or [])
                break

    spec = model_id
    if eff:
        spec = f"{spec}${eff}"
    if ctx:
        spec = f"{spec}@{ctx}"
    if supports_advisor and adv:
        spec = f"{spec}+{adv}"
    return spec


def merge_model_spec_update(
    agent_id: str,
    current_default: str,
    *,
    default_model: Optional[str] = None,
    model: Optional[str] = None,
    effort: Optional[str] = None,
    advisor: Optional[str] = None,
    has_advisor: bool = False,
) -> str:
    """Shared merge logic for updating default_model across HTTP API, MCP, and CLI."""
    cur_raw = (current_default or "").strip()
    cur_m, cur_eff, cur_ctx, cur_adv = parse_model_spec_full(agent_id, cur_raw)
    if default_model is not None:
        base_spec = str(default_model)
        eff_arg = effort
        adv_arg = advisor if has_advisor else None
    elif model is not None:
        m_str = str(model).strip()
        if not m_str and not (has_advisor and (advisor or "").strip()):
            return ""
        if not m_str:
            cat = get_model_catalog(force=False).get(agent_id) or {}
            base_spec = str(cat.get("defaultModel") or cur_m or "")
            eff_arg = effort if effort is not None else (cur_eff or None)
            adv_arg = advisor if has_advisor else None
        else:
            base_spec = m_str
            eff_arg = effort
            if has_advisor:
                adv_arg = advisor
            elif "+" in m_str:
                adv_arg = None
            else:
                adv_arg = cur_adv or None
    else:
        cat = get_model_catalog(force=False).get(agent_id) or {}
        base_m = cur_m or str(cat.get("defaultModel") or "")
        base_eff = cur_eff or str(cat.get("defaultEffort") or "")
        base_spec = base_m
        if base_eff:
            base_spec = f"{base_spec}${base_eff}"
        if cur_ctx:
            base_spec = f"{base_spec}@{cur_ctx}"
        if cur_adv:
            base_spec = f"{base_spec}+{cur_adv}"
        eff_arg = effort
        adv_arg = advisor if has_advisor else None

    return normalize_model_spec(agent_id, base_spec, effort=eff_arg, advisor=adv_arg)


def get_agent_models_info(agent_id: str, default_model: str = "") -> Dict[str, Any]:
    cat = get_model_catalog(force=False).get(agent_id) or {"options": [], "defaultModel": "", "defaultEffort": ""}
    options: List[Dict[str, Any]] = [dict(o) for o in (cat.get("options") or [])]
    supports_advisor = _agent_supports_advisor(agent_id, cat)
    default_advisor = str(cat.get("defaultAdvisor") or "") if supports_advisor else ""
    advisor_options: List[Dict[str, Any]] = (
        [dict(o) for o in (cat.get("advisorOptions") or options)] if supports_advisor else []
    )

    raw = (default_model or "").strip()
    if raw:
        cur_model, cur_effort, cur_ctx, cur_advisor = parse_model_spec_full(agent_id, raw)
        cur_spec = normalize_model_spec(agent_id, raw)
    else:
        cur_model = str(cat.get("defaultModel") or "")
        cur_effort = str(cat.get("defaultEffort") or "")
        cur_ctx = ""
        cur_advisor = default_advisor
        cur_spec = f"{cur_model}${cur_effort}" if (cur_model and cur_effort) else cur_model
        if cur_spec and supports_advisor and cur_advisor:
            cur_spec = f"{cur_spec}+{cur_advisor}"

    if cur_model and all(o["id"].lower() != cur_model.lower() for o in options):
        fallback_effs = (
            list(_WORKBUDDY_EFFORTS) if agent_id == "workbuddy"
            else list(_MINIMAX_EFFORTS) if agent_id == "minimax"
            else list(_CLAUDE_EFFORTS) if agent_id == "claude"
            else list(_QODER_EFFORTS) if agent_id == "qoder"
            else list(_CODEX_FALLBACK_EFFORTS)
        )
        options.insert(0, {"id": cur_model, "label": cur_model, "efforts": fallback_effs})
    if supports_advisor and cur_advisor and cur_advisor != "off" and all(o["id"].lower() != cur_advisor.lower() for o in advisor_options):
        advisor_options.insert(0, {"id": cur_advisor, "label": cur_advisor.split("/", 1)[-1], "efforts": []})

    return {
        "currentModel": cur_model,
        "currentEffort": cur_effort,
        "currentContext": cur_ctx,
        "currentAdvisor": cur_advisor,
        "defaultAdvisor": default_advisor,
        "supportsAdvisor": supports_advisor,
        "advisorOptions": advisor_options,
        "currentSpec": cur_spec,
        "options": options,
    }


# ---------------------------------------------------------------------------
# CLI Probing (disk-persisted stat cache, parallel & locked)
# ---------------------------------------------------------------------------

def _probe_cache_path() -> Path:
    return data_dir() / "cli-probe-cache.json"


def _stat_binary(path: Optional[str]) -> Tuple[Optional[int], Optional[int]]:
    if not path:
        return None, None
    try:
        st = os.stat(path)
        return int(st.st_mtime_ns), int(st.st_size)
    except OSError:
        return None, None


def _load_disk_probe_cache(cache_file: Path) -> Dict[str, Dict[str, Any]]:
    if not cache_file.is_file():
        return {}
    try:
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): v for k, v in raw.items() if isinstance(v, dict)}
    except Exception:
        pass
    return {}


def _save_disk_probe_cache(cache_file: Path, payload: Dict[str, Dict[str, Any]]) -> None:
    tmp_path: Optional[str] = None
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix="cli_probe_", suffix=".tmp", dir=str(cache_file.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_path, str(cache_file))
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


def _probe_cli_impl(
    agent_id: str,
    *,
    force: bool = False,
    disk_cache: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[Dict[str, object], Optional[Dict[str, Any]], bool]:
    """Returns (public_info, disk_entry, refreshed_flag)."""
    now = time.time()
    cache_file = _probe_cache_path()
    mem_key = (str(cache_file), agent_id)
    with _PROBE_LOCK:
        cached = _VERSION_CACHE.get(mem_key)
        if not force and cached and (now - cached[0]) < _VERSION_CACHE_TTL:
            return dict(cached[1]), None, False

    loc = locate_cli(agent_id)
    if not loc:
        info: Dict[str, object] = {
            "available": False,
            "path": None,
            "version": None,
            "note": "未找到 CLI 可执行文件",
            "needsSetup": False,
        }
        entry: Dict[str, Any] = {
            "path": None,
            "mtime_ns": None,
            "size": None,
            "available": False,
            "version": None,
            "needsSetup": False,
            "note": str(info["note"]),
        }
        prev = (disk_cache or {}).get(agent_id)
        changed = prev != entry
        with _PROBE_LOCK:
            _VERSION_CACHE[mem_key] = (now, info)
        return dict(info), entry, changed

    base_cmd, extra_env, display_path = loc
    mtime_ns, size = _stat_binary(display_path)
    loaded_disk = disk_cache if disk_cache is not None else _load_disk_probe_cache(cache_file)
    prev = loaded_disk.get(agent_id)

    if (
        not force
        and isinstance(prev, dict)
        and prev.get("available") is True
        and prev.get("path") == display_path
        and prev.get("mtime_ns") == mtime_ns
        and prev.get("size") == size
        and mtime_ns is not None
    ):
        needs_setup = False
        note = str(prev.get("note") or "")
        if agent_id == "zcode":
            if not _zcode_is_ready():
                needs_setup = True
                note = _ZCODE_NEEDS_LOGIN
            elif note == _ZCODE_NEEDS_LOGIN:
                note = ""
        info = {
            "available": True,
            "path": display_path,
            "version": prev.get("version"),
            "note": note,
            "needsSetup": needs_setup,
        }
        entry = {
            "path": display_path,
            "mtime_ns": mtime_ns,
            "size": size,
            "available": True,
            "version": prev.get("version"),
            "needsSetup": needs_setup,
            "note": note,
        }
        with _PROBE_LOCK:
            _VERSION_CACHE[mem_key] = (now, info)
        return dict(info), entry, (prev != entry)

    version = None
    note = ""
    probe_ok = False
    manifest = providers.get_provider(agent_id)
    is_declarative = bool(manifest and (manifest.get("invoke") or {}).get("adapter") == "declarative")
    version_args = ["--version"]
    if manifest and isinstance((manifest.get("probe") or {}).get("version_args"), list):
        cand_args = [str(a) for a in manifest["probe"]["version_args"] if str(a).strip()]
        if cand_args:
            version_args = cand_args
    try:
        proc = subprocess.run(
            base_cmd + version_args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=6,
            env=build_env(extra_env, minimal=is_declarative),
        )
        raw = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode == 0:
            probe_ok = True
            if raw:
                version = raw.splitlines()[0].strip()[:80]
        else:
            note = f"版本探测退出码 {proc.returncode}" + (f": {raw.splitlines()[0][:80]}" if raw else "")
    except Exception as exc:
        note = f"版本检测失败: {exc}"

    needs_setup = False
    if probe_ok and agent_id == "zcode" and not _zcode_is_ready():
        needs_setup = True
        note = _ZCODE_NEEDS_LOGIN

    probe_stage = "configured" if (probe_ok and not needs_setup) else ("needs_setup" if needs_setup else "discovered_unhealthy")
    info = {
        "available": probe_ok,
        "probe_stage": probe_stage,
        "path": display_path,
        "version": version,
        "note": note,
        "needsSetup": needs_setup,
    }
    entry = {
        "path": display_path,
        "mtime_ns": mtime_ns,
        "size": size,
        "available": probe_ok,
        "probe_stage": probe_stage,
        "version": version,
        "needsSetup": needs_setup,
        "note": note,
    }
    with _PROBE_LOCK:
        _VERSION_CACHE[mem_key] = (now, info)
    return dict(info), entry, True


def probe_cli(agent_id: str, force: bool = False) -> Dict[str, object]:
    cache_file = _probe_cache_path()
    with _PROBE_LOCK:
        disk_cache = _load_disk_probe_cache(cache_file)
    info, entry, changed = _probe_cli_impl(agent_id, force=force, disk_cache=disk_cache)
    if changed and entry is not None:
        with _PROBE_LOCK:
            latest = _load_disk_probe_cache(cache_file)
            latest[agent_id] = entry
            _save_disk_probe_cache(cache_file, latest)
    return info


def probe_all_clis(force: bool = False) -> Dict[str, Dict[str, object]]:
    cache_file = _probe_cache_path()
    with _PROBE_LOCK:
        disk_cache = _load_disk_probe_cache(cache_file)

    order = get_agent_order()
    results: Dict[str, Dict[str, object]] = {}
    updates: Dict[str, Dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=max(1, len(order))) as pool:
        futs = {
            aid: pool.submit(_probe_cli_impl, aid, force=force, disk_cache=disk_cache)
            for aid in order
        }
        for aid, fut in futs.items():
            info, entry, changed = fut.result()
            results[aid] = info
            if changed and entry is not None:
                updates[aid] = entry

    if updates:
        with _PROBE_LOCK:
            latest = _load_disk_probe_cache(cache_file)
            latest.update(updates)
            _save_disk_probe_cache(cache_file, latest)
    return results


# ---------------------------------------------------------------------------
# Cancellation Registry
# ---------------------------------------------------------------------------

def _register_proc(run_id: str, proc: subprocess.Popen) -> None:
    with _PROC_LOCK:
        _ACTIVE_PROCS.setdefault(run_id, []).append(proc)


def _unregister_proc(run_id: str, proc: subprocess.Popen) -> None:
    with _PROC_LOCK:
        items = _ACTIVE_PROCS.get(run_id)
        if not items:
            return
        if proc in items:
            items.remove(proc)
        if not items:
            _ACTIVE_PROCS.pop(run_id, None)


def clear_cancel_flag(run_id: str) -> None:
    with _PROC_LOCK:
        _CANCELLED_RUNS.discard(run_id)


def is_cancelled(run_id: str) -> bool:
    with _PROC_LOCK:
        if run_id in _CANCELLED_RUNS:
            return True
    try:
        from .db import is_run_cancelled_db
        if is_run_cancelled_db(run_id):
            with _PROC_LOCK:
                _CANCELLED_RUNS.add(run_id)
            return True
    except Exception:
        pass
    return False


def cancel_run_processes(run_id: str) -> int:
    killed = 0
    with _PROC_LOCK:
        _CANCELLED_RUNS.add(run_id)
        procs = list(_ACTIVE_PROCS.get(run_id, []))
    for proc in procs:
        if proc.poll() is not None:
            continue
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            killed += 1
        except Exception:
            try:
                proc.terminate()
                killed += 1
            except Exception:
                pass
    return killed


# ---------------------------------------------------------------------------
# Rate-limit detection & ZCode provider config
# ---------------------------------------------------------------------------

def _detect_rate_limit(text: str) -> Tuple[bool, Optional[str], str]:
    low = (text or "").lower()
    if not low:
        return False, None, ""
    patterns = [
        "you’ve hit your usage limit",
        "you've hit your usage limit",
        "hit your usage limit",
        "usage limit",
        "quota exceeded",
        "rate limit",
        "too many requests",
        "insufficient_quota",
        "status 429",
        "http 429",
        "token plan",
        "用量上限",
        "额度上限",
        "配额用尽",
        "超出配额",
        "超出限额",
        "请求过于频繁",
        "(2056)",
        "error 2056",
        "余额不足",
        "额度不足",
    ]
    matched = next((p for p in patterns if p in low), None)
    if not matched:
        return False, None, ""

    reason = ""
    for line in text.splitlines():
        if matched in line.lower() or "try again at" in line.lower():
            reason = line.strip()[:240]
            break
    if not reason:
        reason = "触发平台用量或频率限制"

    now_local = datetime.now().astimezone()
    until_dt = now_local + timedelta(minutes=30)
    m = re.search(r"try again at\s+(\d{1,2}):(\d{2})\s*(AM|PM)?", text, flags=re.IGNORECASE)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2))
        ampm = (m.group(3) or "").upper()
        if ampm == "PM" and hour < 12:
            hour += 12
        elif ampm == "AM" and hour == 12:
            hour = 0
        cand = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if cand <= now_local:
            cand += timedelta(days=1)
        until_dt = cand

    return True, until_dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"), reason


_ZCODE_NON_READ_BUILTIN_TOOLS = (
    "Bash Edit Write Agent Skill WebFetch WebSearch "
    "AskUserQuestion EnterPlanMode ExitPlanMode SendMessage TaskStop "
    "TodoRead TodoWrite ListSessions ReadSession CreateSession ForkSession "
    "SendToSession WaitSessions InterruptSession RenameSession ListModels"
)
_ZCODE_ALL_BUILTIN_TOOLS = _ZCODE_NON_READ_BUILTIN_TOOLS + " Read Glob Grep"


def _make_zcode_provider_config(model_spec: str) -> Optional[str]:
    """Creates a temp ZCode provider_config.json with canonical modelId + validated reasoningLevel."""
    model_id, level, _ = parse_model_spec("zcode", model_spec)
    if not model_id:
        return None
    provider_id, _, active_effort = _zcode_read_active_selection()
    if not level:
        level = active_effort

    # Validate level against modelRules + templateModelRules
    builtin_path = _ZCODE_CLI_HOME / "zcode-builtin.json"
    if level and builtin_path.is_file():
        try:
            data = json.loads(builtin_path.read_text(encoding="utf-8"))
            mcr = (data.get("config") or {}).get("modelConfigRules") or {}
            valid_levels = _zcode_reasoning_levels_from_data(model_id, mcr)
            if valid_levels:
                level = _snap_effort(level, valid_levels)
        except Exception:
            pass

    selection: Dict[str, object] = {"providerId": provider_id, "modelId": model_id}
    if level:
        selection["options"] = {"reasoningLevel": level}
    payload = {
        "schemaVersion": 1,
        "config": {
            "providerConfigRules": {"providerRules": []},
            "modelConfigRules": {"providerModelRules": [], "manualProviderModelRules": []},
            "defaultModelSelection": selection,
        },
    }
    fd, path = tempfile.mkstemp(prefix="agenthub_zcode_cfg_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.chmod(path, 0o600)
        return path
    except Exception:
        try:
            os.unlink(path)
        except Exception:
            pass
        return None


# ---------------------------------------------------------------------------
# Command Building (all 5 CLIs wired with model + effort + streaming)
# ---------------------------------------------------------------------------

def build_command(
    agent_id: str,
    prompt: str,
    *,
    cwd: str,
    mode: str = "readonly",
    allow_read_tools: bool = False,
    model: Optional[str] = None,
    effort: Optional[str] = None,
    advisor: Optional[str] = None,
    timeout_sec: int = 300,
    codex_out_file: Optional[str] = None,
    long_run: bool = False,
    max_readonly_turns: Optional[int] = None,
) -> Tuple[List[str], Dict[str, str], str]:
    loc = locate_cli(agent_id)
    if not loc:
        raise FileNotFoundError(f"找不到 {agent_id} 对应的 CLI 工具")
    base_cmd, extra_env, _ = loc
    cmd = list(base_cmd)
    m_id, m_eff, m_ctx, m_adv = parse_model_spec_full(agent_id, model or "")
    if effort:
        m_eff = effort.strip().lower()
    if advisor is not None and _agent_supports_advisor(agent_id):
        m_adv = _normalize_advisor_value(agent_id, advisor)

    if agent_id == "qoder":
        cmd += ["-p", "-o", "stream-json"]
        if m_id:
            cmd += ["-m", m_id]
        if m_eff:
            cmd += ["--reasoning-effort", m_eff]
        if m_ctx:
            cmd += ["--context-window", m_ctx]
        if mode == "readonly":
            if allow_read_tools:
                cmd += ["-w", cwd, "--tools", "Read,Glob,Grep"]
            else:
                cmd += ["--tools", ""]
        else:
            cmd += ["-w", cwd, "--permission-mode", "bypass_permissions"]
        cmd += ["--", prompt]

    elif agent_id == "workbuddy":
        cmd += ["-p", "--output-format", "stream-json", "--include-partial-messages"]
        if m_id:
            cmd += ["--model", m_id]
        if m_eff:
            cmd += ["--effort", m_eff]
        if m_ctx:
            cmd += ["--context-window", m_ctx]
        if mode == "readonly":
            if not long_run:
                turns = max(8, int(max_readonly_turns if max_readonly_turns is not None else 16))
                cmd += ["--max-turns", str(turns)]
            if allow_read_tools:
                cmd += ["--tools", "Read,Glob,Grep"]
            else:
                cmd += ["--tools", ""]
        else:
            cmd += ["--permission-mode", "bypassPermissions"]
        cmd += [prompt]

    elif agent_id == "codex":
        cmd += ["exec", "--skip-git-repo-check", "-C", cwd, "--color", "never", "--json"]
        if m_id:
            cmd += ["-m", m_id]
        if m_eff:
            cmd += ["-c", f'model_reasoning_effort="{m_eff}"']
        if mode == "readonly":
            cmd += ["-s", "read-only", "--ephemeral"]
        else:
            cmd += ["-s", "workspace-write", "-c", 'approval_policy="never"']
        if codex_out_file:
            cmd += ["-o", codex_out_file]
        cmd += [prompt]

    elif agent_id == "minimax":
        cmd += [
            "exec",
            "--cwd", cwd,
            "--output-format", "stream-json",
            "--timeout", f"{max(15, int(timeout_sec))}s",
        ]
        if m_id:
            cmd += ["--model", m_id]
        if m_eff and m_eff != "default":
            cmd += ["--effort", m_eff]
        if m_adv:
            cmd += ["--advisor", m_adv]
        if mode == "readonly":
            if not long_run:
                steps = max(8, int(max_readonly_turns if max_readonly_turns is not None else 16))
                cmd += ["--max-steps", str(steps)]
            cmd += ["--permission", "off"]
        else:
            cmd += ["--permission", "smart"]
        cmd += [prompt]

    elif agent_id == "zcode":
        cmd += [
            "-p", prompt,
            "--cwd", cwd,
            "--no-color",
            "--toolsearch-mode", "auto",
            "--agent-always-background", "off",
        ]
        if mode == "readonly":
            disallowed = _ZCODE_NON_READ_BUILTIN_TOOLS if allow_read_tools else _ZCODE_ALL_BUILTIN_TOOLS
            cmd += ["--mode", "plan", "--disallowed-tools", disallowed]
        else:
            cmd += ["--mode", "yolo", "--disallowed-tools", "AskUserQuestion EnterPlanMode ExitPlanMode"]

    elif agent_id == "claude":
        cmd += ["-p", prompt, "--output-format", "stream-json", "--verbose"]
        if m_id:
            cmd += ["--model", m_id]
        if mode == "readonly":
            cmd += ["--permission-mode", "plan"]
            if allow_read_tools:
                cmd += ["--allowedTools", "Read,Glob,Grep"]
            else:
                cmd += ["--tools", ""]
            if not long_run:
                turns = max(8, int(max_readonly_turns if max_readonly_turns is not None else 16))
                cmd += ["--max-turns", str(turns)]
        else:
            cmd += ["--permission-mode", "acceptEdits"]

    elif agent_id == "antigravity":
        cmd += ["-p", "--output-format", "text"]
        if m_id:
            cmd += ["--model", m_id]
        cmd += ["--mode", "plan" if mode == "readonly" else "accept-edits", prompt]

    else:
        manifest = providers.get_provider(agent_id)
        if manifest and (manifest.get("invoke") or {}).get("adapter") == "declarative":
            cmd, decl_env = providers.build_declarative_command(
                manifest,
                base_cmd,
                prompt,
                cwd=cwd,
                mode=mode,
                allow_read_tools=allow_read_tools,
                model_id=m_id,
                effort=m_eff,
            )
            extra_env = {**extra_env, **decl_env}
        else:
            raise ValueError(f"不支持的 Agent ID: {agent_id}")

    preview = " ".join(shlex.quote(tok[:60] + "…" if len(tok) > 120 else tok) for tok in cmd)
    return cmd, extra_env, preview


_build_command = build_command


# ---------------------------------------------------------------------------
# Streaming NDJSON Extraction & Accumulation
# ---------------------------------------------------------------------------

def _text_from_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") in ("text", "output_text", None):
                t = item.get("text")
                if isinstance(t, str):
                    parts.append(t)
        return "".join(parts)
    if isinstance(content, dict) and isinstance(content.get("text"), str):
        return content["text"]
    return ""


def _parse_stream_event(agent_id: str, line: str) -> Tuple[str, str]:
    """Returns (kind, text) where kind in {'delta', 'snapshot', 'raw', 'ignore'}."""
    clean = strip_ansi(line or "").strip()
    if not clean:
        return "ignore", ""
    if not clean.startswith("{"):
        return "raw", clean

    try:
        ev = json.loads(clean)
    except Exception:
        return "raw", clean
    if not isinstance(ev, dict):
        return "ignore", ""

    etype = str(ev.get("type") or ev.get("event") or "").lower()

    # Anthropic / CodeBuddy / Qoder partial streaming deltas
    if etype == "stream_event":
        inner = ev.get("event")
        if isinstance(inner, dict):
            delta = inner.get("delta")
            if isinstance(delta, dict) and delta.get("type") == "text_delta" and isinstance(delta.get("text"), str):
                return "delta", delta["text"]
        return "ignore", ""
    if etype == "content_block_delta":
        delta = ev.get("delta")
        if isinstance(delta, dict) and isinstance(delta.get("text"), str):
            if delta.get("type") in ("text_delta", None):
                return "delta", delta["text"]
        return "ignore", ""
    if etype in ("text_delta", "output_text_delta", "message_delta", "response.output_text.delta"):
        txt = ev.get("delta") if isinstance(ev.get("delta"), str) else ev.get("text")
        if isinstance(txt, str) and txt:
            return "delta", txt
        return "ignore", ""

    # Final result snapshots
    if etype == "result":
        res = ev.get("result")
        if isinstance(res, str) and res.strip():
            return "snapshot", res
        txt = _text_from_content(ev.get("message") or ev.get("content") or ev.get("text"))
        return ("snapshot", txt) if txt.strip() else ("ignore", "")

    # Assistant message events (CodeBuddy / Qoder / MiniMax)
    if etype == "assistant":
        msg = ev.get("message")
        txt = _text_from_content(msg.get("content") if isinstance(msg, dict) else ev.get("content"))
        return ("snapshot", txt) if txt.strip() else ("ignore", "")

    # Codex exec --json events
    if etype in ("item.completed", "item.updated"):
        item = ev.get("item")
        if isinstance(item, dict) and item.get("type") in ("agent_message", "message"):
            txt = item.get("text") or _text_from_content(item.get("content"))
            if isinstance(txt, str) and txt.strip():
                return "snapshot", txt
        return "ignore", ""

    # Generic message/text events (mcode / qoder variants)
    if etype in ("text", "message", "final", "turn.completed"):
        if etype == "turn.completed":
            return "ignore", ""
        txt = ev.get("text") or _text_from_content(ev.get("content") or (ev.get("message") or {}).get("content") if isinstance(ev.get("message"), dict) else ev.get("message"))
        if isinstance(txt, str) and txt:
            return ("delta", txt) if etype == "text" else ("snapshot", txt)

    if agent_id == "minimax" and isinstance(ev.get("delta"), str):
        return "delta", ev["delta"]

    return "ignore", ""


def extract_stream_text(agent_id: str, line: str) -> str:
    """Extracts human-readable text from a single NDJSON or plain-text stdout line."""
    kind, text = _parse_stream_event(agent_id, line)
    return "" if kind == "ignore" else text


class _StreamAccumulator:
    def __init__(self, agent_id: str, stream_format: str = "stream-json") -> None:
        self.agent_id = agent_id
        self.stream_format = (stream_format or "stream-json").strip().lower()
        self.deltas: List[str] = []
        self.raw_lines: List[str] = []
        self.snapshot: str = ""

    def feed(self, line: str) -> bool:
        if self.stream_format == "text":
            clean = strip_ansi(line or "").strip()
            if not clean:
                return False
            self.raw_lines.append(clean)
            return True
        kind, text = _parse_stream_event(self.agent_id, line)
        if kind == "ignore":
            return False
        if kind == "delta":
            self.deltas.append(text)
            return True
        if kind == "snapshot":
            self.snapshot = text
            return True
        self.raw_lines.append(text)
        return True

    def text(self) -> str:
        if self.snapshot.strip():
            return strip_ansi(self.snapshot).strip()
        if self.deltas:
            return strip_ansi("".join(self.deltas)).strip()
        return strip_ansi("\n".join(self.raw_lines)).strip()


def _safe_kill_process(proc: subprocess.Popen) -> Tuple[str, str]:
    """SIGTERM -> 1.5s wait -> SIGKILL -> bounded drain (never hangs)."""
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    try:
        proc.wait(timeout=1.5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    try:
        out, err = proc.communicate(timeout=3.0)
        return (out.decode("utf-8", errors="replace") if isinstance(out, bytes) else (out or ""),
                err.decode("utf-8", errors="replace") if isinstance(err, bytes) else (err or ""))
    except Exception:
        return "", ""


def run_agent(
    agent_id: str,
    prompt: str,
    *,
    cwd: Optional[str] = None,
    mode: str = "readonly",
    allow_read_tools: bool = False,
    model: Optional[str] = None,
    effort: Optional[str] = None,
    advisor: Optional[str] = None,
    idle_timeout_sec: Optional[int] = None,
    max_timeout_sec: Optional[int] = None,
    timeout_sec: Optional[int] = None,
    timeout_policy: Optional[TimeoutPolicy] = None,
    timeout_preset: str = "auto",
    on_progress: Optional[Callable[[str], None]] = None,
    on_heartbeat: Optional[Callable[[], None]] = None,
    on_phase: Optional[Callable[[Dict[str, Any]], None]] = None,
    run_id: Optional[str] = None,
    record_cooldown: bool = True,
    long_run: bool = False,
) -> AgentExecutionResult:
    if mode == "write":
        if not cwd or not str(cwd).strip():
            return AgentExecutionResult(
                agent_id=agent_id, ok=False, exit_code=-2, output_text="",
                error_text="写入模式需要有效的本地项目目录，禁止回退到 HOME 或默认目录",
                duration_ms=0, command_preview="",
            )
        work_dir = str(Path(cwd).expanduser().resolve())
        if not os.path.isdir(work_dir):
            return AgentExecutionResult(
                agent_id=agent_id, ok=False, exit_code=-2, output_text="",
                error_text=f"写入目标目录不存在：{work_dir}",
                duration_ms=0, command_preview="",
            )
    else:
        work_dir = str(Path(cwd).expanduser().resolve()) if cwd else str(Path.cwd())
        if not os.path.isdir(work_dir):
            work_dir = str(Path.cwd())

    if run_id and is_cancelled(run_id):
        return AgentExecutionResult(
            agent_id=agent_id, ok=False, exit_code=-1, output_text="",
            error_text="任务已取消", duration_ms=0, command_preview="",
        )

    canonical_spec = normalize_model_spec(agent_id, model or "", effort=effort, advisor=advisor)
    _, parsed_eff, _ = parse_model_spec(agent_id, canonical_spec or "")
    eff_for_policy = (effort or parsed_eff or "").strip().lower()
    exp_max = timeout_sec if timeout_sec is not None else max_timeout_sec
    policy = timeout_policy or compute_timeout_policy(
        agent_id,
        effort=eff_for_policy,
        mode=mode,
        allow_read_tools=allow_read_tools,
        prompt_chars=len(prompt or ""),
        execution_profile=("long" if long_run else "standard"),
        timeout_preset=timeout_preset,
        explicit_idle_sec=idle_timeout_sec,
        explicit_max_sec=exp_max,
    )

    codex_tmp = None
    zcode_tmp = None
    if agent_id == "codex":
        fd, codex_tmp = tempfile.mkstemp(prefix="agenthub_codex_", suffix=".txt")
        os.close(fd)
    elif agent_id == "zcode" and canonical_spec:
        zcode_tmp = _make_zcode_provider_config(canonical_spec)

    manifest = providers.get_provider(agent_id)
    inv_cfg = (manifest or {}).get("invoke") or {}
    acp_cfg = (manifest or {}).get("acp") if isinstance((manifest or {}).get("acp"), dict) else None
    adapter_kind = str(inv_cfg.get("adapter") or "declarative")
    if acp_cfg and acp_cfg.get("protocol") == "acp-v1" and adapter_kind in ("acp", "declarative"):
        located = locate_cli(agent_id)
        if located:
            base_cmd, loc_env, _ = located
            env_allow: Dict[str, str] = dict(loc_env or {})
            for env_key in inv_cfg.get("env_allowlist") or []:
                ek = str(env_key).strip()
                if ek and ek in os.environ:
                    env_allow[ek] = os.environ[ek]
            from .acp_client import run_acp_agent
            from .logging_util import redact_log_text

            acp_res, acp_unsupported = run_acp_agent(
                agent_id,
                prompt,
                base_cmd=base_cmd,
                acp_cfg=acp_cfg,
                work_dir=work_dir,
                mode=mode,
                env=build_env(env_allow, minimal=True),
                timeout_policy=policy,
                run_id=run_id,
                on_progress=on_progress,
                on_heartbeat=on_heartbeat,
                on_phase=on_phase,
                is_cancelled_fn=is_cancelled,
                register_proc_fn=_register_proc,
                unregister_proc_fn=_unregister_proc,
                safe_kill_fn=_safe_kill_process,
                result_cls=AgentExecutionResult,
                strip_ansi_fn=strip_ansi,
                redact_fn=redact_log_text,
            )
            if not acp_unsupported or not (adapter_kind == "declarative" and bool(acp_cfg.get("fallback_to_cli", False))):
                if acp_res.ok and record_cooldown:
                    clear_cooldown(agent_id)
                return acp_res

    stream_fmt = str(inv_cfg.get("stream_format") or "stream-json")
    started = time.monotonic()
    preview = ""
    acc = _StreamAccumulator(agent_id, stream_format=stream_fmt)
    stderr_chunks: List[str] = []
    extensions_used = 0
    current_phase = "thinking"

    try:
        is_declarative = bool(manifest and (manifest.get("invoke") or {}).get("adapter") == "declarative")
        stdin_text: Optional[str] = None
        if is_declarative and manifest:
            pmode = str((manifest.get("invoke") or {}).get("prompt_mode") or "arg")
            if pmode == "stdin":
                stdin_text = prompt

        cmd, extra_env, preview = build_command(
            agent_id,
            prompt,
            cwd=work_dir,
            mode=mode,
            allow_read_tools=allow_read_tools,
            model=canonical_spec or model,
            timeout_sec=policy.hard_wall_timeout_sec,
            codex_out_file=codex_tmp,
            long_run=long_run,
            max_readonly_turns=policy.max_readonly_turns,
        )
        if zcode_tmp:
            extra_env = dict(extra_env or {})
            extra_env["ZCODE_PERSONAL_PROVIDER_CONFIG_FILE"] = zcode_tmp

        proc = subprocess.Popen(
            cmd,
            cwd=work_dir,
            stdin=(subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            env=build_env(extra_env, minimal=is_declarative),
            start_new_session=True,
        )
        if stdin_text is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_text.encode("utf-8"))
                proc.stdin.flush()
            except BrokenPipeError:
                pass
            finally:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
        if run_id:
            _register_proc(run_id, proc)

        sel = selectors.DefaultSelector()
        decoders = {
            "out": codecs.getincrementaldecoder("utf-8")("replace"),
            "err": codecs.getincrementaldecoder("utf-8")("replace"),
        }
        stdout_buf = ""
        last_io_at = started
        last_output_at = 0.0
        has_stdout_text = False
        effective_wall = float(policy.soft_wall_timeout_sec)
        liveness = ProcessLivenessTracker(min_interval_sec=15.0, cpu_delta_threshold=0.15)
        last_probe: Dict[str, Any] = {"alive": True, "active": False, "child_count": 0, "cpu_delta": 0.0}
        last_heartbeat = started
        last_phase_emit = -10.0
        last_phase_key = ""
        last_progress_emit = -10.0
        last_progress_len = 0
        timed_out = False
        timeout_kind: Optional[str] = None

        assert proc.stdout is not None and proc.stderr is not None
        os.set_blocking(proc.stdout.fileno(), False)
        os.set_blocking(proc.stderr.fileno(), False)
        sel.register(proc.stdout, selectors.EVENT_READ, data="out")
        sel.register(proc.stderr, selectors.EVENT_READ, data="err")

        def _compute_phase(now_m: float) -> Tuple[str, str]:
            if extensions_used > 0:
                return "extended", f"活跃续期中 (×{extensions_used})"
            if has_stdout_text and (now_m - last_output_at) <= 20.0:
                return "streaming", "流式输出中"
            if has_stdout_text and last_probe.get("active"):
                return "tool_running", "工具检索/处理中（子进程活跃）"
            if not has_stdout_text and last_probe.get("active"):
                return "thinking_active", "深度思考中（子进程活跃）"
            if not has_stdout_text:
                return "thinking", "深度思考/等待首字"
            return "waiting", "等待后续输出"

        def _emit_phase(now_m: float, force_emit: bool = False) -> None:
            nonlocal current_phase, last_phase_emit, last_phase_key
            phase_code, phase_label = _compute_phase(now_m)
            current_phase = phase_code
            if on_phase is None:
                return
            key = f"{phase_code}:{extensions_used}:{int(effective_wall)}"
            if not force_emit and key == last_phase_key and (now_m - last_phase_emit) < 10.0:
                return
            last_phase_key = key
            last_phase_emit = now_m
            meta = {
                "phase": phase_code,
                "label": phase_label,
                "extensions_used": extensions_used,
                "effective_wall_sec": int(round(effective_wall)),
                "soft_wall_sec": policy.soft_wall_timeout_sec,
                "hard_wall_sec": policy.hard_wall_timeout_sec,
                "first_byte_sec": policy.first_byte_timeout_sec,
                "idle_sec": policy.idle_timeout_sec,
                "child_count": int(last_probe.get("child_count") or 0),
                "proc_active": bool(last_probe.get("active")),
                "has_output": has_stdout_text,
                "policy_summary": policy.summary,
                "elapsed_sec": int(max(0, round(now_m - started))),
            }
            try:
                on_phase(meta)
            except Exception:
                pass

        def _maybe_emit_progress(force_emit: bool = False) -> None:
            nonlocal last_progress_emit, last_progress_len
            if on_progress is None:
                return
            now_m = time.monotonic()
            txt = acc.text()
            if not txt:
                return
            if not force_emit and (now_m - last_progress_emit) < 1.5 and len(txt) == last_progress_len:
                return
            if force_emit or (now_m - last_progress_emit) >= 1.5:
                if len(txt) != last_progress_len or force_emit:
                    last_progress_emit = now_m
                    last_progress_len = len(txt)
                    try:
                        on_progress(txt)
                    except Exception:
                        pass

        _emit_phase(started, force_emit=True)

        try:
            while sel.get_map():
                now_m = time.monotonic()
                silence = now_m - last_io_at

                if silence >= 20.0:
                    last_probe = liveness.check(proc.pid)

                if on_heartbeat is not None and (now_m - last_heartbeat) >= 10.0:
                    last_heartbeat = now_m
                    try:
                        on_heartbeat()
                    except Exception:
                        pass
                _emit_phase(now_m, force_emit=False)

                if run_id and is_cancelled(run_id):
                    _safe_kill_process(proc)
                    break

                # Wall-clock check with active-output / live-process soft auto-extension
                if (now_m - started) > effective_wall:
                    can_extend = (
                        effective_wall < float(policy.hard_wall_timeout_sec)
                        and policy.extend_step_sec > 0
                        and (silence <= float(policy.active_window_sec) or bool(last_probe.get("active")))
                    )
                    if can_extend:
                        effective_wall = min(
                            float(policy.hard_wall_timeout_sec),
                            effective_wall + float(policy.extend_step_sec),
                        )
                        extensions_used += 1
                        _emit_phase(now_m, force_emit=True)
                    else:
                        timed_out, timeout_kind = True, "wall"
                        tail_out, tail_err = _safe_kill_process(proc)
                        if tail_out:
                            stdout_buf += tail_out
                        if tail_err:
                            stderr_chunks.append(tail_err)
                        break

                # Two-phase idle timeout (first-byte vs post-output) with process-tree liveness grace
                base_idle = float(policy.first_byte_timeout_sec if not has_stdout_text else policy.idle_timeout_sec)
                if silence > base_idle:
                    grace_cap = min(float(policy.hard_wall_timeout_sec), base_idle * 2.0)
                    if bool(last_probe.get("active")) and silence <= grace_cap:
                        pass
                    else:
                        timed_out, timeout_kind = True, "idle"
                        tail_out, tail_err = _safe_kill_process(proc)
                        if tail_out:
                            stdout_buf += tail_out
                        if tail_err:
                            stderr_chunks.append(tail_err)
                        break

                events = sel.select(timeout=0.5)
                for key, _ in events:
                    stream_name = key.data
                    fd = key.fileobj.fileno()
                    try:
                        chunk = os.read(fd, 8192)
                    except BlockingIOError:
                        continue
                    except OSError:
                        sel.unregister(key.fileobj)
                        continue
                    if not chunk:
                        sel.unregister(key.fileobj)
                        continue
                    last_io_at = time.monotonic()
                    decoded = decoders[stream_name].decode(chunk, final=False)
                    if stream_name == "out":
                        stdout_buf += decoded
                        while "\n" in stdout_buf:
                            ln, stdout_buf = stdout_buf.split("\n", 1)
                            acc.feed(ln)
                        if acc.text():
                            has_stdout_text = True
                            last_output_at = last_io_at
                        _maybe_emit_progress(False)
                    else:
                        stderr_chunks.append(decoded)

            # Flush remaining buffers
            stdout_buf += decoders["out"].decode(b"", final=True)
            stderr_chunks.append(decoders["err"].decode(b"", final=True))
            if stdout_buf.strip():
                for ln in stdout_buf.splitlines():
                    acc.feed(ln)
        finally:
            sel.close()
            if proc.poll() is None and not timed_out:
                _safe_kill_process(proc)
            if run_id:
                _unregister_proc(run_id, proc)

        elapsed = int((time.monotonic() - started) * 1000)
        rc = proc.returncode if proc.returncode is not None else -9
        clean_out = acc.text()
        clean_err = strip_ansi("".join(stderr_chunks)).strip()

        if agent_id == "codex" and codex_tmp and os.path.isfile(codex_tmp):
            file_msg = Path(codex_tmp).read_text(encoding="utf-8", errors="replace").strip()
            if file_msg:
                clean_out = strip_ansi(file_msg).strip()

        _maybe_emit_progress(True)

        if run_id and is_cancelled(run_id):
            return AgentExecutionResult(
                agent_id=agent_id, ok=False, exit_code=rc, output_text=clean_out,
                error_text="任务已取消", duration_ms=elapsed, command_preview=preview,
                extensions_used=extensions_used, timeout_policy_summary=policy.summary,
                last_phase="cancelled",
            )

        if timed_out:
            stripped_len = len(clean_out.strip())
            if stripped_len >= PARTIAL_MIN_CHARS:
                ext_note = f"，期间已自动续期 {extensions_used} 次" if extensions_used > 0 else ""
                err_detail = f"已达时长上限（{int(elapsed / 1000)}s{ext_note}），已保留 {stripped_len} 字部分结果"
                return AgentExecutionResult(
                    agent_id=agent_id, ok=False, exit_code=-9,
                    output_text=clean_out[:16000], error_text=err_detail,
                    duration_ms=elapsed, command_preview=preview,
                    timed_out=True, timeout_kind=timeout_kind,
                    partial_preserved=True, extensions_used=extensions_used,
                    timeout_policy_summary=policy.summary, last_phase="partial",
                )
            eff_limit = policy.first_byte_timeout_sec if not has_stdout_text else policy.idle_timeout_sec
            if timeout_kind == "idle":
                phase_hint = "等待首字超时" if not has_stdout_text else "输出中断空闲超时"
                label = f"{phase_hint}（超过 {eff_limit}s 无输出；策略：{policy.summary}）"
            else:
                ext_note = f"，已自动续期 {extensions_used} 次" if extensions_used > 0 else ""
                label = f"总时长硬顶超时（超过 {int(round(effective_wall))}s{ext_note}；策略：{policy.summary}）"
            err_detail = label
            if clean_err:
                err_detail += f"；stderr: {clean_err[-400:]}"
            return AgentExecutionResult(
                agent_id=agent_id, ok=False, exit_code=-9,
                output_text=clean_out[:8000], error_text=err_detail,
                duration_ms=elapsed, command_preview=preview,
                timed_out=True, timeout_kind=timeout_kind,
                partial_preserved=False, extensions_used=extensions_used,
                timeout_policy_summary=policy.summary, last_phase=current_phase,
            )

        if rc == 0 and clean_out:
            if record_cooldown:
                clear_cooldown(agent_id)
            return AgentExecutionResult(
                agent_id=agent_id, ok=True, exit_code=0,
                output_text=clean_out, error_text="",
                duration_ms=elapsed, command_preview=preview,
                extensions_used=extensions_used, timeout_policy_summary=policy.summary,
                last_phase="done",
            )

        # Safe rate-limit detection: ONLY on rc != 0 and NOT timed_out.
        # Scan clean_err first; only scan clean_out if clean_err is empty and clean_out <= 600 chars.
        rate_limited = False
        until_iso: Optional[str] = None
        rl_reason = ""
        if rc != 0 and not timed_out:
            scan_target = clean_err if clean_err else (clean_out if len(clean_out) <= 600 else "")
            if scan_target:
                rate_limited, until_iso, rl_reason = _detect_rate_limit(scan_target)
                if rate_limited and record_cooldown and until_iso:
                    set_cooldown(agent_id, until_iso, rl_reason)

        err_msg = clean_err or (clean_out if rc != 0 else "") or f"进程退出码 {rc}"
        if agent_id == "zcode" and "Select a model before sending a message" in err_msg:
            err_msg = _ZCODE_NEEDS_LOGIN

        return AgentExecutionResult(
            agent_id=agent_id, ok=False, exit_code=rc,
            output_text=clean_out if rc == 0 else "",
            error_text=err_msg[:2000], duration_ms=elapsed, command_preview=preview,
            rate_limited=rate_limited, cooldown_until=until_iso, cooldown_reason=rl_reason,
            extensions_used=extensions_used, timeout_policy_summary=policy.summary,
            last_phase="failed",
        )
    except Exception as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        return AgentExecutionResult(
            agent_id=agent_id, ok=False, exit_code=-1,
            output_text=acc.text(), error_text=str(exc),
            duration_ms=elapsed, command_preview=preview,
            extensions_used=extensions_used, timeout_policy_summary=policy.summary,
            last_phase="failed",
        )
    finally:
        for tmp_path in (codex_tmp, zcode_tmp):
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass


def apply_agent_persona(
    prompt: str,
    agent_id: str,
    budgets: Dict[str, Dict[str, Any]],
    role_label: str = "",
) -> str:
    """Prepends per-member Markdown guidance/system prompt when configured in budgets."""
    b = (budgets or {}).get(agent_id) or {}
    sp = str(b.get("system_prompt") or "").strip()
    if not sp:
        return prompt
    role_txt = str(role_label or b.get("role_hint") or "").strip()
    role_line = f"角色定位：{role_txt}\n\n" if role_txt else ""
    return (
        "【Agent Hub 成员角色与专属指导（请严格遵循）】\n"
        f"{role_line}"
        f"{sp}\n\n"
        "---\n\n"
        f"{prompt}"
    )
