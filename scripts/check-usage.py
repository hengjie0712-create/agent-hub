#!/usr/bin/env python3
"""Cross-check Agent Hub's usage numbers against an independent read of the same local files.

    python3 scripts/check-usage.py [path-to-the-AgentHub-binary]

Without a path, the newest release build under .build is used. That is the bare binary on purpose:
the app should be verified without a second app bundle lying around, see build.sh.

Runs the app's `--selfcheck`, then compares field by field what it reports for every app and
period (and Codex's quota and running threads) with totals computed here straight from the apps'
own stores. The two reads are written separately on purpose: they only agree if both are right.

ZCode and Antigravity are often in use while this runs, so for those two the reference is taken
again after the app's read and either value is accepted. Reads only; writes nothing anywhere.
Exits with status 1 when anything differs.
"""
import datetime
import glob
import json
import os
import re
import sqlite3
import struct
import subprocess
import sys
import time

HOME = os.path.expanduser('~')
KEYS = ('calls', 'input', 'cached', 'cache_write', 'output', 'reasoning', 'unspecified', 'credits', 'cost_usd')
PERIODS = (('今日', 'today'), ('近 7 天', 'week'), ('近 30 天', 'month'), ('累计', 'all'))


def event(date, **parts):
    e = dict(date=date, input=0, cached=0, cache_write=0, output=0, reasoning=0, unspecified=0, credits=0.0, cost_usd=0.0)
    e.update(parts)
    return e


def totals(events, now):
    starts = {'today': datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp(),
              'week': now - 7 * 86400, 'month': now - 30 * 86400, 'all': -1}
    out = {}
    for name, since in starts.items():
        t = dict.fromkeys(KEYS, 0.0)
        for e in events:
            if e['date'] < since:
                continue
            if e['input'] + e['cached'] + e['cache_write'] + e['output'] + e['unspecified'] > 0:
                t['calls'] += 1
            for k in KEYS[1:]:
                t[k] += e[k]
        out[name] = t
    return out


def readonly(path):
    """Opens another app's database the way the app does: read-only, then immutable when that fails."""
    for query in ('mode=ro', 'mode=ro&immutable=1'):
        try:
            db = sqlite3.connect('file:%s?%s' % (path, query), uri=True)
            db.execute('select count(*) from sqlite_master')
            return db
        except sqlite3.Error:
            continue
    raise IOError('cannot open %s' % path)


def iso(value):
    if not value:
        return 0
    try:
        return datetime.datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except ValueError:
        try:
            return float(value) / 1000
        except (TypeError, ValueError):
            return 0


# ---- Codex: rollouts under ~/.codex ---------------------------------------------------------------

def codex():
    files = []
    for folder in ('sessions', 'archived_sessions'):
        files += glob.glob('%s/.codex/%s/**/*.jsonl' % (HOME, folder), recursive=True)
    threads = {}
    for path in files:
        with open(path, 'rb') as handle:
            try:
                header = json.loads(handle.readline())
            except ValueError:
                continue
            if header.get('type') != 'session_meta':
                continue
            meta = header.get('payload', {})
            thread = meta.get('id') or meta.get('session_id') or os.path.basename(path)[:-6]
            record, running, previous, limits, limits_at, marker = [], [], -1, None, None, None
            for line in handle:
                if b'"type":"token_usage_record"' in line:
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    payload = obj.get('payload', {})
                    usage = payload.get('usage') or {}
                    if usage.get('input_tokens', 0) + usage.get('output_tokens', 0) <= 0:
                        continue
                    record.append((payload.get('response_id'), iso(obj.get('timestamp')), usage))
                elif b'"type":"token_count"' in line:
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    payload = obj.get('payload', {})
                    if 'rate_limits' in payload:
                        limits, limits_at = payload['rate_limits'], iso(obj.get('timestamp'))
                    info = payload.get('info') or {}
                    total = (info.get('total_token_usage') or {}).get('total_tokens')
                    last = info.get('last_token_usage')
                    if total is None or not last or last.get('input_tokens', 0) + last.get('output_tokens', 0) <= 0:
                        continue
                    if total != previous:          # the same response is reported by several events
                        previous = total
                        running.append((iso(obj.get('timestamp')), last))
                if b'"type":"task_started"' in line:
                    marker = 'started'
                elif b'"type":"task_complete"' in line or b'"type":"turn_aborted"' in line:
                    marker = 'finished'
        threads.setdefault(thread, []).append((os.path.getmtime(path), record, running, limits, limits_at, marker))

    def response(date, usage):
        cached, write = usage.get('cached_input_tokens', 0), usage.get('cache_write_input_tokens', 0)
        return event(date, input=usage['input_tokens'] - cached - write, cached=cached, cache_write=write,
                     output=usage['output_tokens'], reasoning=usage.get('reasoning_output_tokens', 0))

    events, seen = [], set()
    for parts in threads.values():
        parts.sort(key=lambda part: part[0])
        records = [r for part in parts for r in part[1]]
        if records:                               # a resumed thread repeats its history; count each response once
            for rid, date, usage in records:
                if rid not in seen:
                    seen.add(rid)
                    events.append(response(date, usage))
        else:                                     # older rollouts only keep a running total
            events += [response(date, usage) for part in parts for date, usage in part[2]]
    stamped = [(part[4], part[3]) for parts in threads.values() for part in parts if part[3]]
    newest = max(stamped, key=lambda item: item[0]) if stamped else None
    quota = [] if newest is None else [newest[1][k]['used_percent'] for k in ('primary', 'secondary') if k in newest[1]]
    now = time.time()
    running = sum(1 for parts in threads.values() if (lambda newest: now - newest[0] < 6 * 3600 and newest[5] == 'started')(max(parts)))
    return events, quota, running, len(threads)


# ---- ZCode: one row per model request --------------------------------------------------------------

def zcode():
    db = readonly(HOME + '/.zcode/cli/db/db.sqlite')
    rows = db.execute("select started_at, input_tokens, output_tokens, reasoning_tokens, cache_creation_input_tokens, "
                      "cache_read_input_tokens from model_usage where status = 'completed'")
    events = []
    for started, sent, out, reasoning, write, read in rows:
        events.append(event(started / 1000, input=sent - read - write, cached=read, cache_write=write,
                            output=out, reasoning=reasoning))
    return events


# ---- WorkBuddy: desktop + CodeBuddy CLI transcripts & credits -------------------------------------

def uuidv7_ts(raw):
    text = str(raw or '').strip().lower().replace('-', '')
    if len(text) != 32 or text[12] != '7':
        return None
    if any(ch not in '0123456789abcdef' for ch in text):
        return None
    ms = int(text[:12], 16)
    if 1577836800000 <= ms < 4102444800000:
        return ms / 1000.0
    return None


def _value_after(prefix, text, stops):
    idx = text.find(prefix)
    if idx < 0:
        return None
    start = idx + len(prefix)
    end = len(text)
    for pos in range(start, len(text)):
        if text[pos] in stops:
            end = pos
            break
    val = text[start:end].strip()
    return val or None


def workbuddy():
    events = []
    for root in (HOME + '/.workbuddy/projects', HOME + '/.codebuddy/projects'):
        for path in glob.glob(root + '/**/*.jsonl', recursive=True):
            with open(path, 'rb') as handle:
                for line in handle:
                    if b'"usage"' not in line:
                        continue
                    try:
                        line_object = json.loads(line)
                    except ValueError:
                        continue
                    usage = (line_object.get('message') or {}).get('usage')
                    if not isinstance(usage, dict):
                        continue
                    # input_tokens is the whole prompt, cached part included (total_tokens = input + output).
                    sent, read, out = usage.get('input_tokens', 0), usage.get('cache_read_input_tokens', 0), usage.get('output_tokens', 0)
                    if sent + out <= 0:
                        continue
                    stamp = line_object.get('timestamp') or 0
                    events.append(event(stamp / 1000 if stamp > 1e10 else stamp, input=sent - read, cached=read, output=out))
    db_rids = set()
    db_path = HOME + '/.workbuddy/workbuddy.db'
    if os.path.exists(db_path):
        db = readonly(db_path)
        for updated, raw in db.execute("select s.updated_at, u.credit_json from session_usage u join sessions s on s.id = u.session_id "
                                       "where u.credit_json is not null"):
            try:
                ledger = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if not isinstance(ledger, dict):
                continue
            fallback_ts = iso(updated)
            for key, val in ledger.items():
                rid = str(key).strip().lower()
                db_rids.add(rid)
                if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
                    events.append(event(uuidv7_ts(rid) or fallback_ts, credits=float(val)))
        db.close()

    seen_log_keys = set()
    stops = set(', \t\r\n')
    for path in glob.glob(HOME + '/.codebuddy/logs/**/*.log', recursive=True):
        fallback_ts = os.path.getmtime(path)
        with open(path, 'rb') as handle:
            for raw_line in handle:
                if b'[SessionManager][credit]' not in raw_line or b'source=response_done' not in raw_line:
                    continue
                try:
                    text = raw_line.decode('utf-8')
                except UnicodeDecodeError:
                    continue
                open_i = text.find('[')
                close_i = text.find(']', open_i + 1) if open_i >= 0 else -1
                ts_bracket = text[open_i + 1:close_i].strip() if open_i >= 0 and close_i > open_i else ''
                pid = _value_after('[pid=', text, {']'}) or ''
                rid_raw = _value_after('rootRequestId=', text, stops)
                credit_str = _value_after('credit=', text, stops)
                if not rid_raw or not credit_str:
                    continue
                rid = rid_raw.lower()
                if rid in db_rids:
                    continue
                try:
                    credit = float(credit_str)
                except ValueError:
                    continue
                if credit <= 0:
                    continue
                dedup_key = (ts_bracket, pid, rid, credit_str)
                if dedup_key in seen_log_keys:
                    continue
                seen_log_keys.add(dedup_key)
                events.append(event(uuidv7_ts(rid) or fallback_ts, credits=credit))
    return events


# ---- Qoder: a turn's totals, repeated on each of its messages --------------------------------------

def qoder():
    db = readonly(HOME + '/Library/Application Support/com.qodercn.app.stable/main.sqlite')
    rows = db.execute("select coalesce(turn_id, message_id), max(turn_total_tokens), max(turn_credits), "
                      "max(coalesce(turn_started_at, created_at)) from chat_session_messages "
                      "where turn_total_tokens is not null or turn_credits is not null group by 1")
    events = []
    for _, tokens, credits, at in rows:
        if (tokens or 0) <= 0 and (credits or 0) <= 0:
            continue
        events.append(event((at or 0) / 1000, unspecified=tokens or 0, credits=credits or 0))
    return events


# ---- MiniMax: one row per request ----------------------------------------------------------------

def minimax():
    db = readonly(HOME + '/.minimax/v2/sqlite/runtime-state.sqlite')
    events = []
    for at, sent, out, reasoning, read, write, cost in db.execute(
            "select ts, input_tokens, output_tokens, reasoning_tokens, cache_read_tokens, cache_write_tokens, cost_usd "
            "from local_runtime_token_usage"):
        events.append(event(at / 1000, input=sent, cached=read, cache_write=write, output=out,
                            reasoning=reasoning, cost_usd=cost or 0))
    return events


# ---- Antigravity: protobuf blobs in each conversation's own database ------------------------------

def varint(buf, i):
    value, shift = 0, 0
    while True:
        byte = buf[i]
        i += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, i
        shift += 7
        if shift > 70:
            raise ValueError('varint too long')


def fields(buf):
    out, i = {}, 0
    while i < len(buf):
        tag, i = varint(buf, i)
        number, wire = tag >> 3, tag & 7
        if number == 0 or wire in (3, 4, 6, 7):
            raise ValueError('unsupported field')
        if wire == 0:
            value, i = varint(buf, i)
        elif wire == 1:
            value = int.from_bytes(buf[i:i + 8], 'little')
            i += 8
        elif wire == 5:
            value = int.from_bytes(buf[i:i + 4], 'little')
            i += 4
        else:
            length, i = varint(buf, i)
            if i + length > len(buf):
                raise ValueError('truncated')
            value = bytes(buf[i:i + length])
            i += length
        if i > len(buf):
            raise ValueError('truncated')
        out.setdefault(number, value)
    return out


def unpack(value):
    try:
        return fields(value)
    except (ValueError, IndexError, TypeError):
        return None


def antigravity():
    events = []
    for path in glob.glob(HOME + '/.gemini/antigravity/conversations/*.db'):
        try:
            db = readonly(path)
        except (IOError, sqlite3.Error):
            continue
        for (blob,) in db.execute('select metadata from steps'):
            meta = unpack(blob) if isinstance(blob, bytes) else None
            usage = unpack(meta[9]) if meta and isinstance(meta.get(9), bytes) else None
            if not usage or usage.get(2, 0) + usage.get(3, 0) <= 0:
                continue
            start = unpack(meta[1]) if isinstance(meta.get(1), bytes) else None
            when = start.get(1, 0) + start.get(2, 0) / 1e9 if start and 1.6e9 < start.get(1, 0) < 2e9 else os.path.getmtime(path)
            events.append(event(when, input=usage[2], cached=usage.get(5, 0), output=usage[3],
                                reasoning=min(usage.get(10, 0), usage[3])))
        db.close()
    return events


# ---- The comparison -------------------------------------------------------------------------------

def parse_selfcheck(text):
    shown, current = {}, None
    for line in text.splitlines():
        found = re.match(r'^✓ (\w+): (\d+) 个会话, 运行中 (\d+)', line)
        if found:
            current = found.group(1)
            shown[current] = {'sessions': int(found.group(2)), 'running': int(found.group(3))}
            continue
        found = re.match(r'^\s+(今日|近 7 天|近 30 天|累计): calls=(\d+) in=(\d+) cached=(\d+) cacheWrite=(\d+) out=(\d+) '
                         r'reasoning=(\d+) unspecified=(\d+) total=(\d+)(?: credits=([\d.]+))?(?: usd=([\d.]+))?', line)
        if found and current:
            shown[current][found.group(1)] = dict(calls=int(found.group(2)), input=int(found.group(3)), cached=int(found.group(4)),
                                                  cache_write=int(found.group(5)), output=int(found.group(6)),
                                                  reasoning=int(found.group(7)), unspecified=int(found.group(8)),
                                                  credits=float(found.group(10) or 0), cost_usd=float(found.group(11) or 0))
        found = re.search(r'配额 \[(.*)\]', line)
        if found and current == 'codex':
            shown['codex']['quota'] = [float(x) for x in re.findall(r'(\d+)%', found.group(1))]
    return shown


def newest_build():
    """The newest release binary across .build, $TMPDIR/agenthub-swift-build, and optional $AGENTHUB_BUILD_DIR."""
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
    candidates = [os.path.join(root, '.build')]
    tmp_dir = os.environ.get('TMPDIR') or '/tmp'
    candidates.append(os.path.join(tmp_dir, 'agenthub-swift-build'))
    env_dir = os.environ.get('AGENTHUB_BUILD_DIR')
    if env_dir:
        candidates.insert(0, env_dir)

    found = []
    seen = set()
    for base in candidates:
        if not os.path.isdir(base):
            continue
        for depth in ('*', '*/*', '*/*/*'):
            for pattern in ('Products/Release/AgentHub', 'release/AgentHub'):
                for path in glob.glob(os.path.join(base, depth, pattern)):
                    real = os.path.realpath(path)
                    if real not in seen and os.path.isfile(path) and os.access(path, os.X_OK):
                        seen.add(real)
                        found.append(path)
        for direct in (os.path.join(base, 'release', 'AgentHub'), os.path.join(base, 'AgentHub')):
            real = os.path.realpath(direct)
            if real not in seen and os.path.isfile(direct) and os.access(direct, os.X_OK):
                seen.add(real)
                found.append(direct)
    return max(found, key=os.path.getmtime) if found else None


def main():
    binary = sys.argv[1] if len(sys.argv) > 1 else newest_build()
    if not binary:
        print('no build under .build or $TMPDIR/agenthub-swift-build; run ./build.sh first')
        return 2

    def merged(events_list):
        now = time.time()
        return {name: dict((k, sum(t[k] for t in parts)) for k in KEYS)
                for name, parts in ((name, [totals(events, now)[name] for events in events_list]) for _, name in PERIODS)}

    # ZCode, Antigravity, and WorkBuddy/CodeBuddy are often in use while this runs. Their reference
    # is taken before the app's read and again after it, and either is accepted, so a call that
    # lands in between is not mistaken for a difference.
    before = {'zcode': merged([zcode()]), 'antigravity': merged([antigravity()]), 'workbuddy': merged([workbuddy()])}

    print('running %s --selfcheck' % binary)
    text = subprocess.run([binary, '--selfcheck'], capture_output=True, text=True, check=False).stdout
    text = re.sub(r'\x1b\[[0-9;]*m', '', text)
    shown = parse_selfcheck(text)
    if not shown:
        print('the app printed nothing usable:\n' + text)
        return 2

    expected = {'qoder': merged([qoder()]), 'minimax': merged([minimax()])}
    codex_events, quota, running, threads = codex()
    expected['codex'] = merged([codex_events])
    after = {'zcode': merged([zcode()]), 'antigravity': merged([antigravity()]), 'workbuddy': merged([workbuddy()])}

    failures = 0
    for agent in ('qoder', 'workbuddy', 'zcode', 'minimax', 'antigravity', 'codex'):
        if agent not in shown:
            print('  ✗ %-12s the app reported nothing (look for a ✗ line in its output)' % agent)
            failures += 1
            continue
        for label, name in PERIODS:
            got = shown[agent].get(label)
            if got is None:
                print('  ✗ %-12s %-6s missing from the output' % (agent, label))
                failures += 1
                continue
            candidates = [before[agent], after[agent]] if agent in before else [expected[agent]]
            diffs = None
            for want in candidates:
                diffs = {k: (want[name][k], got[k]) for k in KEYS if abs(want[name][k] - got[k]) > 1e-6}
                if not diffs:
                    break
            if diffs:
                failures += 1
                print('  ✗ %-12s %-6s %s' % (agent, label, diffs))
            else:
                total = got['input'] + got['cached'] + got['cache_write'] + got['output'] + got['unspecified']
                print('  ✓ %-12s %-6s calls=%-6d total=%-12d credits=%.2f' % (agent, label, got['calls'], total, got['credits']))

    want_quota = [round(x) for x in quota]
    got_quota = [round(x) for x in shown['codex'].get('quota', [])]
    ok = got_quota == want_quota
    failures += not ok
    print('  %s codex quota: shown %s, reference %s' % ('✓' if ok else '✗', got_quota, want_quota))
    ok = shown['codex']['running'] == running
    failures += not ok
    print('  %s codex running: shown %d, reference %d (of %d threads)' % ('✓' if ok else '✗', shown['codex']['running'], running, threads))

    print('%d mismatch(es)' % failures)
    return 1 if failures else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (IOError, OSError, sqlite3.Error) as error:
        print('reference read failed: %s' % error)
        sys.exit(2)
