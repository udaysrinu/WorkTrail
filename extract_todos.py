#!/usr/bin/env python3
"""Every session task of this home's Claude Code transcripts as import rows: TaskCreate / TaskUpdate (task tools) and TodoWrite
(the older todo tool) calls with their times. Done tasks become done rows (todo:<session>:<n>), pending ones of a session active
in the last 3 days open rows; a task deleted in its session, or left pending in an older one, becomes a tombstone that drops an
open copy imported earlier (never creates one). A full rebuild each run (seconds); the import dedupes.
usage: python3 -I extract_todos.py out.jsonl        python3 -I extract_todos.py --selftest
"""
import datetime as dt, glob, importlib.util, json, os, re, shutil, sys, tempfile
os.umask(0o077)  # owner-only: every file and dir this creates is 0600/0700, and child processes inherit it
_tm = importlib.util.spec_from_file_location('todo_lib', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'todo.py'))
TM = importlib.util.module_from_spec(_tm); _tm.loader.exec_module(TM)  # scrub_secrets(), in_home(), label(), the home's zone (todo.py)

ROOT = os.path.join(os.path.expanduser(os.environ.get('CLAUDE_CONFIG_DIR') or '~/.claude'), 'projects')
AUTO = re.compile(r'^(Review this change for security|You are a security expert|You previously flagged these candidate vulnerabilities)')
loc = lambda s: dt.datetime.fromisoformat(s.replace('Z', '+00:00')).astimezone(TM.zone(TM.DIR)).strftime('%Y-%m-%d %H:%M') if s else None


def texts(content):
    if isinstance(content, str):
        return content
    return ' '.join(c.get('text', '') for c in content or [] if isinstance(c, dict) and c.get('type') == 'text')


def extract(path):
    """(first ask, last time, tasks no -> task) of one transcript."""
    tasks, pending, first_ask, t1, seq = {}, {}, None, None, 0
    new = lambda n, subject, tt, tool: dict(task_no=n, subject=subject, description='', status='pending', created_at=loc(tt), completed_at=None, tool=tool)
    for raw in open(path, errors='replace'):
        try:
            m = json.loads(raw)
        except ValueError:
            continue
        t = m.get('timestamp')
        t1 = t or t1
        c = (m.get('message') or {}).get('content')
        if m.get('type') == 'user' and first_ask is None:
            s = texts(c).strip()
            if s and not s.startswith('<') and 'session is being continued' not in s:
                first_ask = s
        for b in c if isinstance(c, list) else []:
            if not isinstance(b, dict):
                continue
            if b.get('type') == 'tool_use' and b.get('name') in ('TaskCreate', 'TaskUpdate', 'TodoWrite'):
                inp = {k: TM.scrub_secrets(v) if k in ('subject', 'description') else v for k, v in (b.get('input') or {}).items()}
                if isinstance(inp.get('todos'), list):  # task text loses pasted secrets before it is kept anywhere
                    inp['todos'] = [dict(td, content=TM.scrub_secrets(td.get('content'))) if isinstance(td, dict) else td for td in inp['todos']]
                pending[b.get('id')] = (b['name'], inp, t)
            elif b.get('type') == 'tool_result' and b.get('tool_use_id') in pending:
                name, inp, tt = pending.pop(b['tool_use_id'])
                res = b['content'] if isinstance(b.get('content'), str) else texts(b.get('content'))
                if b.get('is_error') or 'denied' in (res or '').lower()[:80]:
                    continue
                if name == 'TaskCreate' and (mm := re.search(r'Task #(\d+) created', res or '')):
                    tasks[int(mm[1])] = dict(new(int(mm[1]), inp.get('subject', ''), tt, 'task'), description=inp.get('description', ''))
                elif name == 'TaskUpdate':
                    try:
                        n = int(str(inp.get('taskId', '')).lstrip('#'))
                    except ValueError:
                        continue
                    k = tasks.setdefault(n, new(n, '', tt, 'task'))
                    for f in ('status', 'subject', 'description'):
                        if inp.get(f):
                            k[f] = inp[f]
                    if inp.get('status') == 'completed':
                        k['completed_at'] = loc(tt)
                elif name == 'TodoWrite':
                    keep = {(td.get('content') or '').strip() for td in inp.get('todos') or [] if isinstance(td, dict)}
                    for x in tasks.values():  # a snapshot replaces the list: an unfinished task left out of it was removed
                        if x['tool'] == 'todowrite' and x['subject'] not in keep and x['status'] != 'completed':
                            x['status'] = 'deleted'
                    for td in inp.get('todos') or []:
                        key = (td.get('content') or '').strip() if isinstance(td, dict) else ''
                        if not key:
                            continue
                        hit = next((x for x in tasks.values() if x['tool'] == 'todowrite' and x['subject'] == key), None)
                        if not hit:
                            seq += 1
                            hit = tasks[10000 + seq] = new(10000 + seq, key, tt, 'todowrite')
                        if td.get('status') and td['status'] != hit['status']:
                            hit['status'] = td['status']
                            if td['status'] == 'completed':
                                hit['completed_at'] = loc(tt)
    return first_ask, loc(t1), tasks


def main(out):
    files = sorted(f for d in (sorted(os.listdir(ROOT)) if os.path.isdir(ROOT) else []) if TM.in_home(d)
                   for f in glob.glob(os.path.join(glob.escape(ROOT), glob.escape(d), '*.jsonl')))
    recent = TM.ts(TM.now() - dt.timedelta(days=3))
    n = 0
    with open(out, 'w') as w:
        put = lambda r: w.write(json.dumps(r, ensure_ascii=False) + '\n')
        for f in files:
            ask, ended, tasks = extract(f)
            if AUTO.match(ask or ''):  # automated security-review runs: never imported
                continue
            sid, proj = os.path.basename(f)[:-6], TM.label(os.path.basename(os.path.dirname(f)))
            for k in tasks.values():
                if not k['subject']:
                    continue
                src = f'todo:{sid}:{k["task_no"]}'
                if k['status'] == 'deleted' or (k['status'] != 'completed' and (ended or '') < recent):
                    put(dict(title=k['subject'], source=src, status='deleted')); continue  # deleted, or abandoned in an old session
                row = dict(title=k['subject'], category='task', links=re.findall(r'https?://[^\s)\]>,;]+', k['subject'] + ' ' + (k['description'] or ''))[:5],
                           evidence=f'{proj} session {sid[:8]} task #{k["task_no"]}' + (f': {k["description"][:200]}' if k['description'] else ''), source=src)
                row.update(date=k['completed_at']) if k['status'] == 'completed' else row.update(date=k['created_at'], status='open')
                put(row); n += 1
    print(f'sessions {len(files)}, task rows {n}')


def selftest():
    """Synthetic transcripts: a done task, a pending one in a live session (open) and in an old one (tombstone), a TodoWrite list."""
    global ROOT
    tmp = tempfile.mkdtemp()
    try:
        ROOT, TM.DIR = os.path.join(tmp, 'projects'), os.path.join(tmp, 'home')
        d = os.path.join(ROOT, '-home-me-widgets'); os.makedirs(d)
        now = TM.now().astimezone(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        call = lambda t, i, name, **inp: [dict(type='assistant', timestamp=t, message=dict(content=[dict(type='tool_use', id=i, name=name, input=inp)])),
                                          dict(type='user', timestamp=t, message=dict(content=[dict(type='tool_result', tool_use_id=i, content=f'Task #{i} created')]))]
        live = call(now, '1', 'TaskCreate', subject='Write the exporter') + call(now, '2', 'TaskCreate', subject='Add tests, api_key=zz') + \
            call(now, 'u', 'TaskUpdate', taskId='1', status='completed')
        old = call('2026-01-05T09:00:00Z', '1', 'TaskCreate', subject='Old idea') + \
            call('2026-01-05T09:01:00Z', 't', 'TodoWrite', todos=[dict(content='Ship it', status='completed'), dict(content='Later', status='pending')])
        live += call(now, 'w1', 'TodoWrite', todos=[dict(content='Draft', status='pending'), dict(content='Dropped idea', status='pending')]) + \
            call(now, 'w2', 'TodoWrite', todos=[dict(content='Draft', status='in_progress')])
        for name, ls in (('live', live), ('old', old)):
            open(os.path.join(d, name + '.jsonl'), 'w').write(''.join(json.dumps(x) + '\n' for x in ls))
        out = os.path.join(tmp, 'todos.jsonl')
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            main(out)
        rs = {r['source']: r for r in map(json.loads, open(out))}
        assert rs['todo:live:1']['date'] and 'status' not in rs['todo:live:1'] and rs['todo:live:2']['status'] == 'open', rs
        assert rs['todo:live:2']['title'] == 'Add tests, [secret removed]' and rs['todo:old:1']['status'] == 'deleted', rs
        assert rs['todo:old:10001']['title'] == 'Ship it' and rs['todo:old:10002']['status'] == 'deleted', rs
        assert rs['todo:live:1']['evidence'] == 'widgets session live task #1', rs['todo:live:1']
        assert rs['todo:live:10001']['status'] == 'open' and rs['todo:live:10002']['status'] == 'deleted', 'TodoWrite removal'
        print('selftest ok')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    selftest() if '--selftest' in sys.argv else main(sys.argv[1])
