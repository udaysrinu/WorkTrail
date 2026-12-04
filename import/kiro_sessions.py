#!/usr/bin/env python3
"""Read-only: Kiro CLI conversations (`kiro-cli chat`) as tracker turns, in the turn shape refresh.py digest() uses.

Source: <TRACKER_KIRO_DB, default ~/Library/Application Support/kiro-cli/data.sqlite3>, table conversations_v2
(key = the workspace dir the chat ran in, value = the conversation JSON whose `history` holds one user/assistant exchange per entry).
The DB is opened read-only and backed up into an in-memory copy (so nothing of it, auth tokens in auth_kv included, is ever
written to disk); only conversations_v2 is read. A row that doesn't parse is skipped and counted (conversations.skipped).
Not read: the `history` file next to the DB (the shell-command log of Kiro's terminal integration, not chat) and the Kiro IDE
(its globalStorage/kiro.kiroagent and state.vscdb hold settings and UI state, no agent conversations).
Turn times are aware datetimes in UTC; refresh.py moves them to the home's zone.

usage: python3 -I kiro_sessions.py [--db PATH]     prints one line per conversation
       python3 -I kiro_sessions.py --selftest
"""
import datetime as dt, json, os, re, shutil, sqlite3, sys, tempfile, time, urllib.parse
os.umask(0o077)  # owner-only: every file and dir this creates is 0600/0700, and child processes inherit it

UTC = dt.timezone.utc
DB = os.path.expanduser(os.environ.get('TRACKER_KIRO_DB') or '~/Library/Application Support/kiro-cli/data.sqlite3')
IDS = re.compile(r'https?://[^\s"\'<>)\]]+')  # as refresh.py


def clip(s, n):
    s = re.sub(r'\s+', ' ', s or '').strip()
    return s if len(s) <= n else s[:n] + ' …'


def when(user, meta):
    ts = user.get('timestamp')
    if isinstance(ts, str) and ts:
        try:  # 'Z' and more than 6 fraction digits break fromisoformat on older Pythons
            ts = re.sub(r'(\.\d{6})\d+', r'\1', ts.replace('Z', '+00:00'))
            return dt.datetime.fromisoformat(ts).astimezone(UTC)
        except ValueError:
            pass
    ms = (meta or {}).get('request_start_timestamp_ms')
    return dt.datetime.fromtimestamp(ms / 1000, UTC) if ms else None


def turns_of(history):
    """One turn per user Prompt: the ask, the last assistant text before the next Prompt, ids from its tool-call args.
    `i` = the ask's time in ms (the delta offset unit: history indexes shift when Kiro trims or compacts a chat).
    Tool results and cancelled tool uses stay on the turn; entries of an unexpected shape are skipped."""
    turns, cur = [], None
    for e in history:
        if not isinstance(e, dict):
            continue
        u, a = e.get('user'), e.get('assistant')
        u, a = u if isinstance(u, dict) else {}, a if isinstance(a, dict) else {}
        content = u.get('content') if isinstance(u.get('content'), dict) else {}
        pr = content.get('Prompt') if isinstance(content.get('Prompt'), dict) else {}
        p = pr.get('prompt')
        if isinstance(p, str) and p.strip():
            t = when(u, e.get('request_metadata') if isinstance(e.get('request_metadata'), dict) else None)
            if t:
                cur = dict(t=t, kind='ask', ask=clip(p, 600), reply='', ids=set(), i=int(t.timestamp() * 1000))
                turns.append(cur)
        if cur is None:
            continue
        for x in (a.get('Response'), a.get('ToolUse')):
            if not isinstance(x, dict):
                continue
            if isinstance(x.get('content'), str) and x['content'].strip():
                cur['reply'] = x['content']
            for tu in x.get('tool_uses') if isinstance(x.get('tool_uses'), list) else []:
                if isinstance(tu, dict):
                    cur['ids'].update(IDS.findall(json.dumps(tu.get('args') or {}, ensure_ascii=False)[:4000]))
    return turns


def conversations(db=None):
    """[dict(tool='kiro', cid, workspace, updated (epoch s), end (last ask ms + 1), turns)], one per conversation id.
    A conversation saved under two workspace keys (resumed elsewhere, or compacted) keeps the most recently updated copy."""
    db = db or DB
    conversations.skipped = 0
    if not os.path.exists(db):
        return []
    try:
        src = sqlite3.connect(f'file:{urllib.parse.quote(db)}?mode=ro', uri=True)
        mem = sqlite3.connect(':memory:')
        deadline = time.time() + 60  # a DB Kiro keeps locked must not stall the refresh: backup() otherwise retries forever

        def guard(status, remaining, total):
            if time.time() > deadline:
                raise TimeoutError('Kiro DB stayed locked for 60 s')
        src.backup(mem, pages=256, progress=guard); src.close()
        try:
            rows = mem.execute('SELECT key, conversation_id, value, updated_at FROM conversations_v2').fetchall()
        except sqlite3.OperationalError:
            rows = []  # an older Kiro without conversations_v2
        mem.close()
    except (sqlite3.DatabaseError, TimeoutError) as e:  # locked, torn or not a database: the source fails loudly, the other sources still run
        raise RuntimeError(f'Kiro DB unreadable ({db}): {e}')
    best = {}
    for ws, cid, val, upd in rows:
        try:
            v = json.loads(val)
            h = v.get('history') if isinstance(v, dict) else None
            if not isinstance(h, list) or not isinstance(cid, str):
                raise ValueError('no history list')
        except (ValueError, TypeError):
            conversations.skipped += 1; continue
        if cid not in best or (upd or 0) > (best[cid][1] or 0):
            best[cid] = (ws, upd, h)
    out = []
    for cid, (ws, upd, h) in sorted(best.items(), key=lambda kv: kv[1][1] or 0):
        ts = turns_of(h)
        out.append(dict(tool='kiro', cid=cid, workspace=ws if isinstance(ws, str) else None, updated=(upd or 0) / 1000,
                        end=(ts[-1]['i'] + 1) if ts else 0, turns=ts))
    return out


def selftest():
    tmp = tempfile.mkdtemp()
    try:
        db = os.path.join(tmp, 'data.sqlite3')
        con = sqlite3.connect(db)
        con.execute('CREATE TABLE conversations_v2 (key TEXT, conversation_id TEXT, value TEXT, created_at INTEGER, updated_at INTEGER)')
        con.execute('CREATE TABLE auth_kv (key TEXT, value TEXT)')
        con.execute("INSERT INTO auth_kv VALUES ('token', 'never-read')")
        prompt = lambda s, ts: dict(user=dict(content=dict(Prompt=dict(prompt=s)), timestamp=ts), assistant={})
        pr = 'https://github.com/example-org/widgets/pull/7'
        h = [dict(prompt('open a PR for the fix', '2026-11-20T10:00:00+01:00'),
                  assistant=dict(ToolUse=dict(content='Opening.', tool_uses=[dict(name='execute_bash', args=dict(command=f'gh pr view {pr}'))]))),
             dict(user=dict(content=dict(ToolUseResults=dict())), assistant=dict(Response=dict(content='Opened the PR.'))),
             dict(user=dict(content=dict(CancelledToolUses=dict())), assistant={}),
             dict(user=dict(content=dict(Prompt=dict(prompt='now check the CI run'))), request_metadata=dict(request_start_timestamp_ms=int(dt.datetime(2026, 11, 20, 9, 40, tzinfo=UTC).timestamp() * 1000)),
                  assistant=dict(Response=dict(content='Checked.')))]
        con.execute('INSERT INTO conversations_v2 VALUES (?,?,?,?,?)', ('/srv/work/proj', 'c1', json.dumps(dict(history=h)), 1, 1763616000000))
        con.execute('INSERT INTO conversations_v2 VALUES (?,?,?,?,?)', ('/home/me', 'c1', json.dumps(dict(history=h[:1])), 1, 1763610000000))
        con.execute('INSERT INTO conversations_v2 VALUES (?,?,?,?,?)', ('/x', 'bad', 'not json', 1, 2))
        con.commit(); con.close()
        cs = conversations(db)
        assert [c['cid'] for c in cs] == ['c1'] and cs[0]['workspace'] == '/srv/work/proj' and conversations.skipped == 1, cs
        t1, t2 = cs[0]['turns']
        assert (t1['i'], t1['ask'], t1['reply'], t1['ids'], t1['t'].strftime('%Y-%m-%d %H:%M %z')) == (
            int(t1['t'].timestamp() * 1000), 'open a PR for the fix', 'Opened the PR.', {pr}, '2026-11-20 09:00 +0000'), t1
        assert t2['t'] == dt.datetime(2026, 11, 20, 9, 40, tzinfo=UTC) and t2['reply'] == 'Checked.' and cs[0]['end'] == t2['i'] + 1, t2
        assert when(dict(timestamp='2026-11-20T04:30:00.123456789Z'), None) == dt.datetime(2026, 11, 20, 4, 30, 0, 123456, tzinfo=UTC)
        assert turns_of(['junk', dict(user='x', assistant=None)]) == [], 'odd entries are skipped'
        assert conversations(os.path.join(tmp, 'missing.sqlite3')) == []
        print('selftest ok')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    if '--selftest' in sys.argv:
        selftest()
    else:
        for c in conversations(sys.argv[sys.argv.index('--db') + 1] if '--db' in sys.argv else None):
            ts = c['turns']
            print(c['cid'][:8], c['workspace'], len(ts), 'asks', ts[0]['t'].strftime('%Y-%m-%d') if ts else '-', ts[-1]['t'].strftime('%Y-%m-%d') if ts else '-')
