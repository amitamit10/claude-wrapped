#!/usr/bin/env python3
"""Refresh only Wrapped's required tables from the user's VPS over SSH."""
import os
import shlex
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

host = os.environ.get('WRAPPED_SSH_HOST')
if not host or host.startswith('-'):
    raise SystemExit('Set WRAPPED_SSH_HOST to the SSH host to refresh.')
hermes_home = os.environ.get('WRAPPED_HERMES_HOME', '~/.hermes')
opencode_db = os.environ.get('WRAPPED_OPENCODE_DB', '~/.local/share/opencode/opencode.db')
cache = Path.home() / '.cache' / 'claude-wrapped'
cache.mkdir(mode=0o700, parents=True, exist_ok=True)
os.chmod(cache, 0o700)
remote = r'''import atexit,glob,sqlite3,sys,tempfile,os,shutil
kind=sys.argv[1]
hermes_home=os.path.expanduser(sys.argv[2]); opencode_db=os.path.expanduser(sys.argv[3])
paths=[os.path.join(hermes_home,'state.db')]+sorted(glob.glob(os.path.join(hermes_home,'profiles/*/state.db'))) if kind=='hermes' else [opencode_db]
tables={'sessions':'id,source,parent_session_id,model,started_at,ended_at,message_count,input_tokens,output_tokens,cache_read_tokens,cache_write_tokens,cwd', 'session_model_usage':'session_id,model,input_tokens,output_tokens,cache_read_tokens,cache_write_tokens,reasoning_tokens,api_call_count,first_seen', 'messages':'session_id,role,content,tool_calls,tool_name,timestamp'} if kind=='hermes' else {'session_v2':'*','session':'*','session_message':'*','message':'*','part':'*'}
tmp=tempfile.NamedTemporaryFile(prefix='wrapped-',delete=False); name=tmp.name; tmp.close(); os.chmod(name,0o600)
atexit.register(lambda: os.path.exists(name) and os.unlink(name))
dest=sqlite3.connect(name)
seen=set()
seen_sessions=set()
for path in paths:
 src=sqlite3.connect('file:'+path+'?mode=ro',uri=True); src.execute('BEGIN')
 current_ids=set(row[0] for row in src.execute('select id from sessions')) if kind=='hermes' else set()
 duplicate_ids=current_ids & seen_sessions
 for table,cols in tables.items():
  if not src.execute("select 1 from sqlite_master where type='table' and name=?",(table,)).fetchone(): continue
  cur=src.execute('select '+cols+' from '+table); names=[x[0] for x in cur.description]
  if table not in seen:
   dest.execute('create table "'+table+'" ('+','.join('"'+n+'"' for n in names)+')'); seen.add(table)
  rows=(row for row in cur if not duplicate_ids or row[names.index('id' if table=='sessions' else 'session_id')] not in duplicate_ids) if kind=='hermes' else cur
  dest.executemany('insert into "'+table+'" values ('+','.join('?' for _ in names)+')',rows)
 seen_sessions.update(current_ids)
 src.close()
dest.commit(); dest.close()
try:
 with open(name,'rb') as f: shutil.copyfileobj(f,sys.stdout.buffer)
finally: os.unlink(name)
'''
for kind, filename in [('hermes', 'hermes_vps_slim.db'), ('opencode', 'opencode_vps.db')]:
    fd, tmp = tempfile.mkstemp(prefix='.wrapped-', dir=cache)
    try:
        with os.fdopen(fd, 'wb') as f:
            command = ' '.join(shlex.quote(x) for x in ['python3', '-c', remote, kind, hermes_home, opencode_db])
            result = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', host, command], stdout=f, timeout=180)
        if result.returncode: raise RuntimeError(f'{kind}: SSH snapshot failed ({result.returncode})')
        db = sqlite3.connect(f'file:{tmp}?mode=ro', uri=True)
        if db.execute('pragma quick_check').fetchone()[0] != 'ok': raise RuntimeError(f'{kind}: invalid snapshot')
        db.close(); os.chmod(tmp, 0o600); os.replace(tmp, cache / filename)
        print(f'{kind}: refreshed', file=sys.stderr)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
