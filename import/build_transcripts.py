#!/usr/bin/env python3
"""Rows from Claude Code transcripts (read-only on transcripts): one 'session' row per top-level transcript active in the window
(first ask, title, tasks done, commits and PRs made, GitHub links), and one row per skill, tool script or deep-dive file it created
(Write tool, new file). Session tasks themselves: extract_todos.py. Which project dirs: todo.py in_home(); labels: todo.py label().
usage: python3 -I build_transcripts.py out.jsonl START END    (days in the home's zone, END exclusive; files untouched since START skipped)
       python3 -I build_transcripts.py --selftest
"""
import collections, datetime as dt, glob, importlib.util, json, os, re, shutil, sys, tempfile
os.umask(0o077)  # owner-only: every file and dir this creates is 0600/0700, and child processes inherit it
_tm = importlib.util.spec_from_file_location('todo_lib', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'todo.py'))
TM = importlib.util.module_from_spec(_tm); _tm.loader.exec_module(TM)  # clip(), in_home(), label(), the home's zone (one rule, todo.py)

ROOT = os.path.join(os.path.expanduser(os.environ.get('CLAUDE_CONFIG_DIR') or '~/.claude'), 'projects')
SECURITY = re.compile(r'^(Review this change for security|You are a security expert|You previously flagged these candidate vulnerabilities)')
GH = re.compile(r'https://github\.com/[\w.-]+/[\w.-]+/(?:pull|issues)/\d+')
DEEP = re.compile(r'rca|postmortem|deep[-_ ]?dive', re.I)
local = lambda s: dt.datetime.fromisoformat(s.replace('Z', '+00:00')).astimezone(TM.zone(TM.DIR))
utc_of = lambda day: TM.parse(day + ' 00:00').astimezone(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M')


def text_of(c):
    if isinstance(c, str):
        return c
    return ' '.join(b.get('text', '') for b in c or [] if isinstance(b, dict) and b.get('type') == 'text')


def scan(paths, start, end, seen, s):
    """Fold one session's files (top-level + subagents) into its summary s (new files written: s['built'])."""
    for path in paths:
        pend = {}
        for ln in open(path, errors='replace'):
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            t = r.get('type')
            if t in ('custom-title', 'ai-title'):
                s['title'] = r.get('customTitle') or r.get('aiTitle') or s['title']
            ts = r.get('timestamp') or ''
            if t not in ('user', 'assistant') or not (start <= ts < end) or r.get('uuid') in seen:
                continue
            seen.add(r.get('uuid'))  # a resumed session copies earlier lines: counted once
            s['first'], s['last'] = min(s['first'] or ts, ts), max(s['last'] or ts, ts)
            c = (r.get('message') or {}).get('content')
            if t == 'user' and '/subagents/' not in path and not r.get('isMeta'):
                txt = ' '.join(text_of(c).split())
                s['links'].update(GH.findall(txt))
                if s['ask'] is None and txt and not txt.startswith(('<', 'Caveat:', '[Request interrupted', 'This session is being continued')):
                    s['ask'] = txt
            for b in c if isinstance(c, list) else []:
                if not isinstance(b, dict):
                    continue
                if b.get('type') == 'tool_use':
                    pend[b.get('id')] = (ts, b.get('name'), b.get('input') or {})
                elif b.get('type') == 'tool_result' and b.get('tool_use_id') in pend and not b.get('is_error'):
                    when, name, inp = pend.pop(b['tool_use_id'])
                    res = b['content'] if isinstance(b.get('content'), str) else text_of(b.get('content'))
                    if name == 'TaskCreate' and (m := re.search(r'Task #(\d+)', res)):
                        s['tasks'][m[1]] = inp.get('subject', '')
                    elif name == 'TaskUpdate' and inp.get('status') == 'completed':
                        s['done'].append(s['tasks'].get(str(inp.get('taskId')), f"task {inp.get('taskId')}"))
                    elif name == 'Bash':
                        cmd = inp.get('command') or ''
                        s['commits'] += bool(re.search(r'\bgit\s+commit\b', cmd))
                        if re.search(r'\bgh\s+pr\s+create\b', cmd):
                            s['prs'] += 1; s['links'].update(GH.findall(res))
                    elif name == 'Write' and 'created successfully' in res:
                        s['built'].append((when, str(inp.get('file_path') or '')))


def built(ts, p, tool_dirs, ev, tag):
    """A new file worth a row: a skill (SKILL.md), a script in config "tool_dirs", or a deep-dive write-up. Per day, names folded."""
    if not p or p.startswith(('/tmp', '/private/tmp', ROOT)):
        return
    base, d = os.path.basename(p), os.path.dirname(p).replace(os.path.expanduser('~') + '/', '~/')
    if base == 'SKILL.md':
        cat, key, title = 'tool', f'skill-{os.path.basename(os.path.dirname(p))}', f'Built skill {os.path.basename(os.path.dirname(p))}'
    elif p.startswith(tool_dirs) and base.endswith(('.py', '.sh')):
        cat, key, title = 'tool', f'scripts-{d}', f'Built scripts in {d}: {base}'
    elif DEEP.search(base) and base.endswith(('.md', '.html', '.txt')):
        cat, key, title = 'deep-dive', base, f'Wrote deep dive {base}'
    else:
        return
    k = f'tx:{cat}:{key}:{local(ts):%Y-%m-%d}'
    e = ev.setdefault(k, dict(title=title, date=f'{local(ts):%Y-%m-%d %H:%M}', category=cat, links=[], evidence=f'Write {p} | {tag}', source=k))
    if key.startswith('scripts-') and base not in e['title']:
        e['title'] = (e['title'] + f', {base}')[:300]


def main(out, start_day, end_day):
    start, end = utc_of(start_day), utc_of(end_day)
    t0 = dt.datetime.fromisoformat(start + ':00+00:00').timestamp()
    tops = []
    for d in sorted(os.listdir(ROOT)) if os.path.isdir(ROOT) else []:
        if TM.in_home(d):
            tops += [(f, d) for f in glob.glob(os.path.join(glob.escape(ROOT), glob.escape(d), '*.jsonl')) if os.path.getmtime(f) >= t0]
    first = lambda f: next((m[1] for ln in open(f, errors='replace') if (m := re.search(r'"timestamp":\s*"([^"]+)"', ln))), '9')
    seen, ev, rows = set(), {}, []
    tool_dirs = tuple(os.path.expanduser(p) for p in TM.config().get('tool_dirs') or ['~/.claude/skills/', '~/.claude/bin/'])
    for f, d in sorted(tops, key=lambda x: first(x[0])):
        sid, proj = os.path.basename(f)[:-6], TM.label(d)
        s = dict(first=None, last=None, ask=None, title=None, links=collections.Counter(), tasks={}, done=[], commits=0, prs=0, built=[])
        subs = sorted(glob.glob(os.path.join(glob.escape(os.path.dirname(f)), glob.escape(sid), 'subagents', '*.jsonl')))
        scan([f] + subs, start, end, seen, s)
        ask = s['ask'] or s['title'] or '(no user prompt)'
        if not s['first'] or SECURITY.match(ask):  # nothing in the window, or a headless security-review run (not the user's own work)
            continue
        for when, p in s['built']:
            built(when, p, tool_dirs, ev, f'{proj}/{sid[:8]}')
        bits = ([f"title: {s['title'][:90]}"] if s['title'] else []) + \
               ([f"{len(s['done'])} tasks done (" + '; '.join(x[:60] for x in s['done'][-3:]) + ')'] if s['done'] else []) + \
               ([f"commits: {s['commits']}"] if s['commits'] else []) + ([f"PRs opened: {s['prs']}"] if s['prs'] else [])
        rows.append(dict(title=f'Session {proj} {TM.clip(ask, 80)}', date=f"{local(s['first']):%Y-%m-%d %H:%M}", category='session',
                         links=[l for l, _ in s['links'].most_common(15)],
                         evidence=f"{local(s['first']):%m-%d %H:%M}→{local(s['last']):%m-%d %H:%M}; " + ('; '.join(bits) or 'no tasks, commits or PRs')
                         + f' | {proj}/{sid}', source=f'tx:session:{sid}', status='done'))
    rows = sorted(rows + list(ev.values()), key=lambda r: r['date'])
    with open(out, 'w') as fh:
        for r in rows:
            r['title'], r['evidence'] = TM.scrub_secrets(r['title']), TM.scrub_secrets(r['evidence'])  # pasted secrets never stored
            fh.write(json.dumps(r, ensure_ascii=False) + '\n')
    print(f'wrote {len(rows)} rows to {out}; by category {dict(collections.Counter(r["category"] for r in rows))}')


def selftest():
    """A synthetic transcript: a session row with its task, commit and PR, a built skill, and a security-review run left out."""
    global ROOT
    tmp = tempfile.mkdtemp()
    try:
        ROOT, TM.DIR = os.path.join(tmp, 'projects'), os.path.join(tmp, 'home')
        d = os.path.join(ROOT, '-home-me-widgets'); os.makedirs(d)
        pr = 'https://github.com/example-org/widgets/pull/7'
        U = lambda t, c, **k: dict(type='user', timestamp=t, uuid=t + 'u', message=dict(content=c), **k)
        A = lambda t, *bs: dict(type='assistant', timestamp=t, uuid=t + 'a', message=dict(content=list(bs)))
        use = lambda i, name, **inp: dict(type='tool_use', id=i, name=name, input=inp)
        res = lambda i, text: dict(type='tool_result', tool_use_id=i, content=text)
        lines = [U('2026-11-20T09:00:00Z', 'Add the CSV export, my token=hunter2'), A('2026-11-20T09:01:00Z', use('1', 'TaskCreate', subject='Write the exporter')),
                 U('2026-11-20T09:01:01Z', [res('1', 'Task #1 created successfully')]),
                 A('2026-11-20T09:20:00Z', use('2', 'Write', file_path=os.path.expanduser('~/.claude/skills/csv-export/SKILL.md'), content='x')),
                 U('2026-11-20T09:20:01Z', [res('2', 'File created successfully at: SKILL.md')]),
                 A('2026-11-20T09:30:00Z', use('3', 'Bash', command='git commit -m "Add export"'), use('4', 'Bash', command='gh pr create --fill')),
                 U('2026-11-20T09:30:05Z', [res('3', '[main 1a2b3c4] Add export'), res('4', pr)]),
                 A('2026-11-20T09:31:00Z', use('5', 'TaskUpdate', taskId='1', status='completed')), U('2026-11-20T09:31:01Z', [res('5', 'Updated')])]
        open(os.path.join(d, 's1.jsonl'), 'w').write(''.join(json.dumps(x) + '\n' for x in lines))
        open(os.path.join(d, 's2.jsonl'), 'w').write(''.join(json.dumps(x) + '\n' for x in (U('2026-11-20T10:00:00Z', 'You are a security expert. Review...'),
            A('2026-11-20T10:01:00Z', use('9', 'Write', file_path='/srv/notes/security-deep-dive.md', content='x')),
            U('2026-11-20T10:01:01Z', [res('9', 'File created successfully at: security-deep-dive.md')]))))
        out = os.path.join(tmp, 'out.jsonl')
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            main(out, '2026-11-19', '2026-11-22')
        rs = {r['source']: r for r in map(json.loads, open(out))}
        s, k = rs['tx:session:s1'], next(v for k, v in rs.items() if k.startswith('tx:tool:skill-csv-export:'))
        assert len(rs) == 2 and s['title'] == 'Session widgets Add the CSV export, my [secret removed]' and s['links'] == [pr], rs
        assert '1 tasks done (Write the exporter); commits: 1; PRs opened: 1 | widgets/s1' in s['evidence'], s['evidence']
        assert k['title'] == 'Built skill csv-export' and k['category'] == 'tool', k
        print('selftest ok')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    if '--selftest' in sys.argv:
        selftest()
    else:
        main(*sys.argv[1:4])
