#!/usr/bin/env python3
"""Refresh public aggregate usage & live velocity across Codex, Claude Code, and Antigravity."""
import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
from zoneinfo import ZoneInfo

EDMONTON_TZ = ZoneInfo('America/Edmonton')

CODEX_BASELINE_TOKENS = 102_673_613_593
CODEX_CUTOFF = datetime(2026, 10, 21, 3, 37, 13, 102519, tzinfo=timezone.utc)
CODEX_PEAK_DAILY_FLOOR = 2_168_598_819
CODEX_LONGEST_TURN_SEC_FLOOR = 96_850
CODEX_LONGEST_STREAK_FLOOR = 71

CLAUDE_BASELINE_TOKENS = 15_894_738_589
CLAUDE_CUTOFF = datetime(2026, 4, 24, 23, 59, 59, tzinfo=timezone.utc)

CLAUDE_TOKEN_FIELDS = (
    'input_tokens',
    'output_tokens',
    'cache_creation_input_tokens',
    'cache_read_input_tokens',
)
ANTIGRAVITY_TOKEN_FIELDS = (
    'input_tokens',
    'output_tokens',
    'cache_read_tokens',
)

EXCLUDED = set()
REJOINED = []
MAX_REJOIN_LINES = 20


def nonnegative_int(value):
    if type(value) is not int or value < 0:
        raise ValueError('Expected a nonnegative integer')
    return value


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError('Expected an ISO timestamp')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('Timestamp must include a timezone')
    return parsed.astimezone(timezone.utc)


def utc_iso(value):
    return value.isoformat().replace('+00:00', 'Z')


def local_day_from_dt(dt):
    return dt.astimezone(EDMONTON_TZ).strftime('%Y-%m-%d')


def local_day_from_unix(unix_sec):
    return datetime.fromtimestamp(unix_sec, tz=EDMONTON_TZ).strftime('%Y-%m-%d')


def read_rows(path):
    """Yield (line_number, row), rejoining split raw-newline records explicitly."""
    lines = path.read_text(encoding='utf-8').split('\n')
    index = 0
    while index < len(lines):
        line = lines[index]
        number = index + 1
        index += 1
        if not line.strip():
            continue
        try:
            yield number, json.loads(line)
            continue
        except ValueError as error:
            first_error = error
        for end in range(index, min(index + MAX_REJOIN_LINES, len(lines))):
            try:
                row = json.loads('\n'.join(lines[number - 1:end + 1]), strict=False)
            except ValueError:
                continue
            REJOINED.append(f'{path}:{number}-{end + 1}')
            index = end + 1
            yield number, row
            break
        else:
            raise ValueError(f'{path}:{number}: {first_error}')


def validate_ledger(ledger, allowed_lengths=(1, 2)):
    if not isinstance(ledger, dict) or not isinstance(ledger.get('records'), dict):
        raise ValueError('Invalid ledger structure')
    records = dict(ledger['records'])
    for key, tokens in records.items():
        identity = json.loads(key)
        if (
            not isinstance(identity, list)
            or len(identity) not in allowed_lengths
            or not all(isinstance(v, str) and v for v in identity)
        ):
            raise ValueError('Invalid ledger identity')
        nonnegative_int(tokens)
    record_days = dict(ledger.get('record_days') or {})
    for day_str in record_days.values():
        if not isinstance(day_str, str):
            raise ValueError('Invalid record_days entry')
        date.fromisoformat(day_str)
    raw_fp = ledger.get('file_fingerprints') or {}
    fingerprints = {}
    if isinstance(raw_fp, dict):
        for k, v in raw_fp.items():
            if isinstance(k, str) and isinstance(v, list) and len(v) == 2 and all(type(x) is int for x in v):
                fingerprints[k] = v
    return records, record_days, fingerprints


def collect_claude_records(directories, ledger):
    records, record_days, fingerprints = validate_ledger(ledger, allowed_lengths=(1, 2))
    has_cached_fp = bool(fingerprints)
    for directory in directories:
        root = Path(directory)
        if not root.is_dir():
            raise ValueError(f'Claude directory missing: {root}')

        def walk_error(error):
            raise error

        for folder, subdirs, filenames in os.walk(root, onerror=walk_error):
            subdirs[:] = sorted(d for d in subdirs if str(Path(folder) / d) not in EXCLUDED)
            for filename in sorted(filenames):
                if not filename.endswith('.jsonl'):
                    continue
                path = Path(folder) / filename
                stat = path.stat()
                fp = [stat.st_mtime_ns, stat.st_size]
                fp_key = str(path)
                if has_cached_fp and fingerprints.get(fp_key) == fp:
                    continue
                for number, row in read_rows(path):
                    try:
                        if not isinstance(row, dict):
                            raise ValueError('Expected a JSON object')
                        if row.get('type') != 'assistant':
                            continue
                        message = row.get('message')
                        if not isinstance(message, dict):
                            raise ValueError('Invalid assistant message')
                        if 'usage' not in message:
                            continue
                        usage = message['usage']
                        if not isinstance(usage, dict):
                            raise ValueError('Invalid usage')
                        tokens = sum(nonnegative_int(usage.get(field, 0)) for field in CLAUDE_TOKEN_FIELDS)
                        recorded_at = timestamp(row['timestamp'])
                        if recorded_at <= CLAUDE_CUTOFF:
                            continue
                        identity = [message['id']] + ([row['requestId']] if 'requestId' in row else [])
                        if not all(isinstance(v, str) and v for v in identity):
                            raise ValueError('Missing usage identity')
                        key = json.dumps(identity, separators=(',', ':'), ensure_ascii=False)
                        records.setdefault(key, tokens)
                        record_days.setdefault(key, local_day_from_dt(recorded_at))
                    except (ValueError, KeyError, TypeError) as error:
                        raise ValueError(f'{path}:{number}: {error}') from error
                fingerprints[fp_key] = fp
    return {'records': records, 'record_days': record_days, 'file_fingerprints': fingerprints}


def conversation_id_for_transcript(root, path):
    rel = path.relative_to(root)
    return rel.parts[0] if len(rel.parts) > 1 else root.name


def collect_antigravity_records(directories, ledger):
    records, _, fingerprints = validate_ledger(ledger, allowed_lengths=(3,))
    for directory in directories:
        root = Path(directory)
        if not root.is_dir():
            raise ValueError(f'Antigravity directory missing: {root}')

        def walk_error(error):
            raise error

        for folder, subdirs, filenames in os.walk(root, onerror=walk_error):
            subdirs[:] = sorted(d for d in subdirs if str(Path(folder) / d) not in EXCLUDED)
            for filename in sorted(filenames):
                if filename != 'transcript.jsonl':
                    continue
                path = Path(folder) / filename
                stat = path.stat()
                fp = [stat.st_mtime_ns, stat.st_size]
                fp_key = str(path)
                if fingerprints.get(fp_key) == fp:
                    continue
                conv_id = conversation_id_for_transcript(root, path)
                if not conv_id:
                    raise ValueError(f'{path}: Missing conversation identifier')
                for number, row in read_rows(path):
                    try:
                        if not isinstance(row, dict):
                            raise ValueError('Expected a JSON object')
                        if not any(field in row for field in ANTIGRAVITY_TOKEN_FIELDS):
                            continue
                        tokens = sum(nonnegative_int(row.get(field, 0)) for field in ANTIGRAVITY_TOKEN_FIELDS)
                        step_index = nonnegative_int(row['step_index'])
                        created_raw = row['created_at']
                        timestamp(created_raw)
                        identity = [conv_id, str(step_index), created_raw]
                        key = json.dumps(identity, separators=(',', ':'), ensure_ascii=False)
                        records.setdefault(key, tokens)
                    except (ValueError, KeyError, TypeError) as error:
                        raise ValueError(f'{path}:{number}: {error}') from error
                fingerprints[fp_key] = fp
    return {'records': records, 'file_fingerprints': fingerprints}


def validate_codex_ledger(ledger):
    if not isinstance(ledger, dict) or not isinstance(ledger.get('threads'), dict):
        raise ValueError('Invalid Codex ledger structure')
    threads = {}
    for tid, entry in ledger['threads'].items():
        if not isinstance(tid, str) or not tid or not isinstance(entry, dict):
            raise ValueError('Invalid Codex thread entry')
        tok = nonnegative_int(entry['tokens'])
        day_str = entry['day']
        date.fromisoformat(day_str)
        after = bool(entry.get('after_cutoff', False))
        threads[tid] = {'tokens': tok, 'day': day_str, 'after_cutoff': after}
    max_turn_sec = nonnegative_int(ledger.get('max_turn_sec', CODEX_LONGEST_TURN_SEC_FLOOR))
    return threads, max(max_turn_sec, CODEX_LONGEST_TURN_SEC_FLOOR)


def collect_codex_sqlite(codex_dirs, ledger):
    threads, max_turn_sec = validate_codex_ledger(ledger)
    cutoff_unix = CODEX_CUTOFF.timestamp()
    for directory in codex_dirs:
        root = Path(directory)
        if not root.is_dir():
            raise ValueError(f'Codex directory missing: {root}')
        state_db = root / 'state_5.sqlite'
        if state_db.is_file():
            con = sqlite3.connect(f'file:{state_db}?mode=ro', uri=True)
            try:
                cursor = con.execute('SELECT id, created_at, updated_at, tokens_used FROM threads')
                for tid, created_at, updated_at, tokens_used in cursor:
                    if not isinstance(tid, str) or not tid:
                        continue
                    tok = int(tokens_used or 0)
                    if tok <= 0:
                        continue
                    ts = int(updated_at or created_at or 0)
                    if ts <= 0:
                        continue
                    day_str = local_day_from_unix(ts)
                    after = float(created_at or 0) > cutoff_unix
                    prev = threads.get(tid)
                    if prev is None:
                        threads[tid] = {'tokens': tok, 'day': day_str, 'after_cutoff': after}
                    else:
                        threads[tid] = {
                            'tokens': max(prev['tokens'], tok),
                            'day': day_str if tok > prev['tokens'] else prev['day'],
                            'after_cutoff': prev['after_cutoff'] or after,
                        }
            finally:
                con.close()
        hist_db = root / 'thread_history_1.sqlite'
        if hist_db.is_file():
            con = sqlite3.connect(f'file:{hist_db}?mode=ro', uri=True)
            try:
                row = con.execute('SELECT max(duration_ms) FROM thread_turns').fetchone()
                if row and row[0] is not None:
                    sec = int(round(float(row[0]) / 1000.0))
                    if sec > max_turn_sec:
                        max_turn_sec = sec
            finally:
                con.close()
    return {'threads': threads, 'max_turn_sec': max_turn_sec}


def compute_daily_milestones_and_velocity(claude_ledger, ag_ledger, codex_ledger, now_utc, every_hours):
    daily = defaultdict(int)
    record_days = claude_ledger.get('record_days') or {}
    for key, tok in claude_ledger['records'].items():
        day_str = record_days.get(key)
        if day_str:
            daily[day_str] += tok
    if ag_ledger is not None:
        for key, tok in ag_ledger['records'].items():
            _, _, created_raw = json.loads(key)
            daily[local_day_from_dt(timestamp(created_raw))] += tok
    if codex_ledger is not None:
        for entry in codex_ledger['threads'].values():
            daily[entry['day']] += entry['tokens']

    active_dates = sorted(date.fromisoformat(d) for d, v in daily.items() if v > 0)
    peak_daily = max([CODEX_PEAK_DAILY_FLOOR] + list(daily.values()))

    longest_streak = CODEX_LONGEST_STREAK_FLOOR
    cur = 0
    prev = None
    for d in active_dates:
        if prev is not None and (d - prev).days == 1:
            cur += 1
        else:
            cur = 1
        if cur > longest_streak:
            longest_streak = cur
        prev = d

    today_local = now_utc.astimezone(EDMONTON_TZ).date()
    date_set = set(active_dates)
    current_streak = 0
    cursor = today_local if today_local in date_set else (today_local - timedelta(days=1))
    while cursor in date_set:
        current_streak += 1
        cursor -= timedelta(days=1)

    trailing_7d = 0
    for offset in range(7):
        d_str = (today_local - timedelta(days=offset)).strftime('%Y-%m-%d')
        trailing_7d += daily.get(d_str, 0)
    today_tokens = daily.get(today_local.strftime('%Y-%m-%d'), 0)
    tok_per_sec = round(trailing_7d / (7 * 86400), 1) if trailing_7d > 0 else 0.0

    longest_turn = codex_ledger['max_turn_sec'] if codex_ledger is not None else CODEX_LONGEST_TURN_SEC_FLOOR
    milestones = {
        'peakDailyTokens': peak_daily,
        'longestRunningTurnSec': max(CODEX_LONGEST_TURN_SEC_FLOOR, longest_turn),
        'longestStreakDays': max(longest_streak, current_streak),
        'currentStreakDays': current_streak,
    }
    telemetry = {
        'trailing_7d_tokens': trailing_7d,
        'today_tokens': today_tokens,
        'tokens_per_sec': tok_per_sec,
        'sync_interval_sec': int(round(every_hours * 3600)),
        'max_bridge_sec': int(round(max(every_hours * 3600 * 3, 2700))),
    }
    return milestones, telemetry


def stage_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    return Path(name)


def stage_text(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    return Path(name)


MILESTONE_BILLION_RE = re.compile(r'\b(\d{3,})B\+')
SCALE_STREAK_RE = re.compile(r'(<p class="metric-value" id="scale-streak">)(\d+) Days(</p>)')
SCALE_PEAK_RE = re.compile(r'(<p class="metric-value" id="scale-peak">)([\d.]+)B(</p>)')


def sync_html_milestones(html_paths, output):
    """Monotonically sync integer-billion token badges & scale fallback tiles in static HTML."""
    floor_b = int(output['combined_total_tokens']) // 1_000_000_000
    summary = output.get('summary') or {}
    longest_streak = int(summary.get('longestStreakDays') or 0)
    peak_daily_b = float(summary.get('peakDailyTokens') or 0) / 1_000_000_000.0
    changed_paths = []

    for raw_path in html_paths:
        path = Path(raw_path)
        original = path.read_text(encoding='utf-8')
        updated = original
        if floor_b >= 100:
            updated = MILESTONE_BILLION_RE.sub(
                lambda m: f"{max(int(m.group(1)), floor_b)}B+",
                updated,
            )
        if longest_streak > 0:
            updated = SCALE_STREAK_RE.sub(
                lambda m: f"{m.group(1)}{max(int(m.group(2)), longest_streak)} Days{m.group(3)}",
                updated,
            )
        if peak_daily_b > 0:
            updated = SCALE_PEAK_RE.sub(
                lambda m: f"{m.group(1)}{max(float(m.group(2)), round(peak_daily_b, 2)):.2f}B{m.group(3)}",
                updated,
            )
        if updated != original:
            staged = stage_text(path, updated)
            try:
                os.replace(staged, path)
            finally:
                staged.unlink(missing_ok=True)
            changed_paths.append(path)
    return changed_paths


def refresh(
    claude_directories,
    ledger_path,
    out_path,
    antigravity_directories=(),
    antigravity_ledger_path=None,
    codex_directories=(),
    codex_ledger_path=None,
    next_update_at=None,
    every_hours=0.25,
    sync_html_paths=(),
):
    ledger_path, out_path = Path(ledger_path), Path(out_path)
    resolved_paths = [ledger_path.resolve(), out_path.resolve()]
    ag_ledger_path = Path(antigravity_ledger_path) if antigravity_ledger_path is not None else None
    cx_ledger_path = Path(codex_ledger_path) if codex_ledger_path is not None else None
    if ag_ledger_path is not None:
        resolved_paths.append(ag_ledger_path.resolve())
    if cx_ledger_path is not None:
        resolved_paths.append(cx_ledger_path.resolve())
    if len(set(resolved_paths)) != len(resolved_paths):
        raise ValueError('Ledger and output paths must all be distinct')
    if antigravity_directories and ag_ledger_path is None:
        raise ValueError('--antigravity-ledger is required when --antigravity-dirs is set')
    if codex_directories and cx_ledger_path is None:
        raise ValueError('--codex-ledger is required when --codex-dirs is set')
    if not math.isfinite(every_hours) or every_hours <= 0:
        raise ValueError('--every-hours must be positive and finite')

    claude_raw = json.loads(ledger_path.read_text(encoding='utf-8')) if ledger_path.exists() else {'records': {}}
    claude_ledger = collect_claude_records(claude_directories, claude_raw)

    if ag_ledger_path is not None:
        ag_raw = json.loads(ag_ledger_path.read_text(encoding='utf-8')) if ag_ledger_path.exists() else {'records': {}}
        ag_ledger = collect_antigravity_records(antigravity_directories, ag_raw)
    else:
        ag_ledger = None

    if cx_ledger_path is not None:
        cx_raw = json.loads(cx_ledger_path.read_text(encoding='utf-8')) if cx_ledger_path.exists() else {'threads': {}}
        codex_ledger = collect_codex_sqlite(codex_directories, cx_raw)
    else:
        codex_ledger = None

    generated = datetime.now(timezone.utc)
    next_update = timestamp(next_update_at) if next_update_at is not None else generated + timedelta(hours=every_hours)

    codex_since = (
        sum(e['tokens'] for e in codex_ledger['threads'].values() if e['after_cutoff'])
        if codex_ledger is not None
        else 0
    )
    codex_since_threads = (
        sum(1 for e in codex_ledger['threads'].values() if e['after_cutoff'])
        if codex_ledger is not None
        else 0
    )
    codex_total = CODEX_BASELINE_TOKENS + codex_since

    claude_since = sum(claude_ledger['records'].values())
    claude_total = CLAUDE_BASELINE_TOKENS + claude_since

    milestones, telemetry = compute_daily_milestones_and_velocity(
        claude_ledger, ag_ledger, codex_ledger, generated, every_hours
    )
    summary = {'lifetimeTokens': codex_total}
    summary.update(milestones)

    output = {
        'source': '3-engine local deduplicated ledger (Codex + Claude Code + Antigravity)',
        'updated_at': utc_iso(generated),
        'summary': summary,
        'codex': {
            'baseline_tokens': CODEX_BASELINE_TOKENS,
            'baseline_until': '2026-10-21T03:37:13Z',
            'since_tokens': codex_since,
            'since_threads': codex_since_threads,
            'total_tokens': codex_total,
        },
        'claude_code': {
            'baseline_tokens': CLAUDE_BASELINE_TOKENS,
            'baseline_until': '2026-04-24',
            'since_tokens': claude_since,
            'since_records': len(claude_ledger['records']),
            'total_tokens': claude_total,
        },
        'live_telemetry': telemetry,
    }
    if ag_ledger is not None:
        ag_tokens = sum(ag_ledger['records'].values())
        ag_convs = {json.loads(k)[0] for k in ag_ledger['records']}
        output['antigravity'] = {
            'total_tokens': ag_tokens,
            'records': len(ag_ledger['records']),
            'conversations': len(ag_convs),
        }
    else:
        ag_tokens = 0

    output['combined_total_tokens'] = codex_total + claude_total + ag_tokens
    output['generated_at'] = utc_iso(generated)
    output['next_update_at'] = utc_iso(next_update)

    staged = []
    targets = []
    try:
        staged.append(stage_json(ledger_path, claude_ledger))
        targets.append(ledger_path)
        if ag_ledger_path is not None:
            staged.append(stage_json(ag_ledger_path, ag_ledger))
            targets.append(ag_ledger_path)
        if cx_ledger_path is not None:
            staged.append(stage_json(cx_ledger_path, codex_ledger))
            targets.append(cx_ledger_path)
        staged.append(stage_json(out_path, output))
        targets.append(out_path)
        for src, dst in zip(staged, targets):
            os.replace(src, dst)
    finally:
        for path in staged:
            path.unlink(missing_ok=True)
    if sync_html_paths:
        sync_html_milestones(sync_html_paths, output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--claude-dirs', nargs='+', required=True)
    parser.add_argument('--ledger', required=True)
    parser.add_argument('--antigravity-dirs', nargs='*', default=[])
    parser.add_argument('--antigravity-ledger')
    parser.add_argument('--codex-dirs', nargs='*', default=[])
    parser.add_argument('--codex-ledger')
    parser.add_argument('--out', required=True)
    parser.add_argument('--next-update-at')
    parser.add_argument('--every-hours', type=float, default=0.25)
    parser.add_argument('--sync-html', nargs='*', default=[], help='static HTML files to sync monotonic token/streak badges')
    parser.add_argument('--exclude', nargs='*', default=[], help='directories to skip explicitly')
    args = parser.parse_args()
    EXCLUDED.update(str(Path(p).expanduser()) for p in args.exclude)
    try:
        result = refresh(
            args.claude_dirs,
            args.ledger,
            args.out,
            antigravity_directories=args.antigravity_dirs,
            antigravity_ledger_path=args.antigravity_ledger,
            codex_directories=args.codex_dirs,
            codex_ledger_path=args.codex_ledger,
            next_update_at=args.next_update_at,
            every_hours=args.every_hours,
            sync_html_paths=args.sync_html,
        )
    except (OSError, ValueError, KeyError, TypeError, OverflowError, sqlite3.Error) as error:
        print(f'Usage refresh failed: {error}', file=sys.stderr)
        return 1
    s = result['summary']
    lt = result['live_telemetry']
    print(
        f"combined {result['combined_total_tokens']} | "
        f"rate {lt['tokens_per_sec']} tok/s (7d {lt['trailing_7d_tokens']}) | "
        f"peakDay {s['peakDailyTokens']} | streak {s['longestStreakDays']}d"
    )
    return 0


if __name__ == '__main__':
    sys.exit(main())
