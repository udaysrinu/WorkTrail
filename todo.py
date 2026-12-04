#!/usr/bin/env python3
"""Shared TODO and work log for every Claude Code session of one user (one data home).

One JSON store (todo.json) guarded by a file lock, a rendered view (TODO.md) and an append-only log (todo.log).
Every write takes an exclusive lock, re-reads the store, applies one change, writes atomically and re-renders,
so two sessions can't overwrite each other. Items can be claimed by a session for a few hours ("lock"):
others can't update or close a claimed item until the claim expires or they pass --force.

usage (always pass --by <session>, e.g. main, docs, review):
  todo.py list [--all] [--by S --mine] [--json]
  todo.py add "title" --by S [--kind reply|promise|waiting|task] [--link URL]... [--note TEXT] [--due YYYY-MM-DD]
  todo.py claim ID --by S [--hours 4] [--force]        todo.py release ID --by S
  todo.py update ID --by S [--title T] [--kind K] [--status open|in_progress|waiting] [--note T] [--link URL] [--due D] [--force]
  todo.py done ID --by S --evidence "what proves it is done (link)" [--force]
  todo.py drop ID --by S --reason "why it no longer applies" [--force]
  todo.py log "what was done" --by S [--date YYYY-MM-DD] [--category pr|issue|deep-dive|doc|tooling|ops|...] [--link URL]... [--evidence T] [--source KEY]
  todo.py day YYYY-MM-DD [--week]                  plain-text "what I did" for a day (or its Mon-Sun week), pastes into chat or mail
  todo.py render | selftest | demo                 demo: the sample store (examples/), dates moved to end today, in a temp home
Data home: --home DIR or TODO_HOME (default: this script's dir), so one todo.py serves separate stores.
Times are wall-clock "YYYY-MM-DD HH:MM" in the home's zone: config.json "timezone" (IANA name), else the system's local zone.
Every write also regenerates WORKLOG.md (done work by day with artifacts) and dashboard.html (searchable).
"""
import argparse, contextlib, datetime as dt, fcntl, fnmatch, functools, getpass, json, os, re, shlex, sys, tempfile, urllib.parse, zoneinfo
os.umask(0o077)  # owner-only: every file and dir this creates is 0600/0700, and child processes inherit it

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.environ.get('TODO_HOME') or HERE
KINDS = ('reply', 'promise', 'waiting', 'task')
DEFER_RENDER = False  # bulk writers (backfill) set this, then render once at the end
FMT = '%Y-%m-%d %H:%M'
paths = lambda: {k: os.path.join(DIR, v) for k, v in
                 dict(db='todo.json', lock='todo.json.lock', md='TODO.md', log='todo.log').items()}


def config(home=None):
    """<home>/config.json as a dict; {} when missing or broken (a bad config must never block a TODO write)."""
    p = os.path.join(home or DIR, 'config.json')
    try:
        c = json.load(open(p)) if os.path.exists(p) else {}
    except (OSError, ValueError) as e:
        print(f'config.json ignored: {e}', file=sys.stderr); return {}
    return c if isinstance(c, dict) else {}


@functools.lru_cache(None)
def zone(home):
    """The home's zone: config "timezone" (IANA name, e.g. Europe/Berlin); None = the system's local zone (DST-aware)."""
    name = config(home).get('timezone')
    try:
        return zoneinfo.ZoneInfo(name) if name else None
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, TypeError) as e:
        print(f'config.json timezone {name!r} ignored ({e}); using the local zone', file=sys.stderr)
        return None


now = lambda: dt.datetime.now().astimezone(zone(DIR))
ts = lambda d=None: (d or now()).strftime(FMT)


def parse(s):
    d, z = dt.datetime.strptime(s, FMT), zone(DIR)
    return d.replace(tzinfo=z) if z else d.astimezone()


def in_home(name):
    """Does a Claude Code project dir name (a folder path with every non [A-Za-z0-9-] as '-') belong to this home?
    config "transcripts" (globs, default all) minus "exclude" (regex). One rule for transcripts, session tasks, journal, Kiro."""
    c = config()
    return any(fnmatch.fnmatchcase(name, g) for g in c.get('transcripts') or ['*']) and not (c.get('exclude') and re.search(c['exclude'], name, re.I))


def label(name):
    """Short project label of a project dir name: config "project_strip" (regex) cut off, then config "aliases" (label -> name)."""
    c = config()
    s = re.sub(c.get('project_strip') or r'^-(?:Users|home)-[^-]+-|^-private-tmp-', '', name).strip('-') or name
    return (c.get('aliases') or {}).get(s, s)


@contextlib.contextmanager
def store(write):
    p = paths()
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    with open(p['lock'], 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        db = json.load(open(p['db'])) if os.path.exists(p['db']) else {'next': 1, 'items': []}
        yield db
        if write:
            for x in db['items']:
                sanitize(x)
            fd, tmp = tempfile.mkstemp(dir=DIR, prefix='.todo.')
            with os.fdopen(fd, 'w') as f:
                json.dump(db, f, indent=1, ensure_ascii=False); f.flush(); os.fsync(f.fileno())  # power cut: old file, never an empty one
            os.replace(tmp, p['db'])
            if not DEFER_RENDER:
                render(db)


def log(by, msg):
    with open(paths()['log'], 'a') as f:
        f.write(f'{ts()} [{by}] {msg}\n')


def claimed_by_other(it, by):
    c = it.get('claim')
    return c and c['by'] != by and parse(c['until']) > now() and c['by']


def get(db, iid, by, force):
    it = next((x for x in db['items'] if x['id'] == iid.upper()), None)
    if not it:
        sys.exit(f'no item {iid}')
    other = claimed_by_other(it, by)
    if other and not force:
        sys.exit(f'{it["id"]} is claimed by {other} until {it["claim"]["until"]}; ask them, wait, or pass --force')
    return it


def touch(it, by, what):
    what = scrub_secrets(scrub_urls(what))  # history and todo.log keep no secret either
    it['updated'], it['updated_by'] = ts(), by
    it.setdefault('history', []).append(f'{ts()} {by}: {what}')
    log(by, f'{it["id"]} {what}')


def line(it):
    c = it.get('claim')
    claim = f' [claimed by {c["by"]} until {c["until"][5:]}]' if c and parse(c['until']) > now() else ''
    due = f' (due {it["due"]})' if it.get('due') else ''
    links = ''.join(f' {l}' for l in it.get('links', []))
    note = f' — {it["notes"][-1]}' if it.get('notes') else ''
    return f'- **{it["id"]}** {it["title"]}{due}{claim}{links}{note}'


def render(db):
    out = ['# Shared TODO (all sessions)', '',
           f'Generated {ts()} from todo.json. Do not edit by hand: use `todo.py` (see its header).', '']
    live = [x for x in db['items'] if x['status'] not in ('done', 'dropped')]
    for title, pick in (('In progress', lambda x: x['status'] == 'in_progress'),
                        ('Replies owed', lambda x: x['status'] == 'open' and x['kind'] == 'reply'),
                        ('Promised by me', lambda x: x['status'] == 'open' and x['kind'] == 'promise'),
                        ('Tasks', lambda x: x['status'] == 'open' and x['kind'] == 'task'),
                        ('Waiting on others', lambda x: x['status'] == 'waiting' or (x['status'] == 'open' and x['kind'] == 'waiting'))):
        rows = [line(x) for x in live if pick(x)]
        out += [f'## {title}', ''] + (rows or ['- none']) + ['']
    week = now() - dt.timedelta(days=7)
    closed = [x for x in db['items'] if x['status'] in ('done', 'dropped') and parse(closed_at(x)) > week]
    out += ['## Closed in the last 7 days', '', 'Full history by day: WORKLOG.md and dashboard.html.', ''] + (
        [f'- {x["id"]} {x["title"]} — {x["status"]} by {x["updated_by"]} {closed_at(x)[5:]}: {x.get("evidence") or x.get("reason", "")}'
         for x in sorted(closed, key=closed_at, reverse=True)] or ['- none']) + ['']
    write_private(paths()['md'], '\n'.join(out))
    worklog(db)


closed_at = lambda x: x.get('closed') or x['updated']


def okdate(s):
    try:
        return bool(parse(s))
    except ValueError:
        return False


def worklog(db):
    """WORKLOG.md (done work by day, newest first, with artifacts) and dashboard.html (same data, searchable)."""
    done = sorted((x for x in db['items'] if x['status'] == 'done'), key=closed_at, reverse=True)
    live = [x for x in db['items'] if x['status'] not in ('done', 'dropped')]
    days = {}
    for x in done:
        days.setdefault(closed_at(x)[:10], []).append(x)
    md = ['# Work log (all sessions)', '', f'Generated {ts()} from todo.json: {len(done)} done items over {len(days)} days, {len(live)} open.', '']
    for d, xs in days.items():
        md += [f'## {d} ({len(xs)})', '']
        md += [f'- [{x.get("category") or x["kind"]}] {x["title"]} ({x["updated_by"]})' + ''.join(f' {l}' for l in x.get('links', [])) for x in xs] + ['']
    write_private(os.path.join(DIR, 'WORKLOG.md'), '\n'.join(md))
    # dashboard.html: one self-contained page; the data rides along as JSON and is rendered client-side.
    keep = ('id', 'title', 'kind', 'status', 'category', 'owner', 'updated_by', 'created', 'closed', 'updated', 'links', 'evidence', 'due', 'claim')
    rows = [dict({k: x[k] for k in keep if x.get(k)}, src=src_of(x.get('source')), **({'note': x['notes'][-1]} if x.get('notes') else {}))
            for x in db['items'] if x['status'] != 'dropped']
    cfg = {k: v for k, v in config().items() if k in ('title', 'subtitle', 'groups')}
    cfg.setdefault('title', f"{config().get('user') or getpass.getuser()} work log")
    cfg['tz'] = getattr(zone(DIR), 'key', None) or now().tzname()  # shown as "All times are <tz>"
    try:
        rs = refresh_status()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:  # a bad state.json must never block a TODO write
        rs = dict(error=f'{type(e).__name__}: {e}'[:300])
    data = json.dumps({'generated': ts(), 'items': rows, 'config': cfg, 'refresh': rs}, ensure_ascii=False,
                      separators=(',', ':')).replace('<', '\\u003c')  # one escape for the whole block: no '</script>' can end it early
    # The page is dashboard/template.html with each %%file%% replaced by that file (css, js, vendored ECharts) and %%DATA%% by the JSON.
    A = os.path.join(HERE, 'dashboard')
    page = re.sub(r'%%([\w./-]+)%%', lambda m: data if m[1] == 'DATA' else open(os.path.join(A, m[1])).read().replace('</script', '<\\/script'),
                  open(os.path.join(A, 'template.html')).read())
    write_private(os.path.join(DIR, 'dashboard.html'), page)


SRC = dict(tx='Claude Code', todo='Claude Code', journal='Claude Code', kiro='Kiro', git='Git', gh='GitHub', ach='Notes file')


def src_of(source):
    """Dashboard 'source' filter label from an item's source key; journal rows of Kiro chats have session ids k… (refresh.TOOLS)."""
    p, _, rest = (source or '').partition(':')
    if p == 'journal' and rest[:1] == 'k':
        return 'Kiro'
    return SRC.get(p, 'Manual')


def clean_url(u):
    """A link fit to store: https only, no credentials, no fragment, no query. Dropped entirely if it carries a secret: user:pass@,
    a signature/token/key in the query, or a token-like path (/token/, /signin/, /oauth/, or a 32+ char base64/hex run)."""
    if not isinstance(u, str) or not u.startswith('https://') or len(u) > 300:
        return None
    try:
        sp = urllib.parse.urlsplit(u)
        if sp.username or sp.password or '@' in sp.netloc or not sp.netloc or \
                ':' in sp.netloc and not re.fullmatch(r'[A-Za-z0-9.-]+:\d{1,5}', sp.netloc):
            return None  # credentials, no host, or host:anything but a numeric port
    except ValueError:
        return None
    if sp.query and re.search(r'(?i)(?:^|&)(?:x-amz-[^=]*|[^=&]*(?:sig|signature|token|key|secret|password|auth|credential)[^=&]*)=', sp.query):
        return None
    path = re.sub(r'/(commits?|blobs?|trees?)/[0-9a-f]{7,40}(?=/|$)', r'/\1/x', sp.path)  # a git object id is public, not a token
    if re.search(r'(?i)/(?:token|signin|oauth2?)(?:/|$)', path) or \
            re.search(r'(?<![A-Za-z0-9+=])(?=[A-Za-z0-9+=]*\d)(?=[A-Za-z0-9+=]*[A-Za-z])[A-Za-z0-9+=]{32,}', path):
        return None  # hyphenated page slugs survive; opaque 32+ char runs (tokens, hashes) don't
    u = urllib.parse.urlunsplit((sp.scheme, sp.netloc, sp.path, '', ''))
    return u if len(u) <= 200 else None


SECRET = re.compile(r'(?i)token=|sig=|signature=|x-amz-|key=|secret=|password=|auth|credential')
SECRETS = re.compile(  # secrets pasted into chats: never sent to the journal model or stored (each alternative starts only at a run start: linear)
    r'(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/=_-]{12,}\|\d{9,}\|[A-Za-z0-9+/=_-]*'  # API token of the form base64|digits|base64 (also cut short)
    r'|(?i:(?:token|secret|password|api[_-]?key)[\x22\x27]?\s*[:=]\s*\S+)'  # name: value / name=value
    r'|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b'  # cloud access key id
    r'|\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|sk-(?:ant-|proj-)[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9]{32,})'  # GitHub tokens, sk- API keys
    r'|(?<![A-Za-z0-9+/=-])(?=[A-Za-z0-9+/]*\d)(?=[A-Za-z0-9+/]*[a-z])(?=[A-Za-z0-9+/]*[A-Z])(?![A-Za-z0-9+]*/[A-Za-z0-9+]*/[A-Za-z0-9+]*/)'
    r'[A-Za-z0-9+/]{40,}={0,2}(?![A-Za-z0-9+/=])')  # 40+ base64 with a digit, lower and upper case and < 3 '/' (not a hex sha, a path or a run glued to '-')


def scrub_secrets(s):
    """Free text without pasted secrets: each match becomes [secret removed]. Runs on everything stored and on the journal's input."""
    return SECRETS.sub('[secret removed]', s) if isinstance(s, str) else s


def scrub_urls(s):
    """Every URL in free text (titles, evidence, notes), one whole-token rule: a whitespace-separated token that holds '://'
    anywhere is one unit. It is dropped whole ([link removed]) if it has ?, #, @ or a secret word; otherwise it is kept only as
    clean_url accepts it, after trailing .,;:)]}>"' are set aside."""
    if not isinstance(s, str) or '://' not in s:
        return s

    def one(m):
        t = m[0]
        if '://' not in t:
            return t
        if any(c in t for c in '?#@') or SECRET.search(t):
            return '[link removed]'
        k = len(t)
        while k and t[k - 1] in '.,;:)]}>"\'':
            k -= 1
        u = clean_url(t[:k])
        return u + t[k:] if u else '[link removed]'
    return re.sub(r'\S+', one, s)


def clip(s, n):
    """Scrub first, then cut to n characters, never inside a URL: a cut landing in a '://' token moves back to the space before it."""
    s = scrub_secrets(scrub_urls(s))
    if not isinstance(s, str) or len(s) <= n or s[n].isspace():
        return s[:n] if isinstance(s, str) else s
    sp = [m.start() for m in re.finditer(r'\s', s[:n])]
    i = sp[-1] if sp else -1
    j = next((k for k in range(n, len(s)) if s[k].isspace()), len(s))
    if '://' in s[i + 1:j]:  # the cut lands inside a URL token: end before that token
        return s[:i].rstrip() if i >= 0 else ''
    return s[:n]


def clean_links(links):
    """The store's one link rule: every link through clean_url, failures dropped, order kept, no repeats."""
    local = lambda u: isinstance(u, str) and u.startswith(('/', '~/')) and '://' not in u and len(u) <= 300 and not re.search(r'\s', u)
    return list(dict.fromkeys(u if local(u) else clean_url(u) for u in (links if isinstance(links, list) else []) if local(u) or clean_url(u)))  # a local file path has no URL to leak


def sanitize(x):
    """Run on every item at every write (store()), so no write path or importer can store a secret-bearing URL."""
    if x.get('links'):
        x['links'] = clean_links(x['links'])
    for k in ('title', 'evidence', 'reason'):
        if isinstance(x.get(k), str):
            x[k] = scrub_secrets(scrub_urls(x[k]))
    if x.get('notes'):
        x['notes'] = [scrub_secrets(scrub_urls(v)) for v in x['notes']]
    if x.get('history'):
        x['history'] = [scrub_secrets(v) for v in x['history']]


def write_private(path, text):
    """Atomic replace through a mkstemp file, so every rendered file keeps mkstemp's 0600 (work data: owner-only)."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.render.')
    with os.fdopen(fd, 'w') as f:
        f.write(text); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)


LOGLINE = re.compile(r'(\d{4}-\d\d-\d\d \d\d:\d\d) (?:refresh (start)|refresh end: (\w+)|(\w+): (?:ok .*?imported (\d+), updated (\d+)'
                     r'|\d+ LLM calls, (\d+) new rows(?:, (\d+) merged)?|FAILED.*?(?:kept at (?:None|\S+ \d\d:\d\d)|offsets kept|\(bug\)):? (.*)))')


def refresh_status():
    """Dashboard refresh panel: <home>/import/state.json (written by refresh.py), plus refresh.log for runs older than state's results."""
    imp = os.path.join(DIR, 'import')
    sp, lp = os.path.join(imp, 'state.json'), os.path.join(imp, 'refresh.log')
    if not os.path.exists(sp):
        return None
    st, res, run = json.load(open(sp)), {}, {}
    for ln in open(lp, errors='replace') if os.path.exists(lp) else ():
        m = LOGLINE.match(ln.rstrip('\n'))
        if not m:
            continue
        t, start, end, name, *n = m.groups()
        if start:
            run = dict(start=t)
        elif end:
            run.update(end=t, ok=end == 'clean')
        else:
            res.pop(name, None)  # re-insert, so keys follow each source's latest run
            res[name] = dict(at=run.get('start', t), ok=False, error=n[4][:300]) if n[4] is not None else \
                dict(at=run.get('start', t), ok=True, imported=int(n[0] or n[2]), updated=int(n[1] or n[3] or 0))
    res.update(st.get('results', {}))
    wms, jr = st.get('watermarks', {}), st.get('journal_runs') or [{}]
    names = (st.get('sources') or [k for k in res if k != 'journal'] or list(wms)) + (['journal'] if 'journal' in res or st.get('journal_runs') else [])
    rows = [dict(res.get(k) or dict(ok=k not in st.get('failed', [])), name=k, last_ok=jr[-1].get('at') if k == 'journal' else wms.get(k)) for k in names]
    at = str(config().get('refresh_at', '23:45'))
    return dict(run=st.get('last_run') or run, ok=not st.get('failed'), sources=rows, log=lp, at=at if re.fullmatch(r'\d\d:\d\d', at) else '23:45',
                cmd=f'python3 -I {shlex.quote(os.path.join(HERE, "refresh.py"))}' + (f' --home {shlex.quote(DIR)}' if os.path.realpath(DIR) != os.path.realpath(HERE) else ''))


def upsert(it, r, when, by, src):
    """import --upsert: refresh a per-day aggregate row (title, evidence, links) and flip open -> done when the source says done.
    Never reopens, never touches dropped, merged-into or claimed items; content only while nobody but imports has edited it."""
    if it['status'] == 'dropped' and it.get('reason') == 'task deleted in its session' and r.get('status') not in ('open', 'waiting'):
        it['status'] = 'open'; it.pop('reason', None)  # a tombstoned session task done after all (session resumed): closed below
    if it['status'] == 'dropped' or it.get('merged') or claimed_by_other(it, by):
        return False
    ch, ev = [], r.get('evidence') or r['title']
    if all(': imported from ' in h or ': upserted from ' in h for h in it.get('history', [])):
        for k, v in (('title', r['title'][:300]), ('evidence', ev)):
            if it.get(k) != v:
                it[k] = v; ch.append(k)
        links = it.get('links', []) + [l for l in r.get('links') or [] if l not in it.get('links', [])]
        if links != it.get('links', []):
            it['links'] = links; ch.append('links')
    if it['status'] != 'done' and r.get('status') not in ('open', 'waiting'):
        it['status'], it['closed'], it['evidence'] = 'done', when, ev  # the source row is the evidence (e.g. transcript task ref)
        it.pop('claim', None); ch.append('done')
    if ch:
        it['updated'], it['updated_by'] = ts(), by
        it.setdefault('history', []).append(f'{ts()} {by}: upserted from {src} ({", ".join(ch)})')
    return bool(ch)


def day_report(db, day, week=False):
    """Done items of one day (or the Mon-Sun week holding it) as plain text: a counts line, then items grouped by kind."""
    d0 = dt.date.fromisoformat(day)
    if week:
        d0 -= dt.timedelta(days=d0.weekday())
    days = {(d0 + dt.timedelta(days=i)).isoformat() for i in range(7 if week else 1)}
    xs = sorted((x for x in db['items'] if x['status'] == 'done' and closed_at(x)[:10] in days), key=closed_at)
    groups = {}
    for x in xs:
        groups.setdefault(x.get('category') or x['kind'], []).append(x)
    order = sorted(groups, key=lambda k: (-len(groups[k]), k))
    head = f'Week {min(days)} to {max(days)}' if week else f'{day} ({d0:%a})'
    out = [f'{head}: {len(xs)} done' + (': ' + ', '.join(f'{k} {len(groups[k])}' for k in order) if xs else '')]
    for k in order:
        out += ['', f'{k} ({len(groups[k])})']
        for x in groups[k]:
            c = closed_at(x)
            when = (dt.date.fromisoformat(c[:10]).strftime('%a ') + c[5:16]) if week else c[11:16]
            out.append(' '.join([when, x['title'].lstrip('> ')] + x.get('links', [])))
    return '\n'.join(out)


def demo():
    """examples/sample-todo.json with every date moved so the newest is today, rendered into DIR (a fresh temp dir by default)."""
    if os.path.exists(paths()['db']):
        sys.exit(f'{DIR} already has a todo.json; demo writes only to a new home')
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    if not os.path.exists(os.path.join(DIR, 'config.json')):  # sample title and zone: nothing of this machine's user shows
        write_private(os.path.join(DIR, 'config.json'), json.dumps(dict(title='Sample work log', timezone='UTC',
                                                                        subtitle='Synthetic data from examples/sample-todo.json.')))
    db = json.load(open(os.path.join(HERE, 'examples', 'sample-todo.json')))
    days = lambda x: [k for k in ('created', 'closed', 'updated', 'due') if x.get(k)]
    shift = now().date() - max(dt.date.fromisoformat(x[k][:10]) for x in db['items'] for k in days(x) if k != 'due')
    for x in db['items']:
        for k in days(x):
            x[k] = (dt.date.fromisoformat(x[k][:10]) + shift).isoformat() + x[k][10:]
    with store(True) as d:
        if d['items']:  # re-checked under the lock: a session that just wrote its first item keeps it
            sys.exit(f'{DIR} already has a todo.json; demo writes only to a new home')
        d.clear(); d.update(db)
    print(os.path.join(DIR, 'dashboard.html'))


def main(argv=None):
    global DIR
    a = argparse.ArgumentParser()
    a.add_argument('cmd', choices=('list', 'add', 'log', 'import', 'merge', 'claim', 'release', 'update', 'done', 'drop', 'restore', 'render', 'day', 'selftest', 'demo'))
    a.add_argument('--upsert', metavar='REGEX', help='import: rows whose source matches update their existing item (per-day aggregates, task status)')
    a.add_argument('--home', help='data dir (default: TODO_HOME or this script\'s dir; demo: a new temp dir)')
    a.add_argument('--week', action='store_true', help='day: the Mon-Sun week holding the date')
    a.add_argument('--into', help='merge: the item that stays (gets the duplicate\'s links and notes)')
    a.add_argument('--date', help='log: day the work was done, YYYY-MM-DD (default today)')
    a.add_argument('--category', help='pr, pr-review, issue, deep-dive, doc, tooling, ops, reply, ...')
    a.add_argument('--source', help='log: dedupe key; skipped if an item with this source exists')
    a.add_argument('arg', nargs='?')
    a.add_argument('--by', default=os.environ.get('TODO_BY'))
    a.add_argument('--kind', choices=KINDS)
    a.add_argument('--status', choices=('open', 'in_progress', 'waiting'))
    a.add_argument('--title'); a.add_argument('--note'); a.add_argument('--due')
    a.add_argument('--link', action='append', default=[])
    a.add_argument('--evidence'); a.add_argument('--reason')
    a.add_argument('--hours', type=float, default=4)
    a.add_argument('--force', action='store_true'); a.add_argument('--all', action='store_true')
    a.add_argument('--mine', action='store_true'); a.add_argument('--json', action='store_true')
    o = a.parse_args(argv)
    o.link = clean_links(o.link)  # --link on add, log, update and done: the store's link rule
    if o.home:
        DIR = os.path.abspath(o.home)
    if o.cmd == 'selftest':
        return selftest()
    if o.cmd == 'demo':
        DIR = DIR if o.home else tempfile.mkdtemp(prefix='work-tracker-demo-')
        return demo()
    if o.cmd == 'day':
        with store(False) as db:
            print(day_report(db, o.arg or now().strftime('%Y-%m-%d'), o.week))
        return
    if o.cmd not in ('list', 'render') and not o.by:
        sys.exit('pass --by <session> (or set TODO_BY)')
    if o.cmd in ('list', 'render'):
        with store(o.cmd == 'render') as db:
            items = [x for x in db['items'] if o.all or x['status'] not in ('done', 'dropped')]
            if o.mine:
                items = [x for x in items if (x.get('claim') or {}).get('by') == o.by or x.get('owner') == o.by]
            if o.cmd == 'list':
                print(json.dumps(items, indent=1, ensure_ascii=False) if o.json else '\n'.join(line(x) + f' [{x["status"]}]' for x in items) or 'none')
        return
    with store(True) as db:
        if o.cmd == 'add':
            if not o.arg:
                sys.exit('add needs a title')
            it = dict(id=f'T-{db["next"]:04d}', title=o.arg, kind=o.kind or 'task', status='open', owner=o.by,
                      links=o.link, notes=[o.note] if o.note else [], due=o.due, created=ts())
            if o.category:
                it['category'] = o.category
            db['next'] += 1; db['items'].append(it); touch(it, o.by, 'added'); print(it['id'])
            return
        if o.cmd == 'import':  # bulk: one JSON object per line {title, date (YYYY-MM-DD[ HH:MM]), category, links[], evidence, source, kind, status}
            have = {}
            for x in db['items']:  # source -> item, preferring a live item over a dropped one
                if x.get('source') and (x['source'] not in have or have[x['source']]['status'] == 'dropped'):
                    have[x['source']] = x
            n = skip = up = 0
            for raw in open(o.arg):
                if not raw.strip():
                    continue
                r = json.loads(raw)
                for k in ('title', 'evidence'):  # cleaned before the upsert compares, so a re-import changes nothing
                    if isinstance(r.get(k), str):
                        r[k] = clip(r[k], 300) if k == 'title' else scrub_secrets(scrub_urls(r[k]))  # as the store keeps it: upsert compares like with like
                r['links'] = clean_links(r.get('links'))
                d = r.get('date') or ts()
                when = (d if len(d) > 10 else d + ' 12:00')[:16]
                if not okdate(when):  # a bad date stored once would break every later render
                    print(f'skipping row with bad date {d!r}: {r.get("source")}', file=sys.stderr); skip += 1; continue
                old = have.get(r.get('source')) if r.get('source') else None
                if r.get('status') == 'deleted':  # a session task deleted in its session: drop the open imported copy, never create one
                    if old is not None and old['status'] not in ('done', 'dropped') and not claimed_by_other(old, o.by) and \
                            all(': imported from ' in h or ': upserted from ' in h for h in old.get('history', [])):
                        old['status'], old['reason'], old['closed'] = 'dropped', 'task deleted in its session', ts()
                        old.setdefault('history', []).append(f'{ts()} {o.by}: dropped from {os.path.basename(o.arg)} (task deleted)'); up += 1
                    else:
                        skip += 1
                    continue
                if old is not None and o.upsert and re.match(o.upsert, r['source']) and r.get('title'):
                    if upsert(old, r, when, o.by, os.path.basename(o.arg)):
                        up += 1; continue
                if not r.get('title') or old is not None:
                    skip += 1; continue
                st = r.get('status') if r.get('status') in ('open', 'waiting') else 'done'
                it = dict(id=f'T-{db["next"]:04d}', title=r['title'][:300], kind=r.get('kind') or 'task', status=st, owner=o.by,
                          category=r.get('category') or 'task', links=r.get('links') or [], notes=[],
                          evidence=r.get('evidence') or r['title'], created=when, source=r.get('source'))
                if st == 'done':
                    it['closed'] = when
                db['next'] += 1; db['items'].append(it); have[it['source']] = it
                it['updated'], it['updated_by'] = when, o.by
                it['history'] = [f'{ts()} {o.by}: imported from {os.path.basename(o.arg)}']
                n += 1
            log(o.by, f'imported {n} items from {o.arg} ({skip} skipped, {up} updated)')
            print(f'imported {n}, skipped {skip}, updated {up}')
            return
        if o.cmd == 'log':
            if not o.arg:
                sys.exit('log needs a title')
            if o.source and any(x.get('source') == o.source for x in db['items']):
                print('skip (already logged)', o.source); return
            when = f'{o.date} 12:00' if o.date else ts()
            if not okdate(when):
                sys.exit(f'bad --date {o.date!r}: use YYYY-MM-DD')
            it = dict(id=f'T-{db["next"]:04d}', title=o.arg, kind=o.kind or 'task', status='done', owner=o.by,
                      category=o.category or 'task', links=o.link, notes=[o.note] if o.note else [],
                      evidence=o.evidence or o.arg, created=when, closed=when, source=o.source)
            db['next'] += 1; db['items'].append(it); touch(it, o.by, 'logged as done')
            it['updated'] = when
            print(it['id'])
            return
        it = get(db, o.arg or '', o.by, o.force)
        if o.cmd == 'merge':  # dedupe: the duplicate becomes 'dropped' (kept for history), the keeper absorbs links/notes/sources
            if not o.into:
                sys.exit('merge needs --into KEEP_ID')
            keep = get(db, o.into, o.by, o.force)
            if keep is it:
                sys.exit('cannot merge an item into itself')
            for l in it.get('links', []):
                if l not in keep.setdefault('links', []):
                    keep['links'].append(l)
            keep.setdefault('notes', []).extend(n for n in it.get('notes', []) if n not in keep.get('notes', []))
            keep.setdefault('merged', []).append({'id': it['id'], 'title': it['title'], 'source': it.get('source')})
            if it['status'] == 'done' and keep['status'] not in ('done', 'dropped'):
                keep['status'], keep['evidence'], keep['closed'] = 'done', it.get('evidence') or 'done (merged duplicate)', it.get('closed') or ts()
            it['status'], it['reason'], it['closed'] = 'dropped', f'duplicate of {keep["id"]}', ts()
            it.pop('claim', None)
            touch(keep, o.by, f'merged {it["id"]} into this'); touch(it, o.by, f'merged into {keep["id"]}')
            print(f'{it["id"]} -> {keep["id"]}')
            return
        if o.cmd == 'restore':  # undo a drop of an imported done row (e.g. a session moved between homes by mistake)
            if it['status'] != 'dropped' or not o.reason:
                sys.exit('restore needs a dropped item and --reason')
            it['status'], it['closed'] = 'done', it.get('created') or ts()
            it.pop('reason', None); touch(it, o.by, f'restored: {o.reason}')
            print(line(it) + ' [done]'); return
        if o.cmd == 'claim':
            it['claim'] = dict(by=o.by, until=ts(now() + dt.timedelta(hours=o.hours)))
            it['status'] = 'in_progress'; touch(it, o.by, f'claimed for {o.hours:g} h')
        elif o.cmd == 'release':
            it.pop('claim', None)
            if it['status'] == 'in_progress':
                it['status'] = 'open'
            touch(it, o.by, 'released')
        elif o.cmd == 'update':
            ch = []
            for k in ('title', 'kind', 'status', 'due'):
                if getattr(o, k):
                    it[k] = getattr(o, k); ch.append(f'{k}={getattr(o, k)}')
            if o.note:
                it.setdefault('notes', []).append(f'{ts()[5:]} {o.note}'); ch.append('note')
            for l in o.link:
                if l not in it.setdefault('links', []):
                    it['links'].append(l); ch.append('link')
            touch(it, o.by, 'updated ' + ', '.join(ch or ['nothing']))
        elif o.cmd in ('done', 'drop'):
            why = o.evidence if o.cmd == 'done' else o.reason
            if not why:
                sys.exit('done needs --evidence (close only on evidence); drop needs --reason')
            it['status'] = 'done' if o.cmd == 'done' else 'dropped'
            it['evidence' if o.cmd == 'done' else 'reason'] = why
            for l in o.link:
                if l not in it.setdefault('links', []):
                    it['links'].append(l)
            if o.category:
                it['category'] = o.category
            it['closed'] = ts()
            it.pop('claim', None); touch(it, o.by, f'{it["status"]}: {why}')
        print(line(it) + f' [{it["status"]}]')


def selftest():
    global DIR
    old, DIR = DIR, tempfile.mkdtemp()
    try:
        run = lambda *x: main(list(x))
        run('add', 'reply to X', '--by', 'a', '--kind', 'reply')
        run('claim', 'T-0001', '--by', 'a')
        try:
            run('done', 'T-0001', '--by', 'b', '--evidence', 'e'); raise AssertionError('claim not enforced')
        except SystemExit as e:
            assert 'claimed by a' in str(e)
        try:
            run('done', 'T-0001', '--by', 'a'); raise AssertionError('evidence not required')
        except SystemExit as e:
            assert 'evidence' in str(e)
        run('done', 'T-0001', '--by', 'a', '--evidence', 'sent https://x')
        run('log', 'merged PR-1', '--by', 'a', '--date', '2026-11-01', '--category', 'pr', '--link', 'https://git.example/pr/1', '--source', 's1')
        run('log', 'merged PR-1', '--by', 'a', '--date', '2026-11-01', '--source', 's1')
        try:
            run('log', 'bad', '--by', 'a', '--date', '2026-13-40'); raise AssertionError('bad --date stored')
        except SystemExit as e:
            assert 'bad --date' in str(e)
        db = json.load(open(paths()['db']))
        assert db['items'][0]['status'] == 'done' and 'claim' not in db['items'][0] and db['items'][0]['closed']
        assert len(db['items']) == 2 and db['items'][1]['closed'] == '2026-11-01 12:00', 'log/dedupe broken'
        assert 'sent https://x' in open(paths()['md']).read()
        assert [src_of(k) for k in ('journal:kab12cd3:2026-11-20:1', 'journal:9f00aa11:2026-11-20:1', 'gh:pr:o/r#1:opened', 'git:r:2026-11-20', 'ach:1', None)] == [
            'Kiro', 'Claude Code', 'GitHub', 'Git', 'Notes file', 'Manual']
        assert all(os.stat(os.path.join(DIR, n)).st_mode & 0o077 == 0 for n in ('todo.json', 'TODO.md', 'WORKLOG.md', 'dashboard.html', 'todo.log')), 'owner-only files'
        jf = os.path.join(DIR, 'in.jsonl')
        open(jf, 'w').write(json.dumps(dict(title='wrote design note X', date='2026-10-02 09:15', category='doc', source='m1')) + '\n'
                            + json.dumps(dict(title='dup', source='m1')) + '\n')
        run('import', jf, '--by', 'a')
        db = json.load(open(paths()['db']))
        assert len(db['items']) == 3 and db['items'][2]['closed'] == '2026-10-02 09:15', 'import broken'
        run('add', 'dup reply to X', '--by', 'a', '--link', 'https://y')
        run('merge', 'T-0004', '--into', 'T-0001', '--by', 'a')
        run('drop', 'T-0003', '--by', 'a', '--reason', 'moved'); run('restore', 'T-0003', '--by', 'a', '--reason', 'moved back')
        it3 = json.load(open(paths()['db']))['items'][2]
        assert it3['status'] == 'done' and it3['closed'] == '2026-10-02 09:15' and 'reason' not in it3, 'restore'
        db = json.load(open(paths()['db']))
        assert db['items'][3]['status'] == 'dropped' and 'https://y' in db['items'][0]['links'], 'merge broken'
        wl = open(os.path.join(DIR, 'WORKLOG.md')).read()
        assert '## 2026-11-01 (1)' in wl and 'https://git.example/pr/1' in open(os.path.join(DIR, 'dashboard.html')).read()
        buf = __import__('io').StringIO()
        with contextlib.redirect_stdout(buf):
            run('day', '2026-11-01'); run('day', '2026-10-01', '--week')
        rep = buf.getvalue().splitlines()
        assert rep[0] == '2026-11-01 (Sun): 1 done: pr 1' and '12:00 merged PR-1 https://git.example/pr/1' in rep, rep
        assert 'Week 2026-09-28 to 2026-10-04: 1 done: doc 1' in rep and 'Fri 10-02 09:15 wrote design note X' in rep, rep
        assert not any(r.startswith('>') for r in rep), 'no blockquotes'
        up, S, U = os.path.join(DIR, 'up.jsonl'), 'git:repo:2026-11-03', 'git:|todo:'
        put = lambda *rs: open(up, 'w').write(''.join(json.dumps(r) + '\n' for r in rs))
        bysrc = lambda: {x.get('source'): x for x in json.load(open(paths()['db']))['items']}
        def imp():
            b = __import__('io').StringIO()
            with contextlib.redirect_stdout(b):
                run('import', up, '--by', 'a', '--upsert', U)
            return b.getvalue()
        put(dict(title='repo: 1 commit', date='2026-11-03 10:00', source=S, links=['https://s/1'], evidence='1 commit'),
            dict(title='task A', date='2026-11-03 09:00', source='todo:s1:1', status='open'), dict(title='gone', source='git:other:x'))
        imp(); run('merge', bysrc()['git:other:x']['id'], '--into', 'T-0001', '--by', 'a')
        put(dict(title='repo: 2 commits', date='2026-11-03 10:00', source=S, links=['https://s/2'], evidence='2 commits'),
            dict(title='task A', date='2026-11-03 18:00', source='todo:s1:1', evidence='session s1 task #1'), dict(title='gone v2', source='git:other:x'))
        assert 'imported 0, skipped 1, updated 2' in imp()
        b = bysrc(); s, t, g = b[S], b['todo:s1:1'], b['git:other:x']
        assert s['title'] == 'repo: 2 commits' and s['links'] == ['https://s/1', 'https://s/2'] and s['status'] == 'done', 'aggregate upsert'
        assert t['status'] == 'done' and t['closed'] == '2026-11-03 18:00' and t['evidence'] == 'session s1 task #1', 'task flip'
        assert g['status'] == 'dropped' and g['title'] == 'gone', 'dropped/merged item touched'
        put(dict(title='task B', date='2026-11-03 09:00', source='todo:s1:2', status='open'))
        imp(); put(dict(title='task B', source='todo:s1:2', status='deleted'), dict(title='never seen', source='todo:s1:9', status='deleted'))
        assert 'imported 0, skipped 1, updated 1' in imp() and bysrc()['todo:s1:2']['status'] == 'dropped' and 'todo:s1:9' not in bysrc(), 'task deletion'
        put(dict(title='task B', date='2026-11-09 10:00', source='todo:s1:2', evidence='done after a resume'))
        imp(); t = bysrc()['todo:s1:2']
        assert t['status'] == 'done' and t['closed'] == '2026-11-09 10:00' and 'reason' not in t, 'a tombstoned task done later'
        put(dict(title='repo: 2 commits', date='2026-11-03 10:00', source=S, status='open', links=['https://s/2'], evidence='2 commits'))
        assert 'imported 0, skipped 1, updated 0' in imp() and bysrc()[S]['status'] == 'done', 'reopened or not idempotent'
        os.makedirs(os.path.join(DIR, 'import'))
        open(os.path.join(DIR, 'import', 'state.json'), 'w').write(json.dumps(dict(
            watermarks={'git': '2026-11-19 23:46'}, failed=['journal'], journal_runs=[dict(at='2026-11-18 23:49')], results={'git': dict(at='x', ok=True, imported=7, updated=0)})))
        open(os.path.join(DIR, 'import', 'refresh.log'), 'w').write(
            '2026-11-19 23:46 refresh start home=h sources=git\n2026-11-19 23:46 git: ok window a..b imported 0, updated 0, skipped 0 (3s)\n'
            '2026-11-19 23:46 journal chunk 1/1: 2 turns\n2026-11-19 23:46 journal: FAILED, offsets kept: error: claude -p: Not logged in\n'
            '2026-11-19 23:46 refresh end: failed: journal\n')
        r = refresh_status(); g, j = r['sources']
        assert r['run'] == dict(start='2026-11-19 23:46', end='2026-11-19 23:46', ok=False) and not r['ok'], r
        assert g['name'] == 'git' and g['imported'] == 7 and g['last_ok'] == '2026-11-19 23:46', 'state.json results win over the log'
        assert j == dict(at='2026-11-19 23:46', ok=False, error='error: claude -p: Not logged in', name='journal', last_ok='2026-11-18 23:49'), j
        assert '--home' in r['cmd'], r['cmd']
        open(os.path.join(DIR, 'import', 'state.json'), 'w').write('{broken')
        run('render', '--by', 'a')  # an unreadable state.json must not break writes
        assert '"refresh":{"error":"JSONDecodeError' in open(os.path.join(DIR, 'dashboard.html')).read()
        open(os.path.join(DIR, 'config.json'), 'w').write(json.dumps(dict(timezone='Pacific/Honolulu', transcripts=['-srv-work*'], exclude='secret',
                                                                           project_strip='^-srv-work-?', aliases={'api': 'API server'})))
        zone.cache_clear()
        assert now().utcoffset() == dt.timedelta(hours=-10) and parse('2026-07-01 08:00').utcoffset() == dt.timedelta(hours=-10), 'config timezone'
        assert [in_home(d) for d in ('-srv-work', '-srv-work-api', '-srv-work-secret-x', '-srv-home')] == [True, True, False, False]
        assert [label(d) for d in ('-srv-work-api', '-srv-work-web')] == ['API server', 'web']
        open(os.path.join(DIR, 'config.json'), 'w').write(json.dumps(dict(timezone='No/Such_Zone'))); zone.cache_clear()
        assert now().tzinfo is not None and now().utcoffset() == dt.datetime.now().astimezone().utcoffset(), 'bad zone: local'
        os.remove(os.path.join(DIR, 'config.json')); zone.cache_clear()
        sig = 'https://bucket.store.example/k.pdf?X-Amz-Signature=abc&X-Amz-Credential=AKIA1'
        assert scrub_urls(f'see {sig}, and https://x.dev/a.') == 'see [link removed] and https://x.dev/a.'  # a signed URL: dropped whole
        for bad in ('https://h.dev/oauth/cb?code=1', 'https://[::1]/p?token=s', 'https://h.dev/a(b)?sig=1', '[doc](https://w.dev/p?token=1).',
                    '[a](https://x.dev/p)[b](https://user:pass@y.dev/q)', 'https://a.devhttps://u:p@b.dev/x', 'HTTPS://h.dev/?token=1',
                    'https://h.dev/p)?q=1', 'https://user:pa)ss@h.dev/x', 'https://user:pass@h.dev/x', 'https://h.dev/p?next=https://b.dev/a&token=s',
                    'https://h.dev:junk/x', 'xhttps://h.dev/auth/login', 'https://h.dev/a#frag', '**[doc](https://w.dev/p?view=raw)**'):
            assert scrub_urls(f'a {bad} b') == 'a [link removed] b', bad  # glued URLs, a ) before the query, user:pass@, host:junk
        assert scrub_urls('(see https://w.dev/a_(b))') == '(see https://w.dev/a_(b))' and scrub_urls('at https://h.dev:8443/x.') == 'at https://h.dev:8443/x.'
        assert scrub_urls(None) is None and clean_url('https://h.dev:junk/x') is None and clean_url('https://h.dev:8443/x') == 'https://h.dev:8443/x'
        long = 'x ' * 195 + 'https://bucket.store.example/' + 'a' * 20 + '?X-Amz-Signature=abc'  # the URL crosses the 400 boundary
        assert 'X-Amz' not in clip(long, 400) and 'aaaa' not in clip(long, 400)
        assert clip('https://h.dev/x ordinarytext', 20) == 'https://h.dev/x ordi' and clip('ab https://h.dev/abcdef', 10) == 'ab' and clip('plain words only here', 10) == 'plain word' and clip('short', 10) == 'short'
        t0 = dt.datetime.now(); scrub_urls('https://h.dev/' + ')' * 60000); assert (dt.datetime.now() - t0).total_seconds() < 0.5, 'linear'
        qt = 'Ab3dEf6hIj9k' + '|' + '123456789' + '|' + 'Zy8xWv5uTs2rQp1oNm4l'  # base64|digits|base64 token shape (synthetic)
        for sec in (qt, 'TOKEN: abc123', 'api_key=zz', 'pass' + 'word = hunter2', 'AKIA' + 'ABCDEFGHIJKLMNOP', 'wJalrXUtnFEMI/K7MDENG/bPxRfiCY' + 'EXAMPLEKEY',
                    'gh' + 'p_' + 'A1b2' * 9, 'github' + '_pat_' + 'A1b_' * 9, 'sk-' + 'ant-api03-' + 'x9Y-' * 6, 'sk-' + 'aB3' * 16):  # synthetic
            assert scrub_secrets(f'pasted {sec} here') in ('pasted [secret removed] here', 'pasted [secret removed]'), sec
        for ok in ('0123456789abcdef0123456789abcdef01234567', 'OrderFulfillmentServiceTaskDefinitionForTheBatchWorker', 'tokens: 12 in',
                   'a/b/Reports2026Q4/c/D1e2F3g4H5i6J7k8L9m0N1o2', 'issue 12345678 and build 123456789',
                   'OrderFix-src-OrderFulfillmentServiceBatchWorker/931abbfc', 'x/764dfd60-a3e9-9690c32e15fa/reviews/2k0lui5QRm6ePAxq6CB7Jg',
                   'risk-assessment-for-the-quarterly-planning-doc', 'task-sk-learn-notes-for-the-reading-group'):
            assert scrub_secrets(ok) == ok, ok  # a hex sha, an identifier, a path, artifact ids, a run glued to a '-' (workspace names, URL paths) stay
        assert scrub_secrets('{"pass' + 'word":"hunter2"}') == '{"[secret removed]' and scrub_secrets(f'cut {qt[:26]}') == 'cut [secret removed]'
        su = 'https://bucket.store.example/k?X-Amz-Credential=' + 'AKIA' + 'ABCDEFGHIJKLMNOP' + '%2F&X-Amz-Signature=ab12'
        y = dict(title=f'url {su} end'); sanitize(y)
        assert 'Signature' not in clip(f'url {su} end', 300) and 'Signature' not in y['title'], 'URL rule first, then secrets'
        x = dict(title=f'see {qt}', evidence='key: ' + qt, notes=[qt], history=[f'done: {qt}'], reason=f'pasted {qt}')
        sanitize(x); assert qt not in json.dumps(x) and x['title'] == 'see [secret removed]', x
        t0 = dt.datetime.now(); scrub_secrets('aB1' * 40000 + '|1'); assert (dt.datetime.now() - t0).total_seconds() < 0.5, 'linear'
        open(jf, 'w').write(json.dumps(dict(title=f'got {sig}', evidence=sig, source='sig1', links=[sig, 'https://ok.dev/p'])) + '\n')
        run('import', jf, '--by', 'a')
        run('log', 'link test', '--by', 'a', '--link', 'https://h.dev/p?access_token=abc', '--link', 'https://ok.dev/q')
        db2 = json.load(open(paths()['db']))
        x = next(i for i in db2['items'] if i.get('source') == 'sig1'); y = next(i for i in db2['items'] if i['title'] == 'link test')
        assert 'X-Amz' not in x['title'] + x['evidence'] + ' '.join(x['links']) and x['links'] == ['https://ok.dev/p'], 'import: links too'
        assert y['links'] == ['https://ok.dev/q'], '--link goes through clean_url'
        sha = 'https://github.com/example-org/widgets/commit/4054da3b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e6f'
        blob = sha.replace('/commit/', '/blob/') + '/README.md'
        assert clean_url(sha) == sha and clean_url(blob) == blob and clean_url('https://gist.github.com/u/8965bfeec441225009aabbccddeeff00') is None
        assert clean_links(['/home/me/report.md', 'https://h/p?token=1', 'C:/x', 'https://ok.dev/a']) == ['/home/me/report.md', 'https://ok.dev/a']
        __import__('shutil').rmtree(DIR); DIR = tempfile.mkdtemp()  # demo: the sample renders, ends today, and never overwrites a store
        with contextlib.redirect_stdout(__import__('io').StringIO()):
            demo()
        sd = json.load(open(paths()['db']))
        assert len(sd['items']) >= 30 and max(closed_at(x)[:10] for x in sd['items']) == now().strftime('%Y-%m-%d'), 'demo dates'
        try:
            demo(); raise AssertionError('demo overwrote a store')
        except SystemExit as e:
            assert 'already has' in str(e)
        print('selftest ok')
    finally:
        __import__('shutil').rmtree(DIR, ignore_errors=True)
        DIR = old


if __name__ == '__main__':
    main()
