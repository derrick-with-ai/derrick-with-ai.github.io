"""Offline regression tests for live 3-engine usage & dynamic daily milestones."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import refresh_usage as usage


class RefreshUsageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.logs = self.root / 'logs'
        self.logs.mkdir()
        self.ag_brain = self.root / 'brain'
        self.ag_brain.mkdir()
        self.codex_dir = self.root / 'codex'
        self.codex_dir.mkdir()
        self.ledger = self.root / 'claude_ledger.json'
        self.ag_ledger = self.root / 'antigravity_ledger.json'
        self.cx_ledger = self.root / 'codex_ledger.json'
        self.out = self.root / 'usage.json'

    def row(self, identity='a', when='2026-12-06T18:00:00Z', tokens=None):
        return {
            'type': 'assistant',
            'timestamp': when,
            'requestId': 'request',
            'message': {
                'id': identity,
                'usage': tokens if tokens is not None else dict(zip(usage.CLAUDE_TOKEN_FIELDS, [1, 2, 3, 4])),
            },
        }

    def ag_row(self, step_index=1, when='2026-12-07T18:00:00Z', tokens=None):
        base = {'type': 'PLANNER_RESPONSE', 'step_index': step_index, 'created_at': when}
        base.update(tokens if tokens is not None else {'input_tokens': 10, 'output_tokens': 5, 'cache_read_tokens': 25})
        return base

    def write(self, rows, name='session.jsonl'):
        (self.logs / name).write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')

    def write_ag(self, conv_id, rows, filename='transcript.jsonl'):
        target = self.ag_brain / conv_id / '.system_generated' / 'logs' / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
        return target

    def write_codex_sqlite(self, threads, max_duration_ms=100_000_000):
        state_db = self.codex_dir / 'state_5.sqlite'
        con = sqlite3.connect(state_db)
        con.execute('CREATE TABLE IF NOT EXISTS threads (id TEXT PRIMARY KEY, created_at INTEGER, updated_at INTEGER, tokens_used INTEGER)')
        con.execute('DELETE FROM threads')
        con.executemany('INSERT INTO threads VALUES (?, ?, ?, ?)', threads)
        con.commit()
        con.close()

        hist_db = self.codex_dir / 'thread_history_1.sqlite'
        con2 = sqlite3.connect(hist_db)
        con2.execute('CREATE TABLE IF NOT EXISTS thread_turns (turn_id TEXT, duration_ms INTEGER)')
        con2.execute('DELETE FROM thread_turns')
        con2.execute('INSERT INTO thread_turns VALUES (?, ?)', ('t1', max_duration_ms))
        con2.commit()
        con2.close()

    def refresh(self, with_ag=True, with_codex=True, **kwargs):
        return usage.refresh(
            [self.logs],
            self.ledger,
            self.out,
            antigravity_directories=[self.ag_brain] if with_ag else (),
            antigravity_ledger_path=self.ag_ledger if with_ag else None,
            codex_directories=[self.codex_dir] if with_codex else (),
            codex_ledger_path=self.cx_ledger if with_codex else None,
            **kwargs,
        )

    def test_three_engine_live_totals_and_dynamic_milestones(self):
        self.write([self.row('c1', '2026-12-06T18:00:00Z', {'input_tokens': 3_000_000_000})])
        self.write_ag('ag1', [self.ag_row(1, '2026-12-07T18:00:00Z', {'input_tokens': 500})])
        before_ts = int(datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc).timestamp())
        after_ts = int(datetime(2026, 12, 6, 19, 0, tzinfo=timezone.utc).timestamp())
        self.write_codex_sqlite([
            ('old-thread', before_ts, before_ts, 999_999),  # before Oct 21 cutoff -> not added to baseline
            ('new-thread', after_ts, after_ts, 2_000_000_000),  # after Oct 21 cutoff -> added + combined on Dec 6!
        ], max_duration_ms=108_000_000)

        res = self.refresh()
        self.assertEqual(res['codex']['since_tokens'], 2_000_000_000)
        self.assertEqual(res['codex']['total_tokens'], usage.CODEX_BASELINE_TOKENS + 2_000_000_000)
        # Dec 6 combined peak = 3B Claude + 2B Codex = 5B (> 2.17B floor)
        self.assertEqual(res['summary']['peakDailyTokens'], 5_000_000_000)
        # 108,000,000 ms = 108,000 sec (> 96,850 floor)
        self.assertEqual(res['summary']['longestRunningTurnSec'], 108_000)
        self.assertEqual(
            res['combined_total_tokens'],
            (usage.CODEX_BASELINE_TOKENS + 2_000_000_000)
            + (usage.CLAUDE_BASELINE_TOKENS + 3_000_000_000)
            + 500,
        )

    def test_codex_ledger_is_monotonic_and_retains_pruned_threads(self):
        after_ts = int(datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc).timestamp())
        self.write_codex_sqlite([('t-grow', after_ts, after_ts, 1000)])
        self.write([self.row()])
        self.assertEqual(self.refresh()['codex']['since_tokens'], 1000)
        # Thread grows to 2500, plus a second thread appears
        self.write_codex_sqlite([('t-grow', after_ts, after_ts, 2500), ('t-2', after_ts, after_ts, 500)])
        self.assertEqual(self.refresh()['codex']['since_tokens'], 3000)
        # Even if SQLite is wiped empty, monotonic ledger retains 3000
        self.write_codex_sqlite([])
        self.assertEqual(self.refresh()['codex']['since_tokens'], 3000)

    def test_antigravity_ignores_transcript_full_and_retains_deleted(self):
        self.write([self.row()])
        p = self.write_ag('conv-1', [self.ag_row(1, '2026-12-01T10:00:00Z')], filename='transcript.jsonl')
        self.write_ag('conv-1', [self.ag_row(1, '2026-12-01T10:00:00Z')], filename='transcript_full.jsonl')
        self.assertEqual(self.refresh()['antigravity']['total_tokens'], 40)
        p.unlink()
        self.assertEqual(self.refresh()['antigravity']['total_tokens'], 40)

    def test_fifteen_minute_default_schedule_and_live_telemetry(self):
        self.write([self.row()])
        res = self.refresh(with_ag=False, with_codex=False)
        self.assertEqual(
            usage.timestamp(res['next_update_at']) - usage.timestamp(res['generated_at']),
            timedelta(minutes=15),
        )
        self.assertIn('live_telemetry', res)
        self.assertEqual(res['live_telemetry']['sync_interval_sec'], 900)

    def test_sync_html_milestones_is_monotonic_and_preserves_decimals(self):
        idx = self.root / 'index.html'
        har = self.root / 'harness.html'
        idx.write_text(
            '<meta name="description" content="249B+ recorded tokens · 102.67B Codex · 15.89B Claude.">\n'
            '<p class="metric-value" id="scale-peak">6.54B</p>\n'
            '<p class="metric-value" id="scale-streak">78 Days</p>\n'
            "display.textContent = '249B+';\n",
            encoding='utf-8',
        )
        har.write_text('<a href="index.html">228B+ Token Ledger</a>\n', encoding='utf-8')
        changed = usage.sync_html_milestones(
            [idx, har],
            {
                'combined_total_tokens': 250_196_072_284,
                'summary': {'longestStreakDays': 79, 'peakDailyTokens': 6_540_898_241},
            },
        )
        self.assertEqual(len(changed), 2)
        self.assertIn('250B+ recorded tokens · 102.67B Codex · 15.89B Claude.', idx.read_text(encoding='utf-8'))
        self.assertIn('<p class="metric-value" id="scale-streak">79 Days</p>', idx.read_text(encoding='utf-8'))
        self.assertIn("display.textContent = '250B+';", idx.read_text(encoding='utf-8'))
        self.assertIn('250B+ Token Ledger', har.read_text(encoding='utf-8'))
        # Re-running with lower/same values must be a no-op (monotonic)
        changed_again = usage.sync_html_milestones(
            [idx, har],
            {
                'combined_total_tokens': 240_000_000_000,
                'summary': {'longestStreakDays': 75, 'peakDailyTokens': 5_000_000_000},
            },
        )
        self.assertEqual(changed_again, [])


if __name__ == '__main__':
    unittest.main()
