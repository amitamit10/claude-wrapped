import importlib.util
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

path = Path(__file__).resolve().parents[1] / 'scripts' / 'scan-extra-agents.py'
spec = importlib.util.spec_from_file_location('scanner', path)
scanner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scanner)

class ScannerTests(unittest.TestCase):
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
