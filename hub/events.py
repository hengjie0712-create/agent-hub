"""Thread-safe in-process + SQLite cross-process SSE event broker for Agent Hub v0.7."""

from __future__ import annotations

import itertools
import os
import queue
import threading
import time
from typing import Any, Dict, List, Optional

from .logging_util import get_logger

_LOG = get_logger("events")
_MAX_QUEUE_SIZE = 64
_LOCK = threading.Lock()
_SUBSCRIBERS: List["queue.Queue[Dict[str, Any]]"] = []
_SEQ = itertools.count(1)


def subscribe(maxsize: int = _MAX_QUEUE_SIZE) -> "queue.Queue[Dict[str, Any]]":
    """Registers a new subscriber queue with bounded capacity."""
    cap = max(1, int(maxsize))
    q: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=cap)
    with _LOCK:
        _SUBSCRIBERS.append(q)
    return q


def unsubscribe(q: "queue.Queue[Dict[str, Any]]") -> None:
    """Removes a subscriber queue if present."""
    with _LOCK:
        try:
            _SUBSCRIBERS.remove(q)
        except ValueError:
            pass


def _fanout(evt: Dict[str, Any]) -> None:
    with _LOCK:
        subs = list(_SUBSCRIBERS)

    for q in subs:
        try:
            q.put_nowait(evt)
        except queue.Full:
            try:
                q.get_nowait()
            except queue.Empty:
                pass
            try:
                q.put_nowait(evt)
            except queue.Full:
                pass


def dispatch_local(event_type: str, payload: Dict[str, Any], *, seq: Optional[int] = None, ts: Optional[float] = None) -> None:
    """Fans out an event to local subscribers without persisting back to SQLite."""
    evt = {
        "id": seq if seq is not None else next(_SEQ),
        "event": str(event_type or "message"),
        "data": dict(payload or {}),
        "ts": float(ts if ts is not None else time.time()),
    }
    _fanout(evt)


def publish(event_type: str, payload: Dict[str, Any], *, persist: bool = True) -> None:
    """Publishes an event to local subscribers and persists it for cross-process SSE tailers.

    Slow subscribers drop their oldest queued event to stay bounded.
    """
    now_ts = time.time()
    persisted_seq: Optional[int] = None
    if persist:
        try:
            from . import db as _db
            persisted_seq = _db.append_event(
                str(event_type or "message"),
                dict(payload or {}),
                origin_pid=os.getpid(),
                created_at=now_ts,
            )
        except Exception as exc:
            _LOG.debug("event persist skipped (%s): %s", event_type, exc)
            persisted_seq = None

    dispatch_local(event_type, payload, seq=persisted_seq, ts=now_ts)


def start_db_tailer(
    stop_event: Optional[threading.Event] = None,
    *,
    poll_interval: float = 0.4,
    exclude_pid: Optional[int] = None,
    ready_event: Optional[threading.Event] = None,
) -> threading.Thread:
    """Starts a daemon thread tailing SQLite `events` written by other processes (MCP/CLI/_worker)."""
    my_pid = os.getpid() if exclude_pid is None else exclude_pid
    stop = stop_event or threading.Event()
    interval = max(0.15, min(float(poll_interval), 2.0))

    def _loop() -> None:
        from . import db as _db
        try:
            cursor = _db.latest_event_seq()
        except Exception:
            cursor = 0
        if ready_event is not None:
            ready_event.set()
        while not stop.is_set():
            try:
                rows = _db.read_events_since(cursor, limit=100, exclude_pid=None)
                for row in rows:
                    seq = int(row.get("seq") or 0)
                    if seq > cursor:
                        cursor = seq
                    if int(row.get("origin_pid") or -1) != my_pid:
                        dispatch_local(
                            str(row.get("event") or "message"),
                            row.get("data") or {},
                            seq=seq,
                            ts=row.get("ts"),
                        )
            except Exception as exc:
                _LOG.debug("event tailer poll error: %s", exc)
            stop.wait(interval)

    t = threading.Thread(target=_loop, name="agenthub-event-tailer", daemon=True)
    t.start()
    return t


def subscriber_count() -> int:
    with _LOCK:
        return len(_SUBSCRIBERS)
