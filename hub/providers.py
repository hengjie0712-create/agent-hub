"""Declarative provider registry (schema_version: 1 & 2), validator, command builder, and usage scanner."""

from __future__ import annotations

import glob
import json
import os
import re
import site
import sys
import sysconfig
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_VERSION = 2
SUPPORTED_SCHEMA_VERSIONS = (1, 2)
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_VALID_QUOTA_TYPES = {"none", "plan", "official"}
_VALID_ADAPTERS = {"builtin", "declarative", "acp"}
_VALID_TRANSPORTS = {"cli", "acp-stdio"}
_VALID_MODES = {"readonly", "write", "worktree"}
_ALLOWED_TEMPLATE_VARS = {"prompt", "cwd", "model", "effort"}
_TEMPLATE_VAR_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")
_VALID_PROMPT_MODES = {"arg", "template", "stdin", "after_double_dash", "none"}

_LOCK = threading.Lock()
_CACHE_KEY: Tuple[str, ...] = ()
_REGISTRY: Dict[str, Dict[str, Any]] = {}
_ORDER: List[str] = []


def _data_dir() -> Path:
    override = os.environ.get("AGENTHUB_DATA_DIR")
    return Path(override).expanduser() if override else (Path.home() / ".agenthub")


def _dir_has_manifests(directory: Path) -> bool:
    if not directory.is_dir():
        return False
    for f in directory.glob("*.json"):
        if f.name != "registry.json":
            return True
    return False


def provider_dirs() -> List[Path]:
    """Returns built-in and user drop-in provider directories in override order."""
    repo_root = Path(__file__).resolve().parent.parent
    data_dir = Path(sysconfig.get_paths().get("data") or sys.prefix) / "share" / "agenthub" / "providers"
    user_base_dir = Path(getattr(site, "USER_BASE", "") or sys.prefix) / "share" / "agenthub" / "providers"
    candidates = [
        repo_root / "providers",
        Path(__file__).resolve().parent / "providers_data",
        data_dir,
        user_base_dir,
        Path(sys.prefix) / "share" / "agenthub" / "providers",
    ]
    builtin: Optional[Path] = None
    seen = set()
    for c in candidates:
        key = str(c)
        if key in seen:
            continue
        seen.add(key)
        if _dir_has_manifests(c):
            builtin = c
            break
    if builtin is None:
        builtin = repo_root / "providers"
    user_dir = _data_dir() / "providers"
    return [builtin, user_dir]


def get_provider_capabilities(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """Normalizes v1 and v2 provider manifests into a conservative capability summary."""
    inv = manifest.get("invoke") if isinstance(manifest.get("invoke"), dict) else {}
    probe = manifest.get("probe") if isinstance(manifest.get("probe"), dict) else {}
    adapter = str(inv.get("adapter") or "declarative")
    acp_cfg = manifest.get("acp") if isinstance(manifest.get("acp"), dict) else {}
    raw_caps = manifest.get("capabilities") if isinstance(manifest.get("capabilities"), dict) else {}
    probe_caps_raw = probe.get("capabilities")
    probe_caps = set(probe_caps_raw) if isinstance(probe_caps_raw, list) else set()

    acp_enabled = bool(
        (adapter == "acp" or (adapter == "declarative" and acp_cfg))
        and acp_cfg.get("protocol") == "acp-v1"
        and isinstance(acp_cfg.get("command_args"), list)
        and len(acp_cfg.get("command_args") or []) > 0
    )
    default_transport = "acp-stdio" if acp_enabled else "cli"
    transport = str(raw_caps.get("transport") or default_transport)
    if transport not in _VALID_TRANSPORTS:
        transport = default_transport

    raw_modes = raw_caps.get("modes")
    if isinstance(raw_modes, list) and raw_modes:
        modes = [str(m) for m in raw_modes if str(m) in _VALID_MODES]
    elif adapter in ("builtin", "acp") or bool(inv.get("write_args")):
        modes = ["readonly", "write", "worktree"]
    else:
        modes = ["readonly"]

    stream_fmt = str(inv.get("stream_format") or "")
    return {
        "schema_version": int(manifest["schema_version"]) if type(manifest.get("schema_version")) is int else 1,
        "adapter": adapter,
        "transport": transport,
        "modes": modes or ["readonly"],
        "supports_streaming": bool(raw_caps.get("supports_streaming", acp_enabled or ("stream" in probe_caps) or stream_fmt in ("stream-json", "codex-json"))),
        "supports_cancel": bool(raw_caps.get("supports_cancel", True)),
        "supports_session_resume": bool(raw_caps.get("supports_session_resume", acp_enabled)),
        "supports_tool_control": bool(raw_caps.get("supports_tool_control", acp_enabled or bool(inv.get("readonly_tools_args")))),
        "acp_enabled": acp_enabled,
    }


def validate_manifest(data: Any, path: Optional[Path] = None) -> List[str]:
    """Validates a schema_version=1 or 2 provider manifest. Empty list means valid."""
    errors: List[str] = []
    prefix = f"{path.name}: " if path else ""
    if not isinstance(data, dict):
        return [f"{prefix}manifest must be a JSON object"]

    sv = data.get("schema_version")
    if type(sv) is not int or sv not in SUPPORTED_SCHEMA_VERSIONS:
        errors.append(f"{prefix}schema_version must be an integer in {list(SUPPORTED_SCHEMA_VERSIONS)}")

    raw_id = data.get("id")
    pid = raw_id.strip() if isinstance(raw_id, str) else ""
    if not pid or not _ID_RE.match(pid):
        errors.append(f"{prefix}invalid id {raw_id!r} (expected string matching ^[a-z0-9][a-z0-9_-]{{0,31}}$)")

    for key in ("name", "short"):
        if not isinstance(data.get(key), str) or not str(data.get(key)).strip():
            errors.append(f"{prefix}missing non-empty string field '{key}'")

    discovery = data.get("discovery")
    if not isinstance(discovery, dict):
        errors.append(f"{prefix}missing object field 'discovery'")
    else:
        binary = discovery.get("binary")
        if binary is not None and not isinstance(binary, str):
            errors.append(f"{prefix}discovery.binary must be a string or null")
        fps = discovery.get("fallback_paths", [])
        if not isinstance(fps, list) or not all(isinstance(x, str) for x in fps):
            errors.append(f"{prefix}discovery.fallback_paths must be a list of strings")

    probe = data.get("probe")
    if probe is not None and not isinstance(probe, dict):
        errors.append(f"{prefix}probe must be an object")

    quota = data.get("quota")
    if not isinstance(quota, dict):
        errors.append(f"{prefix}missing object field 'quota'")
    else:
        qtype = str(quota.get("type") or "")
        if qtype not in _VALID_QUOTA_TYPES:
            errors.append(f"{prefix}quota.type {qtype!r} not in {sorted(_VALID_QUOTA_TYPES)}")
        presets = quota.get("presets", [])
        if not isinstance(presets, list):
            errors.append(f"{prefix}quota.presets must be a list")
        else:
            seen_ids = set()
            for idx, p in enumerate(presets):
                if not isinstance(p, dict):
                    errors.append(f"{prefix}quota.presets[{idx}] must be an object")
                    continue
                prid = str(p.get("id") or "").strip()
                if not prid or prid in seen_ids:
                    errors.append(f"{prefix}quota.presets[{idx}] has missing or duplicate id {prid!r}")
                seen_ids.add(prid)
                if p.get("unit") not in ("tokens", "credits"):
                    errors.append(f"{prefix}quota.presets[{idx}].unit must be 'tokens' or 'credits'")
                if p.get("period") not in ("day", "week", "month"):
                    errors.append(f"{prefix}quota.presets[{idx}].period must be 'day', 'week', or 'month'")
                lim = p.get("limit")
                if not isinstance(lim, (int, float)) or lim <= 0:
                    errors.append(f"{prefix}quota.presets[{idx}].limit must be > 0")
                if "five_hour_limit" in p and p["five_hour_limit"] is not None:
                    fhl = p["five_hour_limit"]
                    if not isinstance(fhl, (int, float)) or fhl <= 0:
                        errors.append(f"{prefix}quota.presets[{idx}].five_hour_limit must be > 0")
                if "five_hour_calls" in p and p["five_hour_calls"] is not None:
                    fhc = p["five_hour_calls"]
                    if not isinstance(fhc, (int, float)) or fhc <= 0:
                        errors.append(f"{prefix}quota.presets[{idx}].five_hour_calls must be > 0")
                if "windows" in p and p["windows"] is not None:
                    wins = p["windows"]
                    if not isinstance(wins, list):
                        errors.append(f"{prefix}quota.presets[{idx}].windows must be a list")
                    else:
                        valid_win_periods = ("fiveHour", "day", "week", "month", "calendarMonth")
                        for widx, win in enumerate(wins):
                            if not isinstance(win, dict):
                                errors.append(f"{prefix}quota.presets[{idx}].windows[{widx}] must be an object")
                                continue
                            if win.get("period") not in valid_win_periods:
                                errors.append(f"{prefix}quota.presets[{idx}].windows[{widx}].period must be one of {valid_win_periods}")
                            wlim = win.get("limit")
                            if not isinstance(wlim, (int, float)) or wlim <= 0:
                                errors.append(f"{prefix}quota.presets[{idx}].windows[{widx}].limit must be > 0")

    usage = data.get("usage")
    if usage is not None and not isinstance(usage, dict):
        errors.append(f"{prefix}usage must be an object")

    models = data.get("models")
    if models is not None and not isinstance(models, dict):
        errors.append(f"{prefix}models must be an object")
    elif isinstance(models, dict):
        opts = models.get("options", [])
        if not isinstance(opts, list):
            errors.append(f"{prefix}models.options must be a list")

    invoke = data.get("invoke")
    if not isinstance(invoke, dict):
        errors.append(f"{prefix}missing object field 'invoke'")
    else:
        adapter = str(invoke.get("adapter") or "")
        if adapter not in _VALID_ADAPTERS:
            errors.append(f"{prefix}invoke.adapter {adapter!r} not in {sorted(_VALID_ADAPTERS)}")
        base_args = invoke.get("base_args", [])
        if not isinstance(base_args, list) or not all(isinstance(x, str) for x in base_args):
            errors.append(f"{prefix}invoke.base_args must be a list of strings")
        else:
            for tok in base_args:
                for m in _TEMPLATE_VAR_RE.finditer(tok):
                    vname = m.group(1)
                    if vname not in _ALLOWED_TEMPLATE_VARS:
                        errors.append(f"{prefix}invoke.base_args contains unknown placeholder '{{{vname}}}'")
        pmode = str(invoke.get("prompt_mode") or "arg")
        if pmode not in _VALID_PROMPT_MODES and not pmode.startswith("flag:"):
            errors.append(f"{prefix}invoke.prompt_mode {pmode!r} is invalid")

    caps = data.get("capabilities")
    if caps is not None:
        if not isinstance(caps, dict):
            errors.append(f"{prefix}capabilities must be an object")
        else:
            modes = caps.get("modes")
            if modes is not None:
                if not isinstance(modes, list) or not all(isinstance(m, str) and m in _VALID_MODES for m in modes):
                    errors.append(f"{prefix}capabilities.modes must be a list subset of {sorted(_VALID_MODES)}")
            transport = caps.get("transport")
            if transport is not None and transport not in _VALID_TRANSPORTS:
                errors.append(f"{prefix}capabilities.transport {transport!r} not in {sorted(_VALID_TRANSPORTS)}")
            for bkey in ("supports_streaming", "supports_cancel", "supports_session_resume", "supports_tool_control"):
                if bkey in caps and not isinstance(caps[bkey], bool):
                    errors.append(f"{prefix}capabilities.{bkey} must be a boolean")

    acp = data.get("acp")
    adapter_name = str((invoke or {}).get("adapter") or "") if isinstance(invoke, dict) else ""
    if adapter_name == "acp" and not isinstance(acp, dict):
        errors.append(f"{prefix}invoke.adapter='acp' requires an 'acp' configuration object")
    if acp is not None:
        if not isinstance(acp, dict):
            errors.append(f"{prefix}acp must be an object")
        else:
            if acp.get("protocol") != "acp-v1":
                errors.append(f"{prefix}acp.protocol must be 'acp-v1'")
            cargs = acp.get("command_args")
            if not isinstance(cargs, list) or not cargs or not all(isinstance(x, str) and x for x in cargs):
                errors.append(f"{prefix}acp.command_args must be a non-empty list of strings")
            if acp.get("transport") not in (None, "stdio-jsonrpc"):
                errors.append(f"{prefix}acp.transport must be 'stdio-jsonrpc'")
            if "fallback_to_cli" in acp and not isinstance(acp["fallback_to_cli"], bool):
                errors.append(f"{prefix}acp.fallback_to_cli must be a boolean")
            if "init_timeout_sec" in acp:
                itv = acp["init_timeout_sec"]
                if not isinstance(itv, (int, float)) or isinstance(itv, bool) or itv <= 0:
                    errors.append(f"{prefix}acp.init_timeout_sec must be > 0")

    return errors


def _manifest_sig() -> Tuple[str, ...]:
    parts: List[str] = []
    for d in provider_dirs():
        parts.append(str(d))
        if not d.is_dir():
            parts.append("missing")
            continue
        for f in sorted(d.glob("*.json")):
            if f.name == "registry.json":
                continue
            try:
                st = os.stat(f)
                parts.append(f"{f.name}:{st.st_mtime_ns}:{st.st_size}")
            except OSError:
                continue
    return tuple(parts)


def load_registry(force: bool = False) -> Dict[str, Dict[str, Any]]:
    """Loads all valid built-in + user drop-in provider manifests (sorted by order, id)."""
    global _CACHE_KEY, _REGISTRY, _ORDER
    sig = _manifest_sig()
    with _LOCK:
        if not force and _REGISTRY and sig == _CACHE_KEY:
            return {k: v for k, v in _REGISTRY.items()}

    loaded: Dict[str, Dict[str, Any]] = {}
    for directory in provider_dirs():
        if not directory.is_dir():
            continue
        for mf in sorted(directory.glob("*.json")):
            if mf.name == "registry.json":
                continue
            try:
                raw = json.loads(mf.read_text(encoding="utf-8"))
            except Exception:
                continue
            if validate_manifest(raw, mf):
                continue
            pid = str(raw["id"]).strip()
            is_user = directory == (_data_dir() / "providers")
            if is_user and pid in loaded and not loaded[pid].get("_is_user"):
                allow_override = (
                    os.environ.get("AGENTHUB_ALLOW_BUILTIN_OVERRIDE") == "1"
                    or bool(raw.get("override_builtin"))
                )
                if not allow_override:
                    continue
            entry = dict(raw)
            entry["_source_path"] = str(mf)
            entry["_is_user"] = is_user
            loaded[pid] = entry

    order = sorted(
        loaded.keys(),
        key=lambda pid: (int(loaded[pid].get("order", 999)), pid),
    )
    ordered_map = {pid: loaded[pid] for pid in order}
    with _LOCK:
        _CACHE_KEY = sig
        _REGISTRY = ordered_map
        _ORDER = order
    return {k: v for k, v in ordered_map.items()}


def reload_registry() -> Dict[str, Dict[str, Any]]:
    return load_registry(force=True)


def get_provider_order(force: bool = False) -> List[str]:
    load_registry(force=force)
    with _LOCK:
        return list(_ORDER)


def get_provider(agent_id: str) -> Optional[Dict[str, Any]]:
    reg = load_registry(force=False)
    return reg.get(str(agent_id or "").strip())


def build_agent_meta(manifest: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "name": str(manifest.get("name") or manifest["id"]),
        "short": str(manifest.get("short") or manifest.get("name") or manifest["id"]),
        "bundle_id": str(manifest.get("bundle_id") or ""),
        "default_role": str(manifest.get("default_role") or "综合协作者"),
        "color": str(manifest.get("color") or "#475569"),
        "install_hint": str(manifest.get("install_hint") or ""),
        "tier_override": manifest.get("tier_override"),
        "default_dormant": bool(manifest.get("default_dormant", False)),
        "adapter": str((manifest.get("invoke") or {}).get("adapter") or "declarative"),
    }


def get_quota_presets_map() -> Dict[str, List[Dict[str, Any]]]:
    reg = load_registry(force=False)
    out: Dict[str, List[Dict[str, Any]]] = {}
    for pid, m in reg.items():
        quota = m.get("quota") or {}
        if quota.get("type") == "plan" and isinstance(quota.get("presets"), list):
            out[pid] = [dict(p) for p in quota["presets"]]
    return out


def get_specialty_order(task_kind: str = "general") -> List[str]:
    """Computes sorted provider preference list from manifest specialty_ranks."""
    reg = load_registry(force=False)
    scored: List[Tuple[int, int, str]] = []
    for pid, m in reg.items():
        if m.get("tier_override") == "core":
            continue
        ranks = m.get("specialty_ranks") or {}
        val = ranks.get(task_kind)
        if val is None:
            val = ranks.get("general", 99)
        scored.append((int(val), int(m.get("order", 999)), pid))
    scored.sort()
    return [pid for _, _, pid in scored]


def public_manifest_summary(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """Returns a secret-free summary suitable for /api/providers and registry.json."""
    return {
        "schema_version": int(manifest.get("schema_version", SCHEMA_VERSION)),
        "id": str(manifest["id"]),
        "name": str(manifest["name"]),
        "short": str(manifest["short"]),
        "bundle_id": str(manifest.get("bundle_id") or ""),
        "color": str(manifest.get("color") or "#475569"),
        "default_role": str(manifest.get("default_role") or ""),
        "default_dormant": bool(manifest.get("default_dormant", False)),
        "tier_override": manifest.get("tier_override"),
        "install_hint": str(manifest.get("install_hint") or ""),
        "order": int(manifest.get("order", 999)),
        "discovery": dict(manifest.get("discovery") or {}),
        "probe": dict(manifest.get("probe") or {}),
        "quota": dict(manifest.get("quota") or {}),
        "usage": {
            "source": str((manifest.get("usage") or {}).get("source") or "none"),
            "format": str((manifest.get("usage") or {}).get("format") or ""),
            "globs": list((manifest.get("usage") or {}).get("globs") or []),
            "token_mapping": dict((manifest.get("usage") or {}).get("token_mapping") or {}),
        },
        "models": dict(manifest.get("models") or {}),
        "invoke": dict(manifest.get("invoke") or {}),
        "capabilities": get_provider_capabilities(manifest),
        "acp": dict(manifest.get("acp") or {}) if isinstance(manifest.get("acp"), dict) else {},
        "is_user": bool(manifest.get("_is_user", False)),
    }


def build_declarative_invocation(
    manifest: Dict[str, Any],
    base_cmd: List[str],
    prompt: str,
    *,
    cwd: str,
    mode: str = "readonly",
    allow_read_tools: bool = False,
    model_id: str = "",
    effort: str = "",
) -> Tuple[List[str], Dict[str, str], Optional[str]]:
    """Builds (argv, filtered_env, stdin_text) for declarative providers without shell=True."""
    inv = manifest.get("invoke") or {}
    cmd = list(base_cmd)
    eff_model = str(model_id or (manifest.get("models") or {}).get("default_model") or "").strip()
    eff_effort = str(effort or "").strip()

    cwd_flag = inv.get("cwd_flag")
    if cwd_flag and cwd:
        cmd += [str(cwd_flag), str(cwd)]

    model_flag = inv.get("model_flag")
    if model_flag and eff_model:
        cmd += [str(model_flag), eff_model]

    effort_flag = inv.get("effort_flag")
    if effort_flag and eff_effort and eff_effort != "default":
        cmd += [str(effort_flag), eff_effort]

    if mode == "readonly":
        cmd += [str(x) for x in (inv.get("readonly_args") or [])]
        if allow_read_tools:
            cmd += [str(x) for x in (inv.get("readonly_tools_args") or [])]
    else:
        cmd += [str(x) for x in (inv.get("write_args") or [])]

    base_args = [str(x) for x in (inv.get("base_args") or [])]
    replacements = {
        "prompt": prompt,
        "cwd": str(cwd),
        "model": eff_model,
        "effort": eff_effort,
    }
    substituted_prompt = False
    for tok in base_args:
        unknown = [m.group(1) for m in _TEMPLATE_VAR_RE.finditer(tok) if m.group(1) not in _ALLOWED_TEMPLATE_VARS]
        if unknown:
            raise ValueError(f"Provider {manifest.get('id')} has unknown template placeholder(s): {unknown}")
        if "{prompt}" in tok:
            substituted_prompt = True
        rendered = _TEMPLATE_VAR_RE.sub(lambda m: replacements[m.group(1)], tok)
        cmd.append(rendered)

    pmode = str(inv.get("prompt_mode") or "arg")
    stdin_text: Optional[str] = None
    if pmode == "stdin":
        stdin_text = prompt
    elif not substituted_prompt:
        if pmode.startswith("flag:"):
            cmd += [pmode.split(":", 1)[1], prompt]
        elif pmode == "after_double_dash":
            cmd += ["--", prompt]
        elif pmode not in ("none", "template"):
            cmd.append(prompt)

    extra_env: Dict[str, str] = {}
    for env_key in inv.get("env_allowlist") or []:
        k = str(env_key).strip()
        if k and k in os.environ:
            extra_env[k] = os.environ[k]

    return cmd, extra_env, stdin_text


def build_declarative_command(
    manifest: Dict[str, Any],
    base_cmd: List[str],
    prompt: str,
    *,
    cwd: str,
    mode: str = "readonly",
    allow_read_tools: bool = False,
    model_id: str = "",
    effort: str = "",
) -> Tuple[List[str], Dict[str, str]]:
    """Backward-compatible wrapper returning (argv, filtered_env)."""
    cmd, extra_env, _ = build_declarative_invocation(
        manifest,
        base_cmd,
        prompt,
        cwd=cwd,
        mode=mode,
        allow_read_tools=allow_read_tools,
        model_id=model_id,
        effort=effort,
    )
    return cmd, extra_env


# ---------------------------------------------------------------------------
# Declarative Local Usage Scanner (strictly read-only, zero credential reads)
# ---------------------------------------------------------------------------

_SENSITIVE_PARTS = (".ssh", ".gnupg", ".aws", "credential", "secret", "token", "auth.json", "oauth")


def _empty_bucket() -> Dict[str, Any]:
    return {
        "calls": 0, "input": 0, "cached": 0, "cacheWrite": 0, "output": 0,
        "reasoning": 0, "unspecified": 0, "total": 0, "credits": 0.0, "costUSD": 0.0,
    }


def _parse_ts(val: Any, fallback_ts: float) -> float:
    if isinstance(val, (int, float)):
        v = float(val)
        return v / 1000.0 if v > 1e12 else v
    if isinstance(val, str) and val.strip():
        try:
            dt = datetime.fromisoformat(val.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except Exception:
            pass
    return fallback_ts


def _first_num(obj: Dict[str, Any], keys: List[str]) -> float:
    for k in keys:
        v = obj.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
            return float(v)
    return 0.0


def _iter_token_dicts(node: Any) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """Yields (token_dict, context_dict) pairs from common CLI log shapes."""
    found: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    if isinstance(node, list):
        for item in node:
            found.extend(_iter_token_dicts(item))
        return found
    if not isinstance(node, dict):
        return found

    if isinstance(node.get("tokens"), dict):
        found.append((node["tokens"], node))
    elif isinstance(node.get("usage"), dict):
        found.append((node["usage"], node))
    elif any(k in node for k in ("input_tokens", "prompt_tokens", "promptTokenCount", "sent_tokens")):
        found.append((node, node))

    for subkey in ("messages", "entries", "events", "items"):
        sub = node.get(subkey)
        if isinstance(sub, list):
            for item in sub:
                found.extend(_iter_token_dicts(item))
    return found


def collect_declarative_usage(
    manifest: Dict[str, Any],
    *,
    home: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Scans declarative usage globs for a provider and returns StatusJSON-compatible totals."""
    usage_cfg = manifest.get("usage") or {}
    if usage_cfg.get("source") != "declarative":
        return {
            "fiveHour": _empty_bucket(), "today": _empty_bucket(), "week": _empty_bucket(),
            "month": _empty_bucket(), "calendarMonth": _empty_bucket(), "all": _empty_bucket(),
            "lastUsed": None, "windows": [], "notes": [],
        }

    base_home = Path(home).expanduser() if home is not None else Path.home()
    globs = usage_cfg.get("globs") or []
    fmt = str(usage_cfg.get("format") or "jsonl").lower()
    mapping = usage_cfg.get("token_mapping") or {}

    input_excludes_cache = bool(mapping.get("input_excludes_cache", True))
    reasoning_in_output = bool(mapping.get("reasoning_in_output", True))
    in_keys = list(mapping.get("input_keys") or ["input", "input_tokens", "prompt_tokens"])
    cached_keys = list(mapping.get("cached_keys") or ["cached", "cached_tokens", "cache_read_input_tokens"])
    cw_keys = list(mapping.get("cache_write_keys") or ["cache_write_tokens", "cache_creation_input_tokens"])
    out_keys = list(mapping.get("output_keys") or ["output", "output_tokens", "completion_tokens"])
    reas_keys = list(mapping.get("reasoning_keys") or ["reasoning", "reasoning_tokens"])
    cost_keys = list(mapping.get("cost_keys") or ["cost", "cost_usd"])
    ts_keys = list(mapping.get("timestamp_keys") or ["timestamp", "time", "createdAt", "ts"])

    ref_now = (now or datetime.now().astimezone())
    local_now = ref_now.astimezone()
    start_five_hours = ref_now.timestamp() - 5 * 3600
    start_today = local_now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    start_week = ref_now.timestamp() - 7 * 86400
    start_month = ref_now.timestamp() - 30 * 86400
    start_cal_month = local_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()

    five_h, today, week, month, cal_month, all_b = (
        _empty_bucket(), _empty_bucket(), _empty_bucket(), _empty_bucket(), _empty_bucket(), _empty_bucket()
    )
    last_ts: Optional[float] = None
    files_read = 0

    matched_files: List[str] = []
    for pat in globs:
        pat_str = str(pat)
        if pat_str.startswith("~/"):
            expanded = str(base_home / pat_str[2:])
        else:
            expanded = os.path.expanduser(pat_str)
        matched_files.extend(sorted(glob.glob(expanded)))

    seen = set()
    for fpath in matched_files:
        if fpath in seen:
            continue
        seen.add(fpath)
        low_path = fpath.lower()
        if any(sp in low_path for sp in _SENSITIVE_PARTS):
            continue
        p = Path(fpath)
        if not p.is_file():
            continue
        try:
            st = p.stat()
            if st.st_size > 20 * 1024 * 1024:
                continue
            raw_text = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue

        files_read += 1
        records: List[Any] = []
        if fmt == "jsonl" or p.suffix.lower() == ".jsonl":
            for ln in raw_text.splitlines():
                ln = ln.strip()
                if not ln.startswith("{"):
                    continue
                try:
                    records.append(json.loads(ln))
                except Exception:
                    continue
        else:
            try:
                records.append(json.loads(raw_text))
            except Exception:
                continue

        for rec in records:
            for tdict, ctx in _iter_token_dicts(rec):
                inp_raw = int(_first_num(tdict, in_keys))
                cached = int(_first_num(tdict, cached_keys))
                cwrite = int(_first_num(tdict, cw_keys))
                out_raw = int(_first_num(tdict, out_keys))
                reas = int(_first_num(tdict, reas_keys))
                cost = _first_num(tdict, cost_keys) or _first_num(ctx, cost_keys)

                inp = inp_raw if input_excludes_cache else max(0, inp_raw - cached - cwrite)
                out = out_raw if reasoning_in_output else (out_raw + reas)
                total = inp + cached + cwrite + out
                if total <= 0 and cost <= 0:
                    continue

                ev_ts = st.st_mtime
                for tk in ts_keys:
                    if tk in ctx:
                        ev_ts = _parse_ts(ctx[tk], st.st_mtime)
                        break
                    if tk in tdict:
                        ev_ts = _parse_ts(tdict[tk], st.st_mtime)
                        break

                if last_ts is None or ev_ts > last_ts:
                    last_ts = ev_ts

                for bkt, ok in (
                    (all_b, True),
                    (month, ev_ts >= start_month),
                    (cal_month, ev_ts >= start_cal_month),
                    (week, ev_ts >= start_week),
                    (today, ev_ts >= start_today),
                    (five_h, ev_ts >= start_five_hours),
                ):
                    if not ok:
                        continue
                    if total > 0:
                        bkt["calls"] += 1
                    bkt["input"] += inp
                    bkt["cached"] += cached
                    bkt["cacheWrite"] += cwrite
                    bkt["output"] += out
                    bkt["reasoning"] += reas
                    bkt["total"] += total
                    bkt["costUSD"] = round(float(bkt["costUSD"]) + cost, 6)

    last_iso = (
        datetime.fromtimestamp(last_ts, tz=timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        if last_ts is not None
        else None
    )
    notes = [f"声明式日志扫描（{files_read} 个本地文件，只读且不碰凭据）"] if files_read else []
    return {
        "fiveHour": five_h,
        "today": today,
        "week": week,
        "month": month,
        "calendarMonth": cal_month,
        "all": all_b,
        "lastUsed": last_iso,
        "windows": [],
        "notes": notes,
    }


def scaffold_manifest(
    provider_id: str,
    *,
    name: Optional[str] = None,
    binary: Optional[str] = None,
    schema_version: int = SCHEMA_VERSION,
    transport: str = "cli",
) -> Dict[str, Any]:
    """Generates a valid schema_version=2 (or 1) declarative/ACP provider template."""
    pid = provider_id.strip().lower()
    display = (name or pid.title()).strip()
    bin_name = (binary or pid).strip()
    use_acp = transport == "acp-stdio"
    manifest: Dict[str, Any] = {
        "schema_version": schema_version if schema_version in SUPPORTED_SCHEMA_VERSIONS else SCHEMA_VERSION,
        "id": pid,
        "name": display,
        "short": display[:12],
        "bundle_id": "",
        "color": "#64748b",
        "default_role": "通用编码协作",
        "default_dormant": False,
        "tier_override": None,
        "install_hint": f"安装 `{bin_name}` CLI 并确保其在 PATH 中",
        "order": 200,
        "specialty_ranks": {"code": 9, "general": 10},
        "discovery": {
            "binary": bin_name,
            "fallback_paths": [f"~/.local/bin/{bin_name}", f"/opt/homebrew/bin/{bin_name}"],
            "needs_setup_check": None,
        },
        "probe": {
            "version_args": ["--version"],
            "capabilities": ["invoke", "stream", "acp_v1"] if use_acp else ["invoke", "usage_declarative"],
        },
        "capabilities": {
            "modes": ["readonly", "write", "worktree"],
            "transport": "acp-stdio" if use_acp else "cli",
            "supports_streaming": use_acp,
            "supports_cancel": True,
            "supports_session_resume": use_acp,
            "supports_tool_control": use_acp,
        },
        "quota": {
            "type": "plan",
            "presets": [
                {"id": "std-50m", "label": "标准 5000万/周", "unit": "tokens", "period": "week", "limit": 50000000, "default": True}
            ],
        },
        "usage": {
            "source": "declarative",
            "format": "jsonl",
            "globs": [f"~/.{pid}/logs/*.jsonl"],
            "token_mapping": {
                "input_excludes_cache": True,
                "reasoning_in_output": True,
                "input_keys": ["input_tokens", "prompt_tokens"],
                "cached_keys": ["cached_tokens", "cache_read_input_tokens"],
                "cache_write_keys": ["cache_write_tokens", "cache_creation_input_tokens"],
                "output_keys": ["output_tokens", "completion_tokens"],
                "reasoning_keys": ["reasoning_tokens"],
                "timestamp_keys": ["timestamp", "ts"],
            },
        },
        "models": {
            "source": "static",
            "default_model": "",
            "default_effort": "",
            "efforts": ["low", "medium", "high"],
            "options": [],
        },
        "invoke": {
            "adapter": "acp" if use_acp else "declarative",
            "stream_format": "stream-json" if use_acp else "text",
            "base_args": ["-p", "{prompt}"],
            "model_flag": "--model",
            "effort_flag": None,
            "cwd_flag": None,
            "readonly_args": [],
            "readonly_tools_args": [],
            "write_args": [],
            "prompt_mode": "template",
            "env_allowlist": [],
        },
    }
    if use_acp:
        manifest["acp"] = {
            "protocol": "acp-v1",
            "command_args": ["acp"],
            "transport": "stdio-jsonrpc",
            "fallback_to_cli": True,
            "init_timeout_sec": 15,
        }
    return manifest
