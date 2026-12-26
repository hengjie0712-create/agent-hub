"""Pure-stdlib Agent Client Protocol (ACP v1) JSON-RPC 2.0 client over stdio.

Supports newline-delimited JSON-RPC 2.0:
  initialize -> session/new -> session/prompt (+ session/update & session/request_permission)
  with non-blocking stdin queueing, strict protocol/session validation, exact `allow_once`
  fail-closed permission handling, clean session/cancel shutdown, and redacted output.
"""

from __future__ import annotations

import codecs
import json
import os
import selectors
import shlex
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import VERSION as __version__


def _encode_jsonrpc(payload: Dict[str, Any]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


def _extract_update_text(update: Dict[str, Any]) -> Tuple[str, str]:
    """Returns (kind, text) where kind in {'delta', 'thought', 'tool', 'ignore'}."""
    utype = str(update.get("sessionUpdate") or update.get("type") or "").strip()
    if utype in ("agent_message_chunk", "message_chunk"):
        content = update.get("content")
        if isinstance(content, dict) and isinstance(content.get("text"), str):
            return "delta", content["text"]
        if isinstance(update.get("text"), str):
            return "delta", update["text"]
        return "ignore", ""
    if utype in ("agent_thought_chunk", "thought_chunk"):
        content = update.get("content")
        if isinstance(content, dict) and isinstance(content.get("text"), str):
            return "thought", content["text"]
        return "ignore", ""
    if utype in ("tool_call", "tool_call_update"):
        title = str(update.get("title") or update.get("status") or "").strip()
        return ("tool", title) if title else ("tool", "tool_call")
    return "ignore", ""


def _pick_permission_outcome(params: Dict[str, Any], mode: str) -> Dict[str, Any]:
    """Fail-closed ACP permission policy: readonly always cancels; write accepts exact `allow_once` only."""
    if mode != "write":
        return {"outcome": "cancelled"}
    options = params.get("options") or []
    if isinstance(options, list):
        for opt in options:
            if not isinstance(opt, dict):
                continue
            if str(opt.get("kind") or "") == "allow_once" and opt.get("optionId"):
                return {"outcome": "selected", "optionId": str(opt["optionId"])}
    return {"outcome": "cancelled"}


def _is_unsupported_rpc_error(err_obj: Any) -> bool:
    if not isinstance(err_obj, dict):
        msg = str(err_obj or "").lower()
        return any(k in msg for k in ("unknown command", "unsupported", "not supported", "unrecognized"))
    code = err_obj.get("code")
    msg = str(err_obj.get("message") or "").lower()
    if code == -32601:
        return True
    return any(k in msg for k in ("unknown command", "unsupported", "not supported", "unrecognized"))


def run_acp_agent(
    agent_id: str,
    prompt: str,
    *,
    base_cmd: List[str],
    acp_cfg: Dict[str, Any],
    work_dir: str,
    mode: str,
    env: Dict[str, str],
    timeout_policy: Any,
    run_id: Optional[str],
    on_progress: Optional[Callable[[str], None]],
    on_heartbeat: Optional[Callable[[], None]],
    on_phase: Optional[Callable[[Dict[str, Any]], None]],
    is_cancelled_fn: Callable[[Optional[str]], bool],
    register_proc_fn: Callable[[str, subprocess.Popen], None],
    unregister_proc_fn: Callable[[str, subprocess.Popen], None],
    safe_kill_fn: Callable[[subprocess.Popen], Tuple[str, str]],
    result_cls: Any,
    strip_ansi_fn: Callable[[str], str],
    redact_fn: Callable[[str], str],
) -> Tuple[Any, bool]:
    """Executes one ACP v1 session turn. Returns (AgentExecutionResult, acp_unsupported)."""
    cargs = [str(x) for x in (acp_cfg.get("command_args") or ["acp"])]
    cmd = list(base_cmd) + cargs
    preview = redact_fn(f"[acp-v1] {' '.join(shlex.quote(c) for c in cmd)}")
    init_timeout = max(2.0, float(acp_cfg.get("init_timeout_sec") or 15.0))
    started = time.monotonic()

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=work_dir,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            env=env,
            start_new_session=True,
        )
    except Exception as exc:
        return (
            result_cls(
                agent_id=agent_id,
                ok=False,
                exit_code=-1,
                output_text="",
                error_text=redact_fn(f"ACP 启动失败：{exc}"),
                duration_ms=int((time.monotonic() - started) * 1000),
                command_preview=preview,
                last_phase="failed",
            ),
            False,
        )

    if run_id:
        register_proc_fn(run_id, proc)

    sel = selectors.DefaultSelector()
    decoders = {
        "out": codecs.getincrementaldecoder("utf-8")("replace"),
        "err": codecs.getincrementaldecoder("utf-8")("replace"),
    }
    write_buf = bytearray()
    stdin_closed = False
    stdin_fd: Optional[int] = None
    stdout_buf = ""
    stderr_chunks: List[str] = []
    text_chunks: List[str] = []
    session_id = ""
    stage = "init"  # init -> new_session -> prompt -> done
    acp_unsupported = False
    error_text = ""
    non_json_init_lines = 0
    last_io_at = started
    last_heartbeat = started
    last_progress_emit = -10.0
    last_phase_emit = -10.0
    extensions_used = 0
    effective_wall = float(getattr(timeout_policy, "soft_wall_timeout_sec", 180.0))
    hard_wall = float(getattr(timeout_policy, "hard_wall_timeout_sec", 300.0))
    idle_limit = float(getattr(timeout_policy, "idle_timeout_sec", 120.0))
    ext_step = float(getattr(timeout_policy, "extension_step_sec", 60.0))
    ext_max = int(getattr(timeout_policy, "max_extensions", 2))
    timed_out = False
    timeout_kind: Optional[str] = None
    cancelled = False
    got_prompt_response = False

    def _update_stdin_interest() -> None:
        if stdin_closed or proc.stdin is None:
            return
        try:
            key = sel.get_key(proc.stdin)
        except KeyError:
            key = None
        if write_buf:
            if key is None:
                try:
                    sel.register(proc.stdin, selectors.EVENT_WRITE, data="in")
                except (OSError, ValueError):
                    pass
        elif key is not None:
            try:
                sel.unregister(proc.stdin)
            except (KeyError, OSError, ValueError):
                pass

    def _queue_jsonrpc(payload: Dict[str, Any]) -> bool:
        if stdin_closed or proc.stdin is None:
            return False
        write_buf.extend(_encode_jsonrpc(payload))
        _update_stdin_interest()
        return True

    def _flush_stdin() -> bool:
        nonlocal stdin_closed, last_io_at, error_text, stage, acp_unsupported
        if stdin_closed or proc.stdin is None or stdin_fd is None or not write_buf:
            return True
        try:
            written = os.write(stdin_fd, memoryview(write_buf)[:65536])
            if written > 0:
                del write_buf[:written]
                last_io_at = time.monotonic()
            _update_stdin_interest()
            return True
        except BlockingIOError:
            return True
        except (BrokenPipeError, OSError) as exc:
            stdin_closed = True
            try:
                sel.unregister(proc.stdin)
            except (KeyError, OSError, ValueError):
                pass
            if stage != "done":
                if stage == "init":
                    acp_unsupported = True
                error_text = error_text or f"ACP stdin 写入中断：{exc}"
                stage = "done"
            return False

    def _emit_phase(phase_code: str, label: str, now_m: float, force: bool = False) -> None:
        nonlocal last_phase_emit
        if on_phase is None:
            return
        if not force and (now_m - last_phase_emit) < 5.0:
            return
        last_phase_emit = now_m
        on_phase({
            "phase": phase_code,
            "label": redact_fn(label),
            "transport": "acp-v1",
            "elapsed_sec": int(max(0, round(now_m - started))),
            "effective_wall_sec": int(round(effective_wall)),
            "hard_wall_sec": int(round(hard_wall)),
            "extensions_used": extensions_used,
            "policy_summary": getattr(timeout_policy, "summary", "acp-v1"),
        })

    def _handle_line(line: str, now_m: float) -> None:
        nonlocal stage, session_id, acp_unsupported, error_text
        nonlocal non_json_init_lines, last_progress_emit, got_prompt_response
        clean = strip_ansi_fn(line or "").strip()
        if not clean:
            return
        try:
            msg = json.loads(clean)
        except Exception:
            if stage == "init":
                non_json_init_lines += 1
                stderr_chunks.append(clean)
                low = clean.lower()
                if non_json_init_lines >= 2 or any(k in low for k in ("unknown command", "unrecognized", "usage:")):
                    acp_unsupported = True
                    error_text = f"ACP 初始化收到非 JSON 响应：{redact_fn(clean[:240])}"
                    stage = "done"
            return
        if not isinstance(msg, dict):
            return

        # Incoming notification or agent-initiated RPC request
        method = msg.get("method")
        if isinstance(method, str):
            req_id = msg.get("id")
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            if method == "session/update":
                if stage != "prompt":
                    return
                psid = params.get("sessionId")
                if not isinstance(psid, str) or psid != session_id:
                    return
                update = params.get("update") if isinstance(params.get("update"), dict) else {}
                ukind, utext = _extract_update_text(update)
                if ukind == "delta" and utext:
                    text_chunks.append(utext)
                    _emit_phase("streaming", "ACP 流式输出中", now_m)
                    if on_progress is not None and (now_m - last_progress_emit) >= 0.35:
                        last_progress_emit = now_m
                        on_progress(redact_fn("".join(text_chunks)))
                elif ukind == "thought":
                    _emit_phase("thinking_active", "ACP 推理思考中", now_m)
                elif ukind == "tool":
                    _emit_phase("tool_running", f"ACP 工具调用：{redact_fn(utext[:40])}", now_m, force=True)
            elif method == "session/request_permission" and req_id is not None:
                psid = params.get("sessionId")
                if stage != "prompt" or (psid is not None and str(psid) != session_id):
                    _queue_jsonrpc({
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"outcome": {"outcome": "cancelled"}},
                    })
                    return
                outcome = _pick_permission_outcome(params, mode)
                _queue_jsonrpc({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"outcome": outcome},
                })
            elif req_id is not None:
                # Unknown agent-initiated RPC request: fail closed cleanly
                _queue_jsonrpc({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not supported by Agent Hub: {method}"},
                })
            return

        # Responses to our requests (normalize string/int ids)
        resp_id = msg.get("id")
        resp_id_str = "" if resp_id is None else str(resp_id)
        expected_id = "1" if stage == "init" else ("2" if stage == "new_session" else ("3" if stage == "prompt" else ""))
        if expected_id and resp_id_str != expected_id:
            return

        if "error" in msg and msg["error"]:
            err_obj = msg["error"]
            emsg = str(err_obj.get("message") if isinstance(err_obj, dict) else err_obj)
            if stage == "init" and _is_unsupported_rpc_error(err_obj):
                acp_unsupported = True
            error_text = f"ACP 错误 ({stage}): {redact_fn(emsg)}"
            stage = "done"
            return

        result = msg.get("result")
        if not isinstance(result, dict):
            if stage == "init":
                error_text = "ACP initialize 响应缺少有效 result 对象"
                stage = "done"
                return
            result = {}

        if resp_id_str == "1" and stage == "init":
            pver = result.get("protocolVersion")
            if pver not in (1, "1"):
                error_text = f"ACP protocolVersion 不兼容：{pver!r}（仅支持 v1）"
                stage = "done"
                return
            stage = "new_session"
            _emit_phase("acp_session", "ACP 建立会话中", now_m, force=True)
            _queue_jsonrpc({
                "jsonrpc": "2.0",
                "id": 2,
                "method": "session/new",
                "params": {"cwd": work_dir, "mcpServers": []},
            })
        elif resp_id_str == "2" and stage == "new_session":
            session_id = str(result.get("sessionId") or "").strip()
            if not session_id:
                error_text = "ACP session/new 未返回 sessionId"
                stage = "done"
                return
            stage = "prompt"
            _emit_phase("thinking", "ACP 等待首字输出", now_m, force=True)
            _queue_jsonrpc({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "session/prompt",
                "params": {
                    "sessionId": session_id,
                    "prompt": [{"type": "text", "text": prompt}],
                },
            })
        elif resp_id_str == "3" and stage == "prompt":
            got_prompt_response = True
            if not text_chunks:
                final_txt = result.get("text") or result.get("output")
                if isinstance(final_txt, str) and final_txt:
                    text_chunks.append(final_txt)
            stage = "done"

    try:
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        stdin_fd = proc.stdin.fileno()
        os.set_blocking(stdin_fd, False)
        os.set_blocking(proc.stdout.fileno(), False)
        os.set_blocking(proc.stderr.fileno(), False)
        sel.register(proc.stdout, selectors.EVENT_READ, data="out")
        sel.register(proc.stderr, selectors.EVENT_READ, data="err")

        _emit_phase("acp_init", "ACP 协议握手中", started, force=True)
        _queue_jsonrpc({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": 1,
                "clientInfo": {"name": "agent-hub", "version": __version__},
                "clientCapabilities": {
                    "fs": {"readTextFile": False, "writeTextFile": False},
                    "terminal": False,
                },
            },
        })
        _flush_stdin()

        while stage != "done" and not acp_unsupported:
            now_m = time.monotonic()
            if is_cancelled_fn(run_id):
                cancelled = True
                if session_id and not stdin_closed:
                    _queue_jsonrpc({
                        "jsonrpc": "2.0",
                        "method": "session/cancel",
                        "params": {"sessionId": session_id},
                    })
                    _flush_stdin()
                    try:
                        proc.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        pass
                break

            if on_heartbeat is not None and (now_m - last_heartbeat) >= 2.0:
                last_heartbeat = now_m
                on_heartbeat()

            elapsed_s = now_m - started
            if stage == "init" and elapsed_s >= init_timeout:
                acp_unsupported = True
                error_text = f"ACP initialize 握手超时 ({int(init_timeout)}s)"
                break
            if elapsed_s >= effective_wall:
                is_live = (now_m - last_io_at) <= 20.0
                if is_live and extensions_used < ext_max and effective_wall < hard_wall:
                    extensions_used += 1
                    effective_wall = min(hard_wall, effective_wall + ext_step)
                    _emit_phase("extended", f"ACP 活跃续期中 (×{extensions_used})", now_m, force=True)
                else:
                    timed_out = True
                    timeout_kind = "hard_wall" if elapsed_s >= hard_wall else "soft_wall"
                    break
            if stage == "prompt" and (now_m - last_io_at) >= idle_limit:
                timed_out = True
                timeout_kind = "idle"
                break

            events = sel.select(timeout=0.2)
            for key, _ in events:
                if key.data == "in":
                    _flush_stdin()
                    continue
                try:
                    chunk = os.read(key.fd, 65536)
                except BlockingIOError:
                    continue
                if not chunk:
                    try:
                        sel.unregister(key.fileobj)
                    except Exception:
                        pass
                    continue
                last_io_at = time.monotonic()
                text = decoders[key.data].decode(chunk, final=False)
                if key.data == "err":
                    stderr_chunks.append(text)
                else:
                    stdout_buf += text
                    while "\n" in stdout_buf:
                        line, stdout_buf = stdout_buf.split("\n", 1)
                        _handle_line(line, last_io_at)
                        if stage == "done" or acp_unsupported:
                            break

            if proc.poll() is not None and not [k for k in sel.get_map().values() if k.data in ("out", "err")]:
                break

        # Flush any trailing buffered stdout line
        if stdout_buf.strip() and stage != "done" and not acp_unsupported:
            _handle_line(stdout_buf, time.monotonic())
            stdout_buf = ""

        # If process exited without completing initialize handshake -> treat as unsupported ACP
        if stage == "init" and not acp_unsupported:
            acp_unsupported = True
            if not error_text:
                err_tail = redact_fn(strip_ansi_fn("".join(stderr_chunks)).strip()[:240])
                error_text = err_tail or f"ACP 握手未完成即退出 (rc={proc.poll()})"

        # Clean shutdown of stdio ACP server
        if proc.stdin is not None and not stdin_closed:
            try:
                proc.stdin.close()
            except Exception:
                pass
            stdin_closed = True
        if proc.poll() is None:
            try:
                proc.wait(timeout=0.6)
            except subprocess.TimeoutExpired:
                extra_out, extra_err = safe_kill_fn(proc)
                if extra_err:
                    stderr_chunks.append(extra_err)
                if extra_out and not got_prompt_response:
                    for ln in extra_out.splitlines():
                        _handle_line(ln, time.monotonic())

        rc = proc.returncode if proc.returncode is not None else -1
    finally:
        try:
            sel.close()
        except Exception:
            pass
        if run_id:
            unregister_proc_fn(run_id, proc)

    elapsed_ms = int((time.monotonic() - started) * 1000)
    clean_out = redact_fn(strip_ansi_fn("".join(text_chunks)).strip())
    clean_err = redact_fn(strip_ansi_fn("".join(stderr_chunks)).strip())

    if cancelled:
        return (
            result_cls(
                agent_id=agent_id,
                ok=False,
                exit_code=-1,
                output_text=clean_out,
                error_text="任务已取消",
                duration_ms=elapsed_ms,
                command_preview=preview,
                extensions_used=extensions_used,
                last_phase="cancelled",
            ),
            False,
        )

    if got_prompt_response and clean_out and not error_text:
        return (
            result_cls(
                agent_id=agent_id,
                ok=True,
                exit_code=0,
                output_text=clean_out,
                error_text="",
                duration_ms=elapsed_ms,
                command_preview=preview,
                extensions_used=extensions_used,
                timeout_policy_summary=getattr(timeout_policy, "summary", "acp-v1"),
                last_phase="done",
            ),
            False,
        )

    if timed_out:
        has_partial = len(clean_out) >= 40
        return (
            result_cls(
                agent_id=agent_id,
                ok=False,
                exit_code=-1,
                output_text=clean_out if has_partial else "",
                error_text=f"ACP 超时 ({timeout_kind})",
                duration_ms=elapsed_ms,
                command_preview=preview,
                timed_out=True,
                timeout_kind=timeout_kind,
                partial_preserved=has_partial,
                extensions_used=extensions_used,
                last_phase="timeout",
            ),
            False,
        )

    final_err = redact_fn(error_text or clean_err or f"ACP 退出码 {rc}")
    return (
        result_cls(
            agent_id=agent_id,
            ok=False,
            exit_code=rc,
            output_text=clean_out,
            error_text=final_err[:2000],
            duration_ms=elapsed_ms,
            command_preview=preview,
            extensions_used=extensions_used,
            last_phase="failed",
        ),
        acp_unsupported,
    )
