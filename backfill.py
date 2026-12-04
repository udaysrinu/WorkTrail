#!/usr/bin/env python3
"""Re-runnable import of a Markdown notes file of done work (config.json "achievements": a path). Each line
"- [YYYY-]MM-DD [tag] text" under a "## <section>" heading becomes a `log` item with its date, the section's category, the tag as
its session (default "notes") and the URLs in the text as links. Dedupes on a hash of the line. No file configured = nothing to do.
usage: python3 -I backfill.py [--rebuild]      --rebuild: drop the rows it made before, then re-create them (e.g. a new title rule)
"""
import hashlib, importlib.util, os, re, sys
os.umask(0o077)  # owner-only: every file and dir this creates is 0600/0700, and child processes inherit it

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location('todo', os.path.join(HERE, 'todo.py'))
todo = importlib.util.module_from_spec(spec); spec.loader.exec_module(todo)
todo.DEFER_RENDER = True  # one render at the end, not one per imported line
CAT = {'Pull requests': 'pr', 'Reviews': 'pr-review', 'Issues': 'issue', 'Deep dives': 'deep-dive', 'Docs': 'doc',
       'Tooling': 'tooling', 'Ops': 'ops', 'Releases': 'deploy', 'Meetings': 'meeting'}  # heading prefix -> category; others: task
URL = re.compile(r'https?://[^\s)\]>,;]+')


def title_of(text):
    """First sentence (or clause before ': '), never cut inside brackets; at most ~170 chars on a word boundary."""
    t = re.sub(r'\s+', ' ', text).strip()
    depth, cut = 0, None
    for i, ch in enumerate(t):
        depth += ch in '([' ; depth -= ch in ')]'
        if depth == 0 and i > 25 and t[i:i + 2] in ('. ', ': ', '; '):
            cut = i; break
        if i >= 170:
            break
    if cut is None:
        if len(t) <= 175:
            return t.rstrip(' .')
        cut = t.rfind(' ', 0, 170)
        cut = cut if cut > 0 else 170  # one long token: hard cut
        return t[:cut].rstrip(' ,.:;(') + '…'
    return t[:cut]


if '--rebuild' in sys.argv:  # drop previously backfilled rows (ach:) so they are re-created with the current title rule
    with todo.store(True) as db:
        db['items'] = [x for x in db['items'] if not (x.get('source') or '').startswith('ach:')]
        # keep db['next']: ids of the dropped rows are never reused


with todo.store(False) as _db:  # skip known keys up front: a `log` that only says 'skip' still rewrites the store and dashboard
    HAVE = {x.get('source') for x in _db['items']}


def log(text, date, cat, by, key):
    if key in HAVE:
        return 0
    links = list(dict.fromkeys(u.rstrip('.') for u in URL.findall(text)))
    title = title_of(URL.sub(lambda m: (u.split('/')[-1] or u) if (u := todo.clean_url(m.group(0))) else '[link removed]', text))
    # ^ shorten only what the store's link rule keeps: once the scheme is gone the store can't see a ?token= any more
    if not title:  # a dated line with no text: nothing to log
        return 0
    args = ['log', title, '--by', by, '--date', date, '--category', cat, '--evidence', text.strip(), '--source', key]
    for l in links:
        args += ['--link', l]
    todo.main(args)
    HAVE.add(key)  # a line repeated in the file counts once
    return 1


def past_year(mm, dd, ref=None):
    """The latest year in which MM-DD is not after `ref` (today): December lines read in January stay last year."""
    ref = ref or todo.now().date()
    try:
        return ref.year if todo.dt.date(ref.year, int(mm), int(dd)) <= ref else ref.year - 1
    except ValueError:
        return ref.year


n = new = 0
cat, ACH = 'task', todo.config().get('achievements')
for raw in open(os.path.expanduser(ACH)) if ACH else ():
    if raw.startswith('## '):
        cat = next((v for k, v in CAT.items() if raw[3:].startswith(k)), 'task')
        continue
    m = re.match(r'^- (?:(\d{4})-)?(\d{2})-(\d{2})\s+(?:\[([^\]]+)\]\s+)?(.*)', raw)
    if not m:
        continue
    yy, mm, dd, tag, text = m.groups()
    new += log(text, f'{yy or past_year(mm, dd)}-{mm}-{dd}', cat, ((tag or '').split() or ['notes'])[0], 'ach:' + hashlib.sha1(raw.strip().encode()).hexdigest()[:12])
    n += 1
print(f'processed {n}: imported {new}, skipped {n - new}, updated 0')
todo.DEFER_RENDER = False
todo.main(['render'])  # once, also after a --rebuild that only dropped rows
