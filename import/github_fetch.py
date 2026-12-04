#!/usr/bin/env python3
"""Read-only: your GitHub activity through the gh CLI, as import rows (one JSON object per line).

Rows, keyed so a re-run dedupes:  PRs you opened (gh:pr:<owner/repo>#<n>:opened) and that were merged (...:merged), issues you
opened (gh:issue:...:opened) and closed yourself (...:closed), and PRs of others you reviewed (gh:review:...:<day>, one per PR per day).
Search has no "closed by" qualifier, so closures come from issues you were involved in (author, assignee, commenter, mentioned).
The window is [LO, HI) by date, through the search API (`gh api search/issues`, 1000 results per query at most), plus one call
per reviewed PR (its reviews) and per closed issue (who closed it). Only GET requests. Needs `gh auth login`; for GitHub
Enterprise set GH_HOST (config.json "env").
usage: python3 -I github_fetch.py LO HI out.jsonl     (YYYY-MM-DD, HI exclusive)
       python3 -I github_fetch.py --selftest
"""
import datetime as dt, importlib.util, json, os, subprocess, sys
os.umask(0o077)  # owner-only: every file and dir this creates is 0600/0700
_tm = importlib.util.spec_from_file_location('todo_lib', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'todo.py'))
TM = importlib.util.module_from_spec(_tm); _tm.loader.exec_module(TM)  # the home's time zone (config.json "timezone")


def gh(path, **params):
    """GET one API path through gh; the parsed JSON. Any failure (gh missing, not logged in, rate limit) stops the run with gh's message."""
    try:
        p = subprocess.run(['gh', 'api', '-X', 'GET', path] + [a for k, v in params.items() for a in ('-f', f'{k}={v}')],
                           capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        sys.exit(f'gh api {path}: {type(e).__name__}: {e}')
    if p.returncode:
        sys.exit(f'gh api {path}: {(p.stderr or p.stdout).strip()[-300:]}')
    return json.loads(p.stdout)


def search(api, q):
    out = []
    for page in range(1, 11):  # the search API stops at 1000 results
        r = api('search/issues', q=q, per_page=100, page=page)
        out += r['items']
        if len(r['items']) < 100 or len(out) >= r['total_count']:
            break
    return out


def rows(lo, hi, api=gh):
    me = api('user')['login']
    span = f'{lo}..{dt.date.fromisoformat(hi) - dt.timedelta(days=1)}'
    at = lambda s: dt.datetime.fromisoformat(s.replace('Z', '+00:00')).astimezone(TM.zone(TM.DIR))
    out = []

    def row(it, verb, kind, when, cat, key):
        repo = it['repository_url'].split('/repos/', 1)[1]
        ref = f"{repo}#{it['number']}"
        out.append(dict(title=f"{verb} {kind} {ref}: {it['title']}", date=TM.ts(at(when)), category=cat, links=[it['html_url']],
                        evidence=f"{verb.lower()} on GitHub: {it['html_url']}", source=f"gh:{key.format(ref=ref)}"))
        return repo
    for it in search(api, f'type:pr author:{me} created:{span}'):
        row(it, 'Opened', 'PR', it['created_at'], 'pr', 'pr:{ref}:opened')
    for it in search(api, f'type:pr author:{me} merged:{span}'):
        row(it, 'Merged', 'PR', it['pull_request']['merged_at'], 'pr', 'pr:{ref}:merged')
    for it in search(api, f'type:issue author:{me} created:{span}'):
        row(it, 'Opened', 'issue', it['created_at'], 'issue', 'issue:{ref}:opened')
    for it in search(api, f'type:issue involves:{me} closed:{span}'):
        repo = it['repository_url'].split('/repos/', 1)[1]
        if ((api(f"repos/{repo}/issues/{it['number']}").get('closed_by') or {}).get('login')) == me:  # closed by you, not just near you
            row(it, 'Closed', 'issue', it['closed_at'], 'issue', 'issue:{ref}:closed')
    for it in search(api, f'type:pr reviewed-by:{me} -author:{me} updated:>={lo}'):
        repo, days = it['repository_url'].split('/repos/', 1)[1], {}
        for rv in api(f"repos/{repo}/pulls/{it['number']}/reviews", per_page=100):  # ponytail: first 100 reviews of a PR
            t = rv.get('submitted_at') and at(rv['submitted_at'])
            if (rv.get('user') or {}).get('login') == me and t and lo <= f'{t:%Y-%m-%d}' < hi:
                days.setdefault(f'{t:%Y-%m-%d}', []).append((t, rv.get('state', '').lower().replace('_', ' ')))
        for day, rs in days.items():
            row(it, 'Reviewed', 'PR', min(rs)[0].isoformat(), 'pr-review', 'review:{ref}:' + day)
            out[-1]['evidence'] = f"{len(rs)} review{'s' * (len(rs) > 1)} ({', '.join(sorted({s for _, s in rs}))}): {it['html_url']}"
    return out


def selftest():
    """Canned API answers (synthetic): every row kind, reviews grouped per day, issues closed by someone else left out."""
    TM.DIR = '/nonexistent'  # no config.json: the local zone
    item = lambda repo, n, title, **k: dict(repository_url=f'https://api.github.com/repos/{repo}', number=n, title=title,
                                            html_url=f'https://github.com/{repo}/{"pull" if "pull_request" in k else "issues"}/{n}', **k)
    pr = item('example-org/widgets', 7, 'Add export', created_at='2026-11-20T09:00:00Z', pull_request=dict(merged_at='2026-11-21T10:00:00Z'))
    other = item('example-org/api', 3, 'Paginate search', updated_at='2026-11-22T12:00:00Z', pull_request=dict(merged_at=None))
    iss = item('example-org/widgets', 8, 'Export drops rows', created_at='2026-11-20T11:00:00Z', closed_at='2026-11-21T09:00:00Z')
    nope = item('example-org/widgets', 9, 'Closed by a teammate', closed_at='2026-11-21T09:30:00Z')
    found = {'type:pr author:me-example created:': [pr], 'type:pr author:me-example merged:': [pr], 'type:issue author:me-example created:': [iss],
             'type:issue involves:me-example closed:': [iss, nope], 'type:pr reviewed-by:me-example': [other]}
    rv = lambda who, t, s: dict(user=dict(login=who), submitted_at=t, state=s)

    def fake(path, **p):
        if path == 'user':
            return dict(login='me-example')
        if path == 'search/issues':
            hits = next(v for k, v in found.items() if p['q'].startswith(k))
            return dict(total_count=len(hits), items=hits if p['page'] == 1 else [])
        if path.endswith('/reviews'):
            return [rv('me-example', '2026-11-22T10:00:00Z', 'COMMENTED'), rv('me-example', '2026-11-22T11:00:00Z', 'CHANGES_REQUESTED'),
                    rv('someone-else', '2026-11-22T11:30:00Z', 'APPROVED'), rv('me-example', '2026-11-30T10:00:00Z', 'APPROVED')]
        return dict(closed_by=dict(login='me-example' if path.endswith('/8') else 'someone-else'))
    rs = rows('2026-11-19', '2026-11-29', fake)
    src = [r['source'] for r in rs]
    assert src == ['gh:pr:example-org/widgets#7:opened', 'gh:pr:example-org/widgets#7:merged', 'gh:issue:example-org/widgets#8:opened',
                   'gh:issue:example-org/widgets#8:closed', 'gh:review:example-org/api#3:2026-11-22'], src
    assert rs[1]['title'] == 'Merged PR example-org/widgets#7: Add export' and rs[1]['links'] == ['https://github.com/example-org/widgets/pull/7'], rs[1]
    assert rs[4]['category'] == 'pr-review' and rs[4]['evidence'].startswith('2 reviews (changes requested, commented)'), rs[4]
    assert all(TM.okdate(r['date']) for r in rs), 'dates in the store format'
    print('selftest ok')


if __name__ == '__main__':
    if '--selftest' in sys.argv:
        selftest()
    else:
        lo, hi, f = sys.argv[1:4]
        rs = rows(lo, hi)
        with open(f, 'w') as w:
            w.write(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rs))
        print(f'wrote {len(rs)} rows to {f}')
