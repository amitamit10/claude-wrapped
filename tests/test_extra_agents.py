import importlib.util
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

path = Path(__file__).resolve().parents[1] / 'scripts' / 'scan-extra-agents.py'
spec = importlib.util.spec_from_file_location('scanner', path)
scanner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scanner)

class ScannerTests(unittest.TestCase):
    def test_opencode_session_totals_not_assigned_to_one_year_when_spanning_years(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'opencode.db'
            c = sqlite3.connect(db)
            c.executescript('''CREATE TABLE session_v2 (id,parent_id,directory,model,tokens_input,tokens_output,tokens_reasoning,tokens_cache_read,tokens_cache_write,time_created,time_updated);
            CREATE TABLE session_message (id,session_id,type,time_created,data);
            INSERT INTO session_v2 VALUES ('s',NULL,'/tmp',NULL,100,10,0,0,0,1790000000000,1800000000000);''')
            c.commit(); c.close()
            result = scanner.Collector(2026)
            scanner.scan_opencode(result, str(db), 'oc', 'OpenCode')
            self.assertEqual(result.sources['oc']['tokens'], 0)

    def test_empty_antigravity_db_does_not_hide_summary_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / '.gemini' / 'antigravity' / 'conversations'
            folder.mkdir(parents=True)
            sqlite3.connect(folder / 'unreadable.db').close()
            with patch.dict(os.environ, {'HOME': tmp}):
                seen = scanner.scan_antigravity_dbs(scanner.Collector(2026))
            self.assertNotIn('unreadable', seen)

    def test_legacy_opencode_reads_user_text_from_parts(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'opencode.db'
            c = sqlite3.connect(db)
            c.executescript('''CREATE TABLE session (id,parent_id,directory,model,tokens_input,tokens_output,tokens_reasoning,tokens_cache_read,tokens_cache_write,time_created,time_updated);
            CREATE TABLE message (id,session_id,time_created,data);
            CREATE TABLE part (message_id,data);
            INSERT INTO session VALUES ('s',NULL,'/tmp',NULL,0,0,0,0,0,1790000000000,1790000000000);
            INSERT INTO message VALUES ('u','s',1790000000000,'{"role":"user"}');
            INSERT INTO part VALUES ('u','{"type":"text","text":"A real prompt"}');''')
            c.commit(); c.close()
            result = scanner.Collector(2026)
            scanner.scan_opencode(result, str(db), 'oc', 'OpenCode')
            self.assertEqual(result.sources['oc']['prompts'], 1)

    def test_antigravity_summary_does_not_invent_replies_or_duration(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'summary.db'
            c = sqlite3.connect(db)
            c.executescript('''CREATE TABLE conversation_summaries (conversation_id,preview,step_count,last_user_input_time,last_modified_time,workspace_uris);
            INSERT INTO conversation_summaries VALUES ('a','preview',100,'2026-06-01T12:00:00Z','2026-06-01T13:00:00Z',NULL);''')
            c.commit(); c.close()
            result = scanner.Collector(2026)
            scanner.scan_antigravity_summaries(result, set(), str(db))
            self.assertEqual(result.sources['antigravity']['prompts'], 1)
            self.assertEqual(result.sources['antigravity']['replies'], 0)
            self.assertEqual(result.sources['antigravity']['activeMs'], 0)

    def test_codex_cumulative_tokens_are_anchored_before_requested_year(self):
        with tempfile.NamedTemporaryFile(mode='w', suffix='.jsonl') as f:
            for timestamp, inputs, outputs in [('2025-12-31T20:00:00Z', 1000, 100), ('2026-01-01T10:00:00Z', 1100, 120)]:
                f.write(json.dumps({'timestamp': timestamp, 'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {'total_token_usage': {'input_tokens': inputs, 'cached_input_tokens': 0, 'output_tokens': outputs}}}}) + '\n')
            f.flush()
            result = scanner.parse_one_codex_file(f.name, 2026)
            self.assertEqual(result.sources['codex']['tokens'], 120)

    def test_protobuf_unicode_string(self):
        raw = 'שלום עולם'.encode()
        self.assertEqual(scanner.decode_pb(bytes([10, len(raw)]) + raw), [(1, 's', 'שלום עולם')])

    def test_opencode_legacy_unique_messages(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'opencode.db'
            c = sqlite3.connect(db)
            c.executescript('''CREATE TABLE session_v2 (id, parent_id, directory, model, tokens_input, tokens_output, tokens_reasoning, tokens_cache_read, tokens_cache_write, time_created, time_updated);
                CREATE TABLE session_message (id, session_id, type, time_created, data);
                CREATE TABLE message (id, session_id, time_created, data);
                INSERT INTO session_v2 VALUES ('s',NULL,'/tmp/proj',NULL,0,0,0,0,0,1790000000000,1790000000000);
                INSERT INTO session_message VALUES ('m','s','user',1790000000000,'{"text":"hello"}');
                INSERT INTO message VALUES ('m','s',1790000000000,'{"role":"user","text":"hello"}');
                INSERT INTO message VALUES ('old','s',1790000001000,'{"role":"assistant","modelID":"m","tokens":{"input":20,"output":4,"cache":{"read":6}}}');''')
            c.commit(); c.close()
            collector = scanner.Collector(2026)
            scanner.scan_opencode(collector, str(db), 'test', 'Test')
            self.assertEqual(collector.sources['test']['prompts'], 1)
            self.assertEqual(collector.sources['test']['tokens'], 30)

    def test_hermes_reasoning_is_part_of_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'hermes.db'
            c = sqlite3.connect(db)
            c.executescript('''CREATE TABLE sessions (id,source,parent_session_id,model,started_at,ended_at,message_count,input_tokens,output_tokens,cache_read_tokens,cache_write_tokens,cwd);
            CREATE TABLE session_model_usage (session_id,model,input_tokens,output_tokens,cache_read_tokens,cache_write_tokens,reasoning_tokens,api_call_count,first_seen);
            CREATE TABLE messages (session_id,role,content,tool_calls,tool_name,timestamp);
            INSERT INTO sessions VALUES ('s','tui',NULL,'m',1790000000,1790000010,1,10,20,0,0,'/tmp');
            INSERT INTO session_model_usage VALUES ('s','m',10,20,0,0,8,1,1790000000);''')
            c.commit(); c.close()
            collector = scanner.Collector(2026)
            scanner.scan_hermes_db(collector, str(db), 'hermes', 'Hermes')
            self.assertEqual(collector.sources['hermes']['tokens'], 30)

    def test_combined_without_claude_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            folder = home / '.codex' / 'sessions' / '2026' / '06' / '01'
            folder.mkdir(parents=True)
            rows = [
                {'timestamp': '2026-06-01T12:00:00Z', 'type': 'session_meta', 'payload': {'cwd': '/tmp/example'}},
                {'timestamp': '2026-06-01T12:00:01Z', 'type': 'event_msg', 'payload': {'type': 'user_message', 'message': 'hello there'}},
                {'timestamp': '2026-06-01T12:00:02Z', 'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {'total_token_usage': {'input_tokens': 100, 'cached_input_tokens': 20, 'output_tokens': 10}}}},
            ]
            (folder / 'rollout-example.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))
            out = home / 'out'
            env = dict(os.environ, HOME=tmp)
            env.pop('CLAUDE_CONFIG_DIR', None)
            subprocess.run(['node', str(path.parent / 'wrapped.mjs'), '--all-agents', '--no-open', '--year', '2026', '--out', str(out)], env=env, check=True, capture_output=True)
            data = json.loads((out / 'claude-wrapped-2026.json').read_text())
            self.assertEqual(data['totals']['prompts'], 1)
            self.assertEqual([s['id'] for s in data['sources']], ['codex'])
            self.assertTrue(data['coverage']['partial'])
            self.assertIsNone(data['value'])

    def test_combined_does_not_guess_replies_from_aggregate_message_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            claude = home / '.claude'
            (claude / 'projects').mkdir(parents=True)
            (claude / 'stats-cache.json').write_text(json.dumps({'dailyActivity': [{'date': '2026-06-02', 'messageCount': 100, 'sessionCount': 1}]}))
            folder = home / '.codex' / 'sessions'
            folder.mkdir(parents=True)
            (folder / 'rollout-example.jsonl').write_text(json.dumps({'timestamp': '2026-06-01T12:00:01Z', 'type': 'event_msg', 'payload': {'type': 'user_message', 'message': 'hello'}}) + '\n')
            env = dict(os.environ, HOME=tmp)
            env.pop('CLAUDE_CONFIG_DIR', None)
            out = home / 'out'
            subprocess.run(['node', str(path.parent / 'wrapped.mjs'), '--all-agents', '--no-open', '--year', '2026', '--out', str(out)], env=env, check=True, capture_output=True)
            data = json.loads((out / 'claude-wrapped-2026.json').read_text())
            self.assertEqual(data['totals']['replies'], 0)

    def test_remote_snapshot_deduplicates_profiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            hermes = home / '.hermes'
            profile = hermes / 'profiles' / 'team'
            profile.mkdir(parents=True)
            for db in (hermes / 'state.db', profile / 'state.db'):
                conn = sqlite3.connect(db)
                conn.executescript('''CREATE TABLE sessions (id,source,parent_session_id,model,started_at,ended_at,message_count,input_tokens,output_tokens,cache_read_tokens,cache_write_tokens,cwd);
                CREATE TABLE session_model_usage (session_id,model,input_tokens,output_tokens,cache_read_tokens,cache_write_tokens,reasoning_tokens,api_call_count,first_seen);
                CREATE TABLE messages (session_id,role,content,tool_calls,tool_name,timestamp);
                INSERT INTO sessions VALUES ('duplicate','tui',NULL,'m',1790000000,NULL,1,0,0,0,0,NULL);
                INSERT INTO messages VALUES ('duplicate','user','hello',NULL,NULL,1790000000);''')
                if db == profile / 'state.db':
                    conn.execute("INSERT INTO sessions VALUES ('unique','tui',NULL,'m',1790000001,NULL,0,0,0,0,0,NULL)")
                conn.commit(); conn.close()
            opencode = home / '.local' / 'share' / 'opencode' / 'opencode.db'
            opencode.parent.mkdir(parents=True)
            conn = sqlite3.connect(opencode)
            conn.executescript('CREATE TABLE session_v2 (id); CREATE TABLE session_message (id); CREATE TABLE message (id);')
            conn.close()
            bindir = home / 'bin'
            bindir.mkdir()
            ssh = bindir / 'ssh'
            ssh.write_text('#!/bin/sh\nfor last do :; done\nexec sh -c "$last"\n')
            ssh.chmod(0o755)
            env = dict(os.environ, HOME=tmp, WRAPPED_SSH_HOST='fixture', PATH=str(bindir) + os.pathsep + os.environ['PATH'])
            env.pop('WRAPPED_HERMES_HOME', None)
            env.pop('WRAPPED_OPENCODE_DB', None)
            subprocess.run(['python3', str(path.parent / 'refresh-vps-snapshots.py')], env=env, check=True, capture_output=True)
            snap = sqlite3.connect(home / '.cache' / 'claude-wrapped' / 'hermes_vps_slim.db')
            self.assertEqual(snap.execute('SELECT count(*) FROM sessions').fetchone()[0], 2)
            self.assertEqual(snap.execute('SELECT count(*) FROM messages').fetchone()[0], 1)
            snap.close()

if __name__ == '__main__': unittest.main()
