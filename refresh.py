#!/usr/bin/env python3
"""Delta refresh of a tracker home: pull only new data from each source and import it (import dedupes by source key).
Runs when started by hand or by a nightly cron/launchd job (README). Read-only on every external system.

usage: python3 -I refresh.py [--home DIR] [--no-llm] [--only a,b] [--since 'YYYY-MM-DD[ HH:MM]']    python3 -I refresh.py --selftest
  --home   data home (default: TODO_HOME, else this dir). <home>/config.json picks the sources and the profile (README: Configuration);
           its "env" block is exported to the import scripts.
  --since  first run only: where sources without a watermark start, and where the journal starts reading old transcripts.
Sources (config "sources"; default transcripts + kiro, or git for "profile": "personal"):
  transcripts   import/build_transcripts.py (a row per Claude Code session, skills and tools built) + extract_todos.py (session tasks)
  kiro          import/kiro_sessions.py: a row per Kiro CLI chat; its asks feed the journal too, with per-chat offsets
  git           your commits in the repos under config "repos": a row per repo per day
  github        import/github_fetch.py over the gh CLI: PRs opened, merged and reviewed, issues opened and closed
  achievements  backfill.py: dated lines of a Markdown notes file (config "achievements")
Per-source watermarks and transcript byte offsets: <home>/import/state.json; log: <home>/import/refresh.log.
Each source re-reads [watermark - 1 day, now]. A failing source keeps its watermark and keeps ONE open TODO
"Tracker refresh failed: ..." up to date; the next clean run drops it.
--only naming kiro/transcripts together with journal (e.g. --only kiro,journal) runs the journal on just those sources.
Journal (the only step that uses tokens): new turns of each transcript since its saved offset -> ONE headless `claude -p`
call (no tools) -> validated JSONL rows `journal:<session8>:<day>:<n>` + code-checked merges. Nothing new = no call.
"""
import argparse, collections, datetime as dt, fcntl, getpass, glob, importlib.util, json, os, re, subprocess, sys, tempfile, time
os.umask(0o077)  # owner-only: every file and dir this creates is 0600/0700, and child processes inherit it

HERE = os.path.dirname(os.path.abspath(__file__))
IMP = os.path.join(HERE, 'import')
TODO = os.path.join(HERE, 'todo.py')
PY = [sys.executable, '-I', '-X', 'utf8']  # children write UTF-8 (ensure_ascii=False rows) whatever the locale
PROJECTS = os.path.join(os.path.expanduser(os.environ.get('CLAUDE_CONFIG_DIR') or '~/.claude'), 'projects')
AUTH = re.compile(r'\b(401|403)\b|AUTH |nauthent|unauthori[sz]ed|expired|not_authed|invalid_auth|credential|auth login', re.I)
SECURITY = re.compile(r'^(Review this change for security|You are a security expert|You previously flagged these candidate vulnerabilities)')
ART_BASE = r'github\.com/[\w.-]+/[\w.-]+/(?:pull|issues|commit)/\w+|(?<![\w/.-])[\w.-]+/[\w.-]+#\d+'  # + config "artifacts" (extra regex)
ART = re.compile(ART_BASE)
IDS = re.compile(r'https?://[^\s"\'<>)\]]+')  # what a tool call touched: URLs in its arguments
WORK_CATS = ('pr', 'pr-review', 'issue', 'commit', 'deep-dive', 'doc', 'tooling', 'ops', 'deploy', 'comms', 'meeting', 'planning', 'review', 'other')
MODEL, MAX_CHARS, IDLE = 'sonnet', 250_000, 1800
# per-day aggregates (transcript events, git repo-days, review days) and session tasks update in place; session rows keep their first build
UPSERT = r'tx:(?!session:)|git:|todo:|gh:'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


TM = load('todo_lib', TODO)
clean_url, scrub_urls, clip, scrub_secrets = TM.clean_url, TM.scrub_urls, TM.clip, TM.scrub_secrets  # one rule for links and for URLs in text (todo.py)
NOW = TM.now(); TODAY = NOW.date()  # main() resets both once the home (and so its time zone) is known
local = lambda d: d.astimezone(TM.zone(TM.DIR))  # an aware datetime in the home's zone
user = lambda: TM.config().get('user') or getpass.getuser()


class Failed(Exception):
    pass


def run(cmd, timeout, **kw):
    try:
        p = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout, **kw)
    except subprocess.TimeoutExpired:
        raise Failed(f'timeout after {timeout}s: {next((os.path.basename(str(c)) for c in cmd if str(c).endswith(".py")), cmd[-1])}')  # PY has flags
    if p.returncode:
        tail = ' | '.join((p.stderr.strip() or p.stdout.strip()).splitlines()[-3:])[-300:]
        raise Failed(('auth: ' if AUTH.search(tail) else 'error: ') + tail)
    return p.stdout + p.stderr


def write_atomic(path, text):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.state.')
    with os.fdopen(fd, 'w') as f:
        f.write(text); f.flush(); os.fsync(f.fileno())  # a power cut leaves the old file, never an empty one
    os.replace(tmp, path)


# ---------------------------------------------------------------- sources: each returns (files to import, problem or None[, counts])

def src_transcripts(c, lo, hi, out):
    f, tj = out('transcripts.jsonl'), out('todos.jsonl')
    run(PY + [os.path.join(IMP, 'build_transcripts.py'), f, lo, hi], 1200)
    run(PY + [os.path.join(HERE, 'extract_todos.py'), tj], 600)  # full rebuild (seconds), the import dedupes
    return [f, tj], None


def src_github(c, lo, hi, out):
    f = out('github.jsonl')
    run(PY + [os.path.join(IMP, 'github_fetch.py'), lo, hi, f], 900)
    return [f], None


def src_achievements(c, lo, hi, out):
    o = run(PY + [os.path.join(HERE, 'backfill.py')], 900)
    m = re.search(r'imported (\d+), skipped (\d+)', o)  # backfill logs straight into the store: its own counts
    return [], None, (int(m[1]), int(m[2]), 0) if m else (0, 0, 0)


def src_git(c, lo, hi, out):
    """One row per repo per day of your own commits (emails from git config + config "emails"), subjects in the evidence."""
    if not c['cfg'].get('repos'):
        raise Failed('error: config.json "repos" (the folder holding your git repos) is not set')
    root = os.path.expanduser(c['cfg']['repos'])
    if not os.path.isdir(root):  # a detached volume must not read as 'no commits' (the watermark would skip them)
        raise Failed(f'error: repos folder {root} is not there')
    repos = sorted({os.path.dirname(g) for d in range(1, 4) for g in glob.glob(os.path.join(glob.escape(root), *['*'] * d, '.git'))},
                   key=lambda r: (any(a in r for a in c['cfg'].get('repos_archive', [])), r))  # a commit in two clones counts once, for the live (non-archive) copy
    git = lambda r, *a: subprocess.run(['git', '-C', r, *a], capture_output=True, text=True, timeout=120)
    me = {e.strip().lower() for e in [git(root, 'config', '--global', 'user.email').stdout] + [git(r, 'config', 'user.email').stdout for r in repos]
          if e.strip()}
    me |= {e.lower() for e in c['cfg'].get('emails', [])}
    since = TM.parse(f'{lo} 00:00').strftime('%Y-%m-%d %H:%M:%S %z')
    rows, seen, bad = {}, set(), []
    for r in repos:
        rel = os.path.relpath(r, root)
        try:
            p = git(r, 'log', '--all', '--no-merges', f'--since={since}', '--format=%H%x09%ae%x09%aI%x09%s')
        except subprocess.TimeoutExpired:
            bad.append(f'{rel}: git log timed out after 120 s'); continue
        if p.returncode:  # an unreadable repo fails the source (watermark kept), the others still import
            bad.append(f'{rel}: {p.stderr.strip()[-150:]}'); continue
        for ln in p.stdout.splitlines():
            h, ae, when, subj = (ln.split('\t', 3) + [''] * 4)[:4]
            if ae.lower() not in me or h in seen:
                continue
            seen.add(h)
            t = local(dt.datetime.fromisoformat(when))
            day = t.strftime('%Y-%m-%d')
            if day < lo:
                continue
            row = rows.setdefault(f'git:{rel}:{day}', dict(t=t, subj=[], rel=rel, day=day))
            row['t'] = min(row['t'], t); row['subj'].append(subj.strip())
    f = out('git.jsonl')
    with open(f, 'w') as w:
        for k, r in sorted(rows.items(), key=lambda kv: kv[1]['t']):
            n, s = len(r['subj']), list(reversed(r['subj']))  # git log is newest first
            title, ev = f"{r['rel']}: {n} commit{'s' * (n > 1)} ({clip(s[0], 90)}{', …' if n > 1 else ''})", clip('; '.join(s), 1500)
            cat = project_of(c, r['rel'].split('/')[0]) if c['private'] else 'commit'  # a personal home groups by project
            if c['private']:  # commit subjects get the same scrub as personal journal rows (money, numbers, tickers, sensitive projects)
                title, ev = private_clean(c, cat, title, ev)
            w.write(json.dumps(dict(title=title, date=r['t'].strftime('%Y-%m-%d %H:%M'), category=cat, links=[],
                                    evidence=ev, source=k), ensure_ascii=False) + '\n')
    return [f], (f'error: git log failed in {len(bad)} repos, first: {bad[0]}' if bad else None)


def project_of(c, name):
    return (c['cfg'].get('aliases') or {}).get(name, name)


# ---------------------------------------------------------------- Kiro CLI conversations (import/kiro_sessions.py)

TOOLS = dict(kiro=('kiro_sessions.py', 'k', 'Kiro'))  # importer, journal session-id prefix, label
dir_form = lambda p: re.sub(r'[^A-Za-z0-9-]', '-', p.rstrip('/'))  # a folder as Claude Code names its project dir


def tool_convs(c, tool):
    """This home's chats of one tool, cached per run: their folder must pass todo.py in_home() (no folder: skipped, fail closed);
    automated runs (same patterns as Claude sessions) and empty chats dropped. Turn times move to the home's zone."""
    key = f'convs:{tool}'
    if key not in c:
        out = []
        for cv in load(f'{tool}_sessions', os.path.join(IMP, TOOLS[tool][0])).conversations():
            ws = cv['workspace']
            if not ws or not TM.in_home(dir_form(ws)) or not cv['turns'] or SECURITY.match(cv['turns'][0]['ask']):
                continue
            for t in cv['turns']:
                t['t'] = local(t['t'])
            out.append(dict(cv, proj=TM.label(dir_form(ws)), sid=TOOLS[tool][1] + re.sub(r'\W', '', cv['cid'])[:7]))
        c[key] = out
    return c[key]


def src_tool(tool):
    def src(c, lo, hi, out):
        """One session row per conversation: first ask, span, ask count, the URLs it touched, workspace."""
        f = out(f'{tool}.jsonl')
        with open(f, 'w') as w:
            for cv in tool_convs(c, tool):
                ts = cv['turns']  # every chat, not just the window: the import dedupes
                links = [] if c['private'] else list(dict.fromkeys(u for u in map(clean_url, sorted({i for t in ts for i in t['ids']})) if u))[:15]
                title = f"{TOOLS[tool][2]} session {cv['proj']} {clip(ts[0]['ask'], 80)}"  # scrubbed, then cut outside any URL
                ev = f"{ts[0]['t']:%m-%d %H:%M}→{ts[-1]['t']:%m-%d %H:%M}; {len(ts)} asks; workspace {cv['workspace']} | {tool}/{cv['cid']}"
                if c['private']:
                    if is_sensitive(c, cv['proj']):  # no raw ask at all: the scrub can't catch names or health details
                        title = f"{TOOLS[tool][2]} session {cv['proj']}"
                    title, ev = private_clean(c, cv['proj'], title, ev)
                w.write(json.dumps(dict(title=title, date=f"{ts[0]['t']:%Y-%m-%d %H:%M}", category='session', links=links, evidence=ev,
                                        source=f"{tool}:session:{cv['cid']}"), ensure_ascii=False) + '\n')
        return [f], None
    return src


SOURCES = dict(transcripts=src_transcripts, kiro=src_tool('kiro'), git=src_git, github=src_github, achievements=src_achievements)


# ---------------------------------------------------------------- journal

def text_of(c):
    if isinstance(c, str):
        return c
    return '\n'.join(b.get('text', '') for b in c or [] if isinstance(b, dict) and b.get('type') == 'text')


def squash(s, n):
    s = re.sub(r'\s+', ' ', s or '').strip()
    return s if len(s) <= n else s[:n] + ' …'


def digest(path, lines=None):
    """Turns of one transcript (or of `lines`, e.g. its new tail): each user ask (trimmed), the assistant's last text of that turn,
    the URLs its tool calls touched, and `i`, the index of the ask's line. Tool results are skipped (noise)."""
    turns, cur = [], None
    for i, raw in enumerate(open(path, errors='replace') if lines is None else lines):
        try:
            m = json.loads(raw)
        except ValueError:
            continue
        t = m.get('timestamp')
        if not t:
            continue
        c = (m.get('message') or {}).get('content')
        if m.get('type') == 'user':
            s = scrub_secrets(text_of(c)).strip()  # pasted secrets never reach the journal model
            if not s or s.startswith(('<system-reminder', '<local-command', '<command-', 'Another Claude session sent a message:')):
                continue  # teammate/agent messages are not asks: the reply that follows stays on the current turn
            when = local(dt.datetime.fromisoformat(t.replace('Z', '+00:00')))
            if 'session is being continued from a previous conversation' in s:
                turns.append(dict(t=when, kind='summary', ask=squash(s, 4000), reply='', ids=set(), i=i))
                continue
            if s.startswith('<') and not s.startswith(('<cross-session', '<agent-message')):
                continue
            cur = dict(t=when, kind='ask', ask=squash(s, 600), reply='', ids=set(), i=i)
            turns.append(cur)
        elif m.get('type') == 'assistant' and cur is not None and isinstance(c, list):
            for b in c:
                if not isinstance(b, dict):
                    continue
                if b.get('type') == 'text' and b.get('text', '').strip():
                    cur['reply'] = scrub_secrets(b['text'])  # keep the latest text = the turn's final report
                elif b.get('type') == 'tool_use':
                    cur['ids'].update(IDS.findall(json.dumps(b.get('input') or {})[:4000]))
    return turns


def transcript_files(c):
    """[(path, session id, project)] of this home's project dirs (todo.py in_home); subagent files after their parent when folding."""
    out = []
    for d in sorted(glob.glob(os.path.join(glob.escape(PROJECTS), '*'))):
        name = os.path.basename(d)
        if not os.path.isdir(d) or not TM.in_home(name):
            continue
        proj = TM.label(name)
        for f in sorted(glob.glob(os.path.join(glob.escape(d), '*.jsonl'))):
            sid = os.path.basename(f)[:-6]
            out.append((f, sid, proj))
            if c['cfg'].get('fold_subagents'):
                out += [(s, sid, proj) for s in sorted(glob.glob(os.path.join(glob.escape(d), glob.escape(sid), 'subagents', '*.jsonl')))]
    return out


def first_text(path):
    for i, raw in enumerate(open(path, errors='replace')):
        if i > 400:
            return ''
        try:
            m = json.loads(raw)
        except ValueError:
            continue
        if m.get('type') == 'user':
            s = text_of((m.get('message') or {}).get('content')).strip()
            if s and not s.startswith('<'):
                return s
    return ''


def offset_at(path, since_utc):
    """Byte offset of the first line stamped at/after since_utc (UTC ISO string)."""
    pos = 0
    with open(path, 'rb') as f:
        for raw in f:
            m = re.search(rb'"timestamp":\s*"([^"]+)"', raw)
            if m and m.group(1).decode() >= since_utc:
                return pos
            pos += len(raw)
    return pos


def new_turns(c, st):
    """Digest the bytes after each file's offset. Returns (turn list, final offsets). The last turn of a file that changed in
    the last 30 min is held back (it may still be running) and re-read next time, so a turn is never split or sent twice."""
    offs = st.setdefault('offsets', {})
    # no journal_since (an older state.json): the last good journal run, so a newly matched old transcript isn't sent whole
    since = st.get('journal_since') or (st.get('journal_runs') or [{}])[-1].get('at')
    since_utc = TM.parse(since).astimezone(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M') if since else None
    turns, final = [], {}
    for path, sid, proj in transcript_files(c) if c.get('journal_claude', True) else []:
        o = offs.get(path)
        size, mtime = os.path.getsize(path), os.path.getmtime(path)
        if o is None:
            if since_utc and dt.datetime.fromtimestamp(mtime, dt.timezone.utc).strftime('%Y-%m-%dT%H:%M') < since_utc:
                offs[path] = o = {'off': size}  # untouched since the old journal: nothing new
            else:
                o = offs[path] = {'off': offset_at(path, since_utc) if since_utc else 0}
        if 'skip' not in o:
            o['skip'] = bool(SECURITY.match(first_text(path)))  # automated security-review runs
        if size <= o['off']:
            continue
        with open(path, 'rb') as f:
            f.seek(o['off']); data = f.read()
        data = data[:data.rfind(b'\n') + 1]
        if o['skip'] or not data:
            final[path] = o['off'] + len(data); continue
        lines, starts, pos = [], [], o['off']
        for raw in data.splitlines(keepends=True):
            lines.append(raw.decode('utf-8', 'replace')); starts.append(pos); pos += len(raw)
        ts = [t for t in digest(path, lines) if t['kind'] == 'ask']  # compaction summaries restate old work: dropped
        end = pos
        if ts and time.time() - mtime < IDLE:
            end = starts[ts.pop()['i']]
        for t in ts:
            t.update(path=path, sid=sid[:8], proj=proj, start=starts[t['i']], sub='/subagents/' in path)
        turns += ts
        final[path] = end
    since_dt = TM.parse(since) if since else NOW  # no journal_since: the run start, so a first sighting never sends a whole chat history
    for tool in c.get('journal_tools', ()):  # Kiro: offset = next unread ask time in ms (stable when history is trimmed or compacted)
        for cv in tool_convs(c, tool):
            key = f"{tool}:{cv['cid']}"
            o = offs.get(key)
            if o is None:  # first sighting: only asks after journal_since, so old chats never reach the model
                o = offs[key] = {'off': next((t['i'] for t in cv['turns'] if t['t'] >= since_dt), cv['end'])}
            ts = [t for t in cv['turns'] if t['i'] >= o['off']]
            end = cv['end']
            if ts and time.time() - cv['updated'] < IDLE:
                end = ts.pop()['i']
            for t in ts:
                t.update(path=key, sid=cv['sid'], proj=cv['proj'], start=t['i'], sub=False, tool=tool)
            turns += ts
            final[key] = end
    return turns, final


def render_turns(ts):
    out, key = [], None
    for t in ts:
        if (t['sid'], t['proj']) != key:
            key = (t['sid'], t['proj']); out += ['', f'### session {t["sid"]} | project {t["proj"]}' + (f' | tool {t["tool"]}' if t.get('tool') else '')]
        ids = sorted(i for i in t['ids'] if len(i) < 140)[:12]
        out.append(f'- {t["t"]:%Y-%m-%d %H:%M}{" (subagent)" if t["sub"] else ""} ASK: {t["ask"]}')
        if t['reply']:
            out.append(f'  DONE: {squash(t["reply"], 1200)}')
        if ids:
            out.append(f'  TOUCHED: {" ".join(ids)}')
    return scrub_secrets(scrub_urls('\n'.join(out)))  # credential URLs and pasted secrets never reach the model, nor the link check


def arts(text):
    """Artifact ids in a text, GitHub URLs folded to owner/repo#n, so a link and a title naming the same PR match."""
    return {re.sub(r'^github\.com/([^/]+/[^/]+)/(?:pull|issues)/(\d+)$', r'\1#\2', m[0]) for m in ART.finditer(text)}


def existing_for(db, days):
    out = []
    for x in sorted((x for x in db['items'] if x['status'] == 'done' and (x.get('closed') or '')[:10] in days), key=lambda x: x['closed']):
        ids = sorted(arts(' '.join(x.get('links', [])) + ' ' + x['title']))[:6]
        kind = 'journal' if (x.get('source') or '').startswith('journal:') else (x.get('source') or 'manual').split(':')[0]
        out.append(f'{x["id"]} {x["closed"][:16]} ({kind}) [{x.get("category") or x["kind"]}] {x["title"][:200]}' + (f' | {", ".join(ids)}' if ids else ''))
    return '\n'.join(out) or '(none)'


PROMPT = """You turn coding-assistant session digests into <USER>'s journal, so they can answer "what did I do that day".
Input: NEW TURNS (their asks and the final replies, grouped by session), then EXISTING items already logged for those days.
Output JSONL only: one JSON object per line, no prose, no code fences. Output nothing if nothing qualifies.

1. A journal row for each distinct piece of real work finished or moved forward in the NEW turns that no EXISTING item already covers:
{"session": "<8-char id from the ### header>", "date": "YYYY-MM-DD HH:MM", "title": "...", "category": "<CATS>", "links": ["full URLs that appear in the digest"], "evidence": "outcome and numbers, at most 300 chars"}
- One row per outcome: PR opened or revised, review given, issue filed or closed, deep dive concluded, doc or plan written, tool built, message sent, decision made. Skip chit-chat, questions with no outcome, status checks that found nothing, and work still in progress with no result yet.
- Title: past tense, specific, at most 160 characters, names the artifact (owner/repo#123, a file, a doc) when there is one.
- date = the time of the ask that led to it.
- Never restate an EXISTING item. If a new turn only adds detail to one, skip it.
2. Merge proposals, where an EXISTING item and a journal item record the same piece of work:
{"merge": "<T-id of the duplicate item>", "into": "<T-id of an EXISTING (journal) item, or new:N for your N-th journal row, 1-based>"}
Only when both name the same artifact id and fall on the same or adjacent day."""
PRIVATE = """
These are personal side projects. Write at least one row per session per day with real activity, saying what was built, fixed,
researched, set up or decided that day (fold small steps into it), plus a row for each bigger distinct outcome.
Keep titles and evidence at "what was built or done" level. Never include personal details of anyone: no medical or health
details, no money amounts, prices, quantities, returns or percentages, P&L, balances, tax figures, holdings, orders, account
names, stock or fund names, and no names of people. Examples: "Built the report viewer for the household project"
(no readings, amounts or names); "Researched two options for the side project and picked one"; "Fixed the totals view in the
budgeting app". Leave "category" as "other"; the project is filled in from the session."""
# belt and braces for the personal store: money, quantities-with-units and percentages never reach todo.json
SCRUB = re.compile(r'[₹$€£]\s?[+-]?[\d,]+(?:\.\d+)?(?:\s?(?:k|K|L|lakhs?|Cr|cr|crore|M|bn)\b)?|\b(?:Rs\.?|INR|USD|EUR|GBP)\s?[\d,]+(?:\.\d+)?'
                   r'|[+-]?\d+(?:\.\d+)?\s?(?:%|percent\b|pct\b)|\b\d[\d,.]*\s?(?:k|K|lakh|lakhs|crore|crores|shares|units|rupees|rs|dollars|euros)\b', re.I)
# projects listed under "sensitive" in config.json (money, health, household): no evidence text, and no tickers/names/numbers in titles
TICKER = re.compile(r'\b[A-Z][A-Z0-9&]{2,}(?:-[A-Z]{1,3})?\b')
NUM = re.compile(r'(?<![\w.])\d[\d,.]*')
ALLOW = {'MCP', 'API', 'CSV', 'HTML', 'JSON', 'PDF', 'URL', 'LLM', 'CSS', 'XSS', 'FIFO', 'WCAG', 'CORS', 'SQL', 'DOM', 'MVP', 'PWA', 'OCR',
         'SDK', 'CLI', 'README', 'TODO', 'FAQ', 'UI', 'UX', 'IPO', 'ETF'}  # + config "allow_words" (domain acronyms to keep)


def is_sensitive(c, proj):
    """A project listed in config "sensitive", or a sub-folder label of one ("finances" covers "finances-sub")."""
    return any(proj == s or proj.startswith(s + '-') for s in c['cfg'].get('sensitive', ()))


def private_clean(c, proj, title, ev):
    title, ev = SCRUB.sub('[n]', title), SCRUB.sub('[n]', ev)
    if is_sensitive(c, proj):
        keep = ALLOW | set(c['cfg'].get('allow_words', ()))
        title = NUM.sub('[n]', TICKER.sub(lambda m: m[0] if m[0] in keep else '[x]', title))
        ev = 'details kept out of the log (sensitive project)'
    return title, ev


def call_llm(text, c):
    sys_p = PROMPT.replace('<CATS>', '|'.join(WORK_CATS)).replace('<USER>', user()) + (PRIVATE if c['private'] else '')
    # --bare: no hooks, plugins, MCP, CLAUDE.md or memory, and (unlike --safe-mode) the system prompt is honoured
    try:
        with tempfile.TemporaryDirectory() as cwd:  # an empty private dir: no project files, nothing shared
            p = subprocess.run(['claude', '-p', '--bare', '--tools', '', '--no-session-persistence', '--output-format', 'json',
                                '--model', c['cfg'].get('model') or MODEL, '--system-prompt', sys_p], input=scrub_secrets(text),
                               capture_output=True, text=True, timeout=1800, cwd=cwd)
    except (OSError, subprocess.TimeoutExpired) as e:  # claude not on PATH, or hung: a journal failure, not a crash of the run
        raise Failed(f'error: claude -p: {type(e).__name__}: {e}'[:300])
    try:
        r = json.loads(p.stdout)
    except ValueError:
        raise Failed(('auth: ' if AUTH.search(p.stderr + p.stdout) else 'error: ') + f'claude -p: {(p.stderr or p.stdout)[-300:]}')
    if r.get('is_error'):
        raise Failed(f'error: claude -p: {str(r.get("result"))[:300]}')
    u = r.get('usage') or {}
    use = dict(input=u.get('input_tokens', 0) + u.get('cache_creation_input_tokens', 0) + u.get('cache_read_input_tokens', 0),
               output=u.get('output_tokens', 0), usd=round(r.get('total_cost_usd') or 0, 4), model=','.join(r.get('modelUsage') or {}))
    return r.get('result') or '', use


def validate(out, ts, digest_txt, db, c):
    """Model JSONL -> (journal rows with source keys, merge pairs, rejected count). refresh.py builds the keys, not the model."""
    days = {}
    for t in ts:
        days.setdefault(t['sid'], set()).add(f'{t["t"]:%Y-%m-%d}')
    proj = {t['sid']: t['proj'] for t in ts}
    nmax = {}
    for x in db['items']:
        m = re.match(r'journal:(\w+):(\d{4}-\d\d-\d\d):(\d+)$', x.get('source') or '')  # any session-id length (short Kiro ids)
        if m:
            nmax[m[1], m[2]] = max(nmax.get((m[1], m[2]), 0), int(m[3]))
    rows, merges, bad, ordinal = [], [], 0, []  # ordinal[k]: index in rows of the model's (k+1)-th journal row, None if rejected
    for ln in out.splitlines():
        ln = ln.strip()
        if not ln.startswith('{'):
            continue
        try:
            r = json.loads(ln)
        except ValueError:
            bad += 1; continue
        if 'merge' in r:
            if re.fullmatch(r'T-\d+', str(r.get('merge'))) and re.fullmatch(r'T-\d+|new:\d+', str(r.get('into'))):
                merges.append((r['merge'], r['into']))
            else:
                bad += 1
            continue
        sid, date, title = str(r.get('session', ''))[:8], str(r.get('date', '')), scrub_urls(str(r.get('title', '')).strip())
        ordinal.append(None)
        if sid not in days or not valid_time(date) or date[:10] not in days[sid] or not 8 <= len(title) <= 300:
            bad += 1; continue
        day = date[:10]
        nmax[sid, day] = nmax.get((sid, day), 0) + 1
        cat = proj[sid] if c['private'] else (r.get('category') if r.get('category') in WORK_CATS else 'other')
        links = [] if c['private'] and is_sensitive(c, cat) else safe_links(r.get('links'), digest_txt)
        ev = clip(str(r.get('evidence') or title), 400)  # scrub the whole text first: a cut URL would hide its secret
        if c['private']:
            title, ev = private_clean(c, cat, title, ev)
        title, ev = scrub_urls(title), scrub_urls(ev)  # a URL the model copied into text gets the links' rule
        ordinal[-1] = len(rows)
        rows.append(dict(title=title, date=date, category=cat, links=links,
                         evidence=f'{ev} (session {sid})', source=f'journal:{sid}:{day}:{nmax[sid, day]}'))
    validate.ordinal = ordinal
    return rows, merges, bad


def safe_links(cand, digest_txt):
    """Model-proposed links: kept only if the exact URL is in the digest (the model can't invent one), through clean_url."""
    return list(dict.fromkeys(clean_url(l) for l in cand if isinstance(l, str) and l.startswith('https://') and l in digest_txt and clean_url(l)))[:10] \
        if isinstance(cand, list) else []


def valid_time(s):
    """'YYYY-MM-DD HH:MM' that is a real time: a model's '25:99' would break every later render of the store."""
    try:
        return bool(re.fullmatch(r'\d{4}-\d\d-\d\d \d\d:\d\d', s)) and bool(dt.datetime.strptime(s, '%Y-%m-%d %H:%M'))
    except ValueError:
        return False


def merge_ok(dup, keep, digest_txt=None):
    """Code check for a model-proposed merge: same artifact id, same or adjacent day, narrative (journal) keeper."""
    if not dup or not keep or dup is keep or dup['status'] != 'done' or keep['status'] != 'done':
        return False
    if not (keep.get('source') or '').startswith('journal:'):
        return False
    art = lambda x: arts(' '.join(x.get('links', [])) + ' ' + x['title'])
    d = lambda x: dt.date.fromisoformat((x.get('closed') or x['created'])[:10])
    shared = art(dup) & art(keep)
    if digest_txt is not None:  # text the model was shown can't merge away an item it never saw an id of
        shown = arts(digest_txt)
        shared = {i for i in shared if i in digest_txt or i in shown}
    return bool(shared) and abs((d(dup) - d(keep)).days) <= 1


def journal(c, st, say):
    p = st.get('journal_pending')
    if p:  # the last run died between importing a chunk and saving its offsets: finish that chunk (the import dedupes on source keys)
        if os.path.exists(p['file']):  # chunk file gone: keep the old offsets, so its turns are read and sent again
            if os.path.getsize(p['file']):
                c['todo']('import', p['file'])
            for path, off in p['offs'].items():
                st.setdefault('offsets', {}).setdefault(path, {})['off'] = off
        st.pop('journal_pending'); c['save']()
        say(f'journal: finished an interrupted chunk ({os.path.basename(p["file"])})')
    try:
        ts, final = new_turns(c, st)
    except Failed:
        raise
    except Exception as e:  # an unreadable transcript or chat store is a recorded journal failure (offsets kept), not a crash of the run
        raise Failed(f'error: journal input: {type(e).__name__}: {e}'[:300])
    offs = st['offsets']
    touched = {t['path'] for t in ts}
    for path, end in final.items():  # files with nothing to send (security runs, a held-back last turn): advance now
        if path not in touched:
            offs[path]['off'] = end
    if not ts:
        say('journal: nothing new, 0 LLM calls')
        return dict(calls=0, rows=0)
    say('journal: new turns ' + ', '.join(f'{k} {v}' for k, v in sorted(collections.Counter(t.get('tool', 'claude') for t in ts).items())))
    chunks, cur, size = [], [], 0
    for t in ts:  # ponytail: chunking only matters for a backfill; a daily delta is one call
        n = len(t['ask']) + len(t['reply'][:1200]) + 200
        if cur and size + n > MAX_CHARS:
            chunks.append(cur); cur, size = [], 0
        cur.append(t); size += n
    chunks.append(cur)
    tot = dict(calls=0, rows=0, merged=0, rejected=0, input=0, output=0, usd=0.0)
    for k, ch in enumerate(chunks):
        db = c['db']()
        dtxt = render_turns(ch)
        days = {f'{t["t"]:%Y-%m-%d}' for t in ch}
        days |= {(dt.date.fromisoformat(d) + dt.timedelta(days=s)).isoformat() for d in list(days) for s in (-1, 1)}
        text = f'NEW TURNS\n{dtxt}\n\nEXISTING items on these days (id, closed, source kind, [category], title | artifact ids)\n{existing_for(db, days)}\n'
        out, use = call_llm(text, c)
        tot['calls'] += 1
        if not c['private']:  # what the model said, for audits (never kept for the personal store: it is unscrubbed)
            write_atomic(os.path.join(c['out_dir'], f'journal-{NOW:%Y%m%d-%H%M}-{k}.raw.txt'), out)
        for key in ('input', 'output', 'usd'):
            tot[key] += use[key]
        rows, merges, bad = validate(out, ch, dtxt, db, c)
        tot['rejected'] += bad
        if out.strip() and not rows and not merges:  # prose, a refusal or only malformed rows: keep the offsets, retry next run
            raise Failed(f'error: journal chunk {k + 1}: model output had no valid rows ({bad} invalid, {len(out)} chars); nothing saved')
        f = os.path.join(c['out_dir'], f'journal-{NOW:%Y%m%d-%H%M}-{k}.jsonl')
        write_atomic(f, ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows))
        later = {}
        for t in [t for chx in chunks[k + 1:] for t in chx]:
            later.setdefault(t['path'], t['start'])
        newoffs = {path: later.get(path, final[path]) for path in {t['path'] for t in ch}}
        st['journal_pending'] = dict(file=f, offs=newoffs)  # saved before the import: a crash after it can't log the chunk twice
        c['save']()
        if rows:
            c['todo']('import', f)
        tot['rows'] += len(rows)
        for dup, into in merges:
            db = c['db']()  # re-read per proposal: an earlier merge may have dropped either side (reciprocal proposals)
            by_id = {x['id']: x for x in db['items']}
            by_src = {x.get('source'): x for x in db['items'] if x.get('source')}
            ordn = validate.ordinal
            k_ = ordn[int(into[4:]) - 1] if into.startswith('new:') and 0 < int(into[4:]) <= len(ordn) else None
            keep = (by_src.get(rows[k_]['source']) if k_ is not None else None) if into.startswith('new:') else by_id.get(into)
            if merge_ok(by_id.get(dup), keep, dtxt):
                try:
                    c['todo']('merge', dup, '--into', keep['id']); tot['merged'] += 1
                except Failed as e:
                    say(f'journal: merge {dup} -> {keep["id"]} refused: {e}')
            else:
                tot['rejected'] += 1
        for path, off in newoffs.items():
            offs[path]['off'] = off
        st.pop('journal_pending', None)
        c['save']()
        say(f'journal chunk {k + 1}/{len(chunks)}: {len(ch)} turns, {len(dtxt) // 1024} KB digest -> {len(rows)} rows, '
            f'{len(merges)} merges proposed, {bad} rejected; tokens in {use["input"]} out {use["output"]} ${use["usd"]} ({use["model"]})')
    return tot


# ---------------------------------------------------------------- main

def selftest():
    """refresh.py --selftest: journal input, link filter, validation, personal scrub, offsets (temp dirs only)."""
    import shutil
    global PROJECTS
    tmp, old = tempfile.mkdtemp(), (TM.DIR, PROJECTS)
    try:
        TM.DIR, PROJECTS = os.path.join(tmp, 'home'), os.path.join(tmp, 'projects')  # no config.json: every project dir, the local zone
        dig = 'ASK fix example-org/widgets#12; see https://docs.example.dev/guide'
        assert safe_links(['https://docs.example.dev/guide', 'https://evil.example/?q=1', 'https://github.com/example-org/widgets/pull/99',
                           'http://docs.example.dev/guide'], dig) == ['https://docs.example.dev/guide'], 'link filter'
        repos = os.path.join(tmp, 'repos'); r = os.path.join(repos, 'finances')
        os.makedirs(r)
        g = lambda *a: subprocess.run(['git', '-C', r, *a], capture_output=True, text=True, check=True)
        g('init', '-q'); g('config', 'user.email', 'me@example.com'); g('config', 'user.name', 'me')
        g('commit', '-q', '--allow-empty', '-m', 'Sold 40 shares of ACME at $1,520 (+12%)')
        c = dict(private=True, cfg=dict(repos=repos, emails=['me@example.com'], sensitive=['finances']))
        f = os.path.join(tmp, 'git.jsonl')
        src_git(c, TODAY.isoformat(), (TODAY + dt.timedelta(days=1)).isoformat(), lambda fn: f)
        row = json.loads(open(f).read())
        assert not re.search(r'40|1,520|12|ACME', row['title']) and row['evidence'].startswith('details kept out') and row['category'] == 'finances', row
        c['private'], c['cfg']['sensitive'] = False, []
        src_git(c, TODAY.isoformat(), (TODAY + dt.timedelta(days=1)).isoformat(), lambda fn: f)
        row = json.loads(open(f).read())
        assert 'ACME' in row['title'] and row['category'] == 'commit', 'work home rows must stay unscrubbed'
        try:
            src_git(dict(c, cfg=dict(repos=os.path.join(tmp, 'gone'))), TODAY.isoformat(), TODAY.isoformat(), lambda fn: f); raise AssertionError('missing repos ok')
        except Failed as e:
            assert 'not there' in str(e)
        cs = dict(cfg=dict(sensitive=['finances']))
        assert is_sensitive(cs, 'finances') and is_sensitive(cs, 'finances-sub') and not is_sensitive(cs, 'financesx'), 'sensitive by prefix'
        assert private_clean(dict(cfg={}), 'x', 'paid 500 rupees, 12k and 12 percent', '')[0] == 'paid [n], [n] and [n]', 'scrub gaps'
        assert valid_time('2026-11-20 23:59') and not valid_time('2026-11-20 25:99')
        sig = 'https://bucket.store.example/k.pdf?X-Amz-Signature=abc&X-Amz-Security-Token=t'
        vt = [dict(sid='abcd1234', t=TM.parse('2026-11-20 09:00'), proj='p')]
        vr, _, vb = validate(json.dumps(dict(session='abcd1234', date='2026-11-20 10:00', title=f'Shared the report {sig}', evidence=f'link {sig}')),
                             vt, '', {'items': []}, dict(private=False, cfg={}))
        assert vb == 0 and 'X-Amz' not in vr[0]['title'] + vr[0]['evidence'] and '[link removed]' in vr[0]['title'], vr
        lev = 'w ' * 190 + 'https://bucket.store.example/' + 'k' * 30 + '?X-Amz-Signature=abc'  # crosses the 400-char cut
        vr, _, vb = validate(json.dumps(dict(session='abcd1234', date='2026-11-20 10:00', title='Long evidence row', evidence=lev)), vt, '',
                             {'items': []}, dict(private=False, cfg={}))
        assert vb == 0 and 'X-Amz' not in vr[0]['evidence'] and 'kkkk' not in vr[0]['evidence'], vr
        mk = lambda title, src, links=(): dict(status='done', title=title, source=src, links=list(links), closed='2026-11-20 10:00')
        pr = mk('Opened PR example-org/widgets#12: Add export', 'gh:pr:example-org/widgets#12:opened', ['https://github.com/example-org/widgets/pull/12'])
        jr = mk('Added the CSV export (example-org/widgets#12)', 'journal:abcd1234:2026-11-20:1')
        assert merge_ok(pr, jr, 'ASK open a PR for example-org/widgets#12') and not merge_ok(pr, jr, 'ASK something else'), 'merge check'
        assert not merge_ok(jr, pr) and not merge_ok(pr, mk('Other work on widgets#3', 'journal:abcd1234:2026-11-20:2')), 'keeper must be journal, same id'
        d = os.path.join(PROJECTS, '-home-me-widgets'); os.makedirs(d)  # a Claude Code transcript: one ask, one reply, one URL touched
        tx = os.path.join(d, 's1.jsonl')
        open(tx, 'w').write(''.join(json.dumps(m) + '\n' for m in (
            dict(type='user', timestamp='2026-11-20T09:00:00Z', message=dict(content='add the export, token=hunter2, see https://u:pw@files.example/x')),
            dict(type='assistant', timestamp='2026-11-20T09:05:00Z', message=dict(content=[
                dict(type='tool_use', input=dict(command='gh pr view https://github.com/example-org/widgets/pull/12')),
                dict(type='text', text='Done: export added.')])))))
        os.utime(tx, (time.time() - 7200,) * 2)
        st = dict(journal_since='2026-11-19 00:00')
        ts, final = new_turns(dict(cfg={}, journal_tools=[]), st)
        assert [(t['ask'], t['reply'], t['proj'], t['ids']) for t in ts] == [('add the export, [secret removed] see https://u:pw@files.example/x', 'Done: export added.',
                                                                             'widgets', {'https://github.com/example-org/widgets/pull/12'})], ts
        assert final == {tx: os.path.getsize(tx)} and 'ASK: add the export' in render_turns(ts) and 'u:pw' not in render_turns(ts), final
        T = lambda k, hr: dict(t=TM.parse(f'2026-11-20 {hr:02d}:00'), kind='ask', ask=f'ask {k}', reply='ok', ids=set(), i=k)
        cv = dict(tool='kiro', cid='c1', workspace='/x', updated=time.time() - 7200, end=3, turns=[T(0, 9), T(2, 11)], proj='x', sid='kc1')
        old_cv = dict(cv, cid='c0', turns=[T(0, 8)], end=1)  # untouched since journal_since: never sent
        c = {'cfg': {}, 'journal_claude': False, 'journal_tools': ['kiro'], 'convs:kiro': [cv, old_cv]}
        st = dict(journal_since='2026-11-20 08:30')
        ts, final = new_turns(c, st)
        assert [t['ask'] for t in ts] == ['ask 0', 'ask 2'] and ts[0]['sid'] == 'kc1' and final == {'kiro:c1': 3, 'kiro:c0': 1}, (ts, final)
        for k, e in final.items():
            st['offsets'][k]['off'] = e
        assert new_turns(c, st)[0] == [], 'a second run re-sent turns'
        cv['turns'].append(T(5, 12)); cv['end'], cv['updated'] = 6, time.time()  # a new ask in a chat still running: held back
        ts, final = new_turns(c, st)
        assert ts == [] and final['kiro:c1'] == 5, final
        assert new_turns(dict(c, **{'convs:kiro': [dict(cv, cid='c9')]}), {})[0] == [], 'no journal_since: the run start, not the whole chat'
        assert '| tool kiro' in render_turns([dict(T(9, 13), sid='kc1', proj='x', sub=False, tool='kiro')])
        calls, pend = [], os.path.join(tmp, 'pending.jsonl')  # a chunk imported but not checkpointed: finished, not re-sent
        open(pend, 'w').write('{"title": "x"}\n')
        st = {'offsets': {'kiro:c1': {'off': 0}}, 'journal_pending': {'file': pend, 'offs': {'kiro:c1': 7}}}
        r = journal(dict(cfg={}, journal_claude=False, journal_tools=[], todo=lambda *a: calls.append(a), save=lambda: None), st, lambda m: None)
        assert calls == [('import', pend)] and st['offsets']['kiro:c1']['off'] == 7 and 'journal_pending' not in st and r['calls'] == 0, (calls, st)
        st = {'offsets': {'kiro:c1': {'off': 0}}, 'journal_pending': {'file': pend + '.gone', 'offs': {'kiro:c1': 7}}}
        journal(dict(cfg={}, journal_claude=False, journal_tools=[], todo=lambda *a: calls.append(a), save=lambda: None), st, lambda m: None)
        assert st['offsets']['kiro:c1']['off'] == 0 and len(calls) == 1, 'a lost chunk must not advance the offsets'
        assert os.stat(f).st_mode & 0o777 == 0o600, 'umask: import outputs must be owner-only'
        print('selftest ok')
    finally:
        TM.DIR, PROJECTS = old
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    global NOW, TODAY
    if '--selftest' in sys.argv:
        return selftest()
    a = argparse.ArgumentParser()
    a.add_argument('--home', default=os.environ.get('TODO_HOME') or HERE)
    a.add_argument('--no-llm', action='store_true')
    a.add_argument('--only', help='comma list of sources (and/or "journal") to run this time')
    a.add_argument('--since', help="first run: 'YYYY-MM-DD[ HH:MM]' start for sources without a watermark and for the journal")
    o = a.parse_args()
    home = os.path.abspath(o.home)
    TM.DIR = os.environ['TODO_HOME'] = home  # importers load todo.py too: same home, same config.json and time zone
    NOW = TM.now(); TODAY = NOW.date()
    cfgf = os.path.join(home, 'config.json')
    def fatal(msg):  # a broken config or state file stops the run loudly (a {} fallback would run the wrong sources or redo the journal)
        os.makedirs(os.path.join(home, 'import'), mode=0o700, exist_ok=True)
        with open(os.path.join(home, 'import', 'refresh.log'), 'a') as f:
            f.write(f'{TM.ts()} refresh not started: {msg}\n')
        print(f'refresh not started: {msg}', file=sys.stderr)
        return 2
    try:
        cfg = json.load(open(cfgf)) if os.path.exists(cfgf) else {}
    except ValueError as e:
        return fatal(f'{cfgf} is not valid JSON ({e}); fix it and re-run')
    for k, v in (cfg.get('env') or {}).items():  # settings for the import scripts (e.g. GH_HOST, TRACKER_KIRO_DB); a real env var wins
        os.environ.setdefault(k, str(v))
    globals()['PROJECTS'] = os.path.join(os.path.expanduser(os.environ.get('CLAUDE_CONFIG_DIR') or '~/.claude'), 'projects')  # as the importers see it
    if cfg.get('artifacts'):  # extra artifact id patterns for the journal's merge check (e.g. a tracker's ticket key)
        globals()['ART'] = re.compile(ART_BASE + '|' + cfg['artifacts'])
    private = cfg.get('profile') == 'personal'
    names = cfg.get('sources') or (['git'] if private else ['transcripts', 'kiro'])
    unknown = [n for n in names if n not in SOURCES]
    if unknown:
        return fatal(f'unknown sources in config.json: {", ".join(unknown)} (known: {", ".join(SOURCES)})')
    only = set(o.only.split(',')) if o.only else None
    imp_dir = os.path.join(home, 'import'); out_dir = os.path.join(imp_dir, 'refresh')
    os.makedirs(out_dir, mode=0o700, exist_ok=True)
    sp, logp = os.path.join(imp_dir, 'state.json'), os.path.join(imp_dir, 'refresh.log')
    lock = open(os.path.join(imp_dir, 'refresh.lock'), 'a')  # one refresh per home: a manual run never overlaps the nightly one
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f'another refresh of {home} is running; not starting', file=sys.stderr)
        return 2
    for root, dirs, files in os.walk(home):  # files made before umask 077 keep their old mode on rewrite: tighten them once
        dirs[:] = [x for x in dirs if x != '.git']
        for n in dirs + files:
            q = os.path.join(root, n)
            st_ = os.lstat(q)
            if st_.st_mode & 0o077 and not os.path.islink(q) and st_.st_uid == os.getuid():
                os.chmod(q, 0o700 if (os.path.isdir(q) or st_.st_mode & 0o100) else 0o600)  # owner-only; executables stay runnable
    try:
        st = json.load(open(sp)) if os.path.exists(sp) else {}
    except ValueError as e:
        return fatal(f'{sp} is not valid JSON ({e}); restore it from a backup or delete it (the next run then starts at --since)')
    since = o.since or st.get('since') or f'{TODAY - dt.timedelta(days=7)}'  # first run without --since: last 7 days, not all history
    if since and 'since' not in st:
        st['since'] = since
    if 'journal_since' not in st and 'offsets' not in st:
        st['journal_since'] = (since if len(since) > 10 else since + ' 00:00') if since else None
    save = lambda: write_atomic(sp, json.dumps(st, indent=1, ensure_ascii=False))

    def say(msg):
        line = f'{TM.ts()} {msg}'
        print(line, flush=True)
        with open(logp, 'a') as f:
            f.write(line + '\n')

    def todo(*args):
        return run(PY + [TODO, '--home', home, *args, '--by', 'refresh'], 900)

    c = dict(home=home, cfg=cfg, private=private, out_dir=out_dir, todo=todo, save=save,
             db=lambda: json.load(open(os.path.join(home, 'todo.json'))) if os.path.exists(os.path.join(home, 'todo.json')) else {'items': []})
    # --only naming conversation sources (transcripts, kiro) scopes the journal to those; otherwise it reads all of them
    scoped = bool(only and only & {'transcripts', *TOOLS})
    c['journal_claude'] = not scoped or 'transcripts' in only
    c['journal_tools'] = [t for t in TOOLS if t in names and (not scoped or t in only)]
    say(f'refresh start home={home} sources={",".join(names)}' + (f' only={o.only}' if only else ''))
    wms, failed = st.setdefault('watermarks', {}), set(st.get('failed', [])) & {*names, 'journal'}  # a source taken out of config can't stay failed
    res, at = st.setdefault('results', {}), TM.ts(NOW)  # per-source result of its last run, for the dashboard panel
    st['sources'] = names
    st['last_run'] = dict(start=at)  # saved first, so a run that dies shows as 'no end logged' on the dashboard
    save()
    hi = (TODAY + dt.timedelta(days=1)).isoformat()
    for name in names:
        if only and name not in only:
            continue
        wm = wms.get(name) or since
        lo = (dt.date.fromisoformat(wm[:10]) - dt.timedelta(days=1)).isoformat() if wm else '1970-01-01'
        t0 = time.time()
        out = lambda fn, name=name: os.path.join(out_dir, f'{name}-{fn}' if not fn.startswith(name) else fn)
        try:
            files, problem, *cnt = SOURCES[name](c, lo, hi, out)
            n, s, u = cnt[0] if cnt else (0, 0, 0)
            for f in files:
                if os.path.exists(f) and os.path.getsize(f):
                    m = re.search(r'imported (\d+), skipped (\d+), updated (\d+)', todo('import', f, '--upsert', UPSERT))
                    n += int(m[1]); s += int(m[2]); u += int(m[3])
            if problem:
                raise Failed(problem + f' (imported {n} anyway)')
            wms[name] = at
            failed.discard(name)
            res[name] = dict(at=at, ok=True, imported=n, updated=u, skipped=s)
            say(f'{name}: ok window {lo}..{TODAY} imported {n}, updated {u}, skipped {s} ({time.time() - t0:.0f}s)')
        except Failed as e:
            failed.add(name); res[name] = dict(at=at, ok=False, error=clip(str(e), 300))  # error text can quote a URL
            say(f'{name}: FAILED window {lo}..{TODAY}, watermark kept at {wms.get(name)}: {e}')
        except Exception as e:  # a bug in one source must not stop the others
            failed.add(name); res[name] = dict(at=at, ok=False, error=clip(f'bug: {type(e).__name__}: {e}', 300))
            say(f'{name}: FAILED (bug) {type(e).__name__}: {e}')
        st['failed'] = sorted(failed); save()
    if not o.no_llm and (not only or 'journal' in only):
        try:
            r = journal(c, st, say)
            if c['journal_claude']:  # a run scoped to kiro doesn't prove the Claude Code journal works: status left as it was
                failed.discard('journal'); res['journal'] = dict(at=at, ok=True, imported=r['rows'], updated=r.get('merged', 0))
                st.setdefault('journal_runs', []).append(dict(at=at, **r))
            say(('journal: ' if c['journal_claude'] else f'journal (scoped to {",".join(c["journal_tools"])}) ') + f'{r["calls"]} LLM calls, {r["rows"]} new rows' + (f', {r["merged"]} merged, {r["rejected"]} rejected, tokens in {r["input"]} '
                                                                          f'out {r["output"]}, ${r["usd"]:.4f}' if r['calls'] else ''))
        except Failed as e:
            failed.add('journal'); res['journal'] = dict(at=at, ok=False, error=str(e)[:300]); say(f'journal: FAILED, offsets kept: {e}')
        except Exception as e:  # a bug must still end the run properly: status recorded, failure TODO updated, dashboard rendered
            failed.add('journal'); res['journal'] = dict(at=at, ok=False, error=f'bug: {type(e).__name__}: {e}'[:300])
            say(f'journal: FAILED (bug), offsets kept: {type(e).__name__}: {e}')
        st['failed'] = sorted(failed); save()
    # one open TODO tracks failures; dropped on the first run where nothing is failing
    db = c['db']()
    open_t = next((x for x in db['items'] if x['title'].startswith('Tracker refresh failed:') and x['status'] not in ('done', 'dropped')), None)
    if failed:
        title = f'Tracker refresh failed: {", ".join(sorted(failed))}'
        try:
            if open_t and open_t['title'] != title:
                todo('update', open_t['id'], '--title', title, '--note', f'see {logp}')
            elif not open_t:
                todo('add', title, '--kind', 'task', '--note', f'see {logp}; rerun: python3 -I {__file__} --home {home}')
        except Failed as e:
            say(f'could not record the failure TODO: {e}')
    elif open_t:
        try:
            todo('drop', open_t['id'], '--reason', f'clean refresh run {at}')  # drop: never listed as work done
        except Failed as e:  # e.g. a session has claimed it while fixing the failure
            say(f'could not close the failure TODO: {e}')
    say('refresh end: ' + ('clean' if not failed else 'failed: ' + ', '.join(sorted(failed))))
    st['last_run'] = dict(start=at, end=TM.ts(), ok=not failed)
    save()
    try:
        todo('render')  # the dashboard's refresh panel reads state.json at render time
    except Failed as e:
        say(f'could not re-render the dashboard: {e}')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
