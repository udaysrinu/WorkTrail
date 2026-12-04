# WorkTrail

A TODO list and work log shared by all the Claude Code sessions of one person. Sessions add, claim and close items
through one small CLI; closing an item needs evidence. A nightly delta refresh imports what you did from Claude Code
transcripts, Kiro CLI chats, git and GitHub, and writes a journal of the day's sessions with one headless `claude -p`
call. Every write re-renders `TODO.md`, `WORKLOG.md` and a self-contained HTML dashboard.

Python 3.9+ standard library only. No server, no database service, no network except the tools you enable (`gh`, `claude`).

![Dashboard with the sample data](docs/screenshot.png)

## Quick start

```sh
python3 -I todo.py selftest
python3 -I todo.py demo                  # renders examples/sample-todo.json into a new temp home, prints the dashboard path
open "$(python3 -I todo.py demo)"        # macOS; elsewhere open the printed file in a browser

export TODO_HOME=~/work-log              # your own data home: any folder outside this repo
mkdir -p "$TODO_HOME" && cp config.example.json "$TODO_HOME/config.json"   # then edit it (see Configuration)
python3 -I todo.py add "Answer the question about the export format" --by main --kind reply
python3 -I refresh.py --since 2026-11-01 --no-llm                           # first import, without the journal
open "$TODO_HOME/dashboard.html"
```

Then tell your sessions about it, for example in `~/.claude/CLAUDE.md`:

```
- Shared TODO: python3 -I /path/to/todo.py (data in $TODO_HOME). Always pass --by <session name>.
  Claim an item before working on it. Close it only with --evidence "<link or fact>"; use drop --reason when it no longer applies.
  Work done without an item: todo.py log "what" --category <kind> --link <url>.
```

## Commands

```sh
todo.py list [--all] [--mine --by S] [--json]
todo.py add "title" --by S [--kind reply|promise|waiting|task] [--link URL]... [--note T] [--due YYYY-MM-DD]
todo.py claim T-0042 --by S [--hours 4]      # others can't update or close it until the claim expires (or --force)
todo.py release T-0042 --by S
todo.py update T-0042 --by S [--title T] [--status open|in_progress|waiting] [--note T] [--link URL]
todo.py done T-0042 --by S --evidence "merged, https://github.com/..."
todo.py drop T-0042 --by S --reason "no longer needed"
todo.py log "Merged the export PR" --by S [--date YYYY-MM-DD] [--category pr] [--link URL] [--source KEY]
todo.py day 2026-11-20 [--week]              # plain-text "what I did", ready to paste into chat or mail
todo.py merge T-0050 --into T-0042 --by S    # duplicate -> dropped, links and notes move to the keeper
todo.py render | selftest | demo
```

`--home DIR` or `TODO_HOME` picks the data home (default: this folder). `TODO_BY` can stand in for `--by`.

## How it works

- **Store** (`todo.py`): one `todo.json` behind a file lock. Every write takes the lock, re-reads the store, applies one
  change, writes atomically and re-renders, so concurrent sessions never overwrite each other. Every item passes one
  sanitizer on every write: links must be clean `https` URLs (no query, fragment, credentials or token-like path), URLs
  in text are judged the same way, and pasted secrets (API keys, `password=...`, long base64 runs) become `[secret removed]`.
- **Refresh** (`refresh.py`): runs each configured source over `[watermark - 1 day, now]` and imports its rows with
  `todo.py import`, which dedupes on each row's `source` key. Per-source watermarks, transcript offsets and the last
  result of each source live in `<home>/import/state.json`; the log is `<home>/import/refresh.log`. A failing source keeps
  its watermark (the next run retries the gap) and keeps one open TODO "Tracker refresh failed: ..." up to date.
- **Journal**: the new turns of each transcript since its saved offset (your asks, the final replies and the URLs the tool
  calls touched) go to one `claude -p --bare --tools ''` call, which returns rows like "Benchmarked the export and cut it
  from 3.2 s to 1.1 s". The code validates every row, builds the source keys itself, and accepts a proposed merge with an
  existing item only if both name the same artifact on the same or an adjacent day. Nothing new means no call.
- **Dashboard** (`dashboard/`): `template.html`, CSS and JS, with Apache ECharts and Radix Colors vendored. The page is one
  file with the data inlined; it works offline. Filter by text, dates, session, source and kind; a day or week view with
  "Copy as text"; a refresh panel that turns red when a source has not succeeded for 36 hours.

Sources (`"sources"` in config.json):

| source | what | needs |
|---|---|---|
| `transcripts` | a row per Claude Code session (first ask, tasks done, commits and PRs made), a row per skill, tool script or deep-dive file it created, and every session task (`extract_todos.py`) | `~/.claude/projects` (or `CLAUDE_CONFIG_DIR`) |
| `kiro` | a row per Kiro CLI chat; its asks feed the journal too | the Kiro CLI database (`TRACKER_KIRO_DB`) |
| `git` | a row per repo per day of your commits | `"repos"` |
| `github` | PRs opened, merged and reviewed, issues opened and closed by you (`import/github_fetch.py`, GET requests only; a closed issue counts when you were involved in it) | `gh auth login` |
| `achievements` | dated lines `- [YYYY-]MM-DD [tag] text` under `## Section` headings of a Markdown file | `"achievements"` |

Default: `transcripts` and `kiro`; `git` alone for `"profile": "personal"`. The journal runs after the sources unless you pass `--no-llm`.

## Configuration

`<home>/config.json`, every key optional (see `config.example.json`):

| key | meaning |
|---|---|
| `title`, `subtitle` | dashboard heading (default `<user> work log`) |
| `user` | your name in the title and in the journal prompt (default: login name) |
| `timezone` | IANA zone for every stored time, e.g. `Europe/Berlin`; leave it out for the system zone. Times are stored as wall-clock `YYYY-MM-DD HH:MM`, and the dashboard reads them in the browser's zone, so open it on the same machine |
| `profile` | `personal`: the journal and git rows are scrubbed of money amounts, percentages and quantities; rows group by project |
| `sources` | sources to run, in order |
| `transcripts`, `exclude` | globs of `~/.claude/projects` dir names that belong to this home (default all), and a regex of dir names to leave out. The same rule picks Kiro chats by their folder; a chat with no folder is skipped |
| `project_strip`, `aliases` | regex cut from a project dir name to label it (default strips `-Users-<you>-`), and label -> display name |
| `fold_subagents` | read subagent transcripts with their parent session in the journal |
| `repos`, `repos_archive`, `emails` | folder holding your git repos, substrings of archive clones (a commit in both counts once, for the live clone), extra author emails |
| `sensitive`, `allow_words` | personal profile: projects whose rows keep no evidence text and no numbers or tickers in titles; acronyms to keep |
| `achievements` | path of the Markdown notes file |
| `tool_dirs` | folders where a new `.py` or `.sh` counts as a tool you built (default `~/.claude/skills/`, `~/.claude/bin/`) |
| `artifacts` | extra regex of artifact ids for the journal's merge check, e.g. your tracker's `PROJ-\d+` |
| `model` | model for the journal (default `sonnet`) |
| `refresh_at` | nightly run time shown in the refresh panel, `HH:MM` (default `23:45`) |
| `groups` | dashboard kind groups: `[{"n": "Name", "c": "#2a78d6", "cats": ["pr", "commit"]}, ...]`, last one is the catch-all |
| `env` | environment for the import scripts, e.g. `GH_HOST` for GitHub Enterprise or `TRACKER_KIRO_DB`; a variable already set wins |

Two homes (say work and personal) are two folders with their own config; give them `transcripts` globs that don't overlap.

## Adding an importer

1. Write `import/<name>_fetch.py LO HI out.jsonl` that writes one JSON object per line:
   `title`, `date` (`YYYY-MM-DD HH:MM` in the home's zone; load `todo.py` like `github_fetch.py` does for `TM.zone`),
   `category`, `links` (list), `evidence`, and a `source` key that is unique and stable across runs. Omit `status` for done
   work; use `open` or `waiting` for open items and `deleted` for a tombstone that drops an open copy imported earlier.
   Read-only on the source. Exit non-zero with a short message on failure.
2. In `refresh.py`, add a three-line `src_<name>` like `src_github` and an entry in `SOURCES`. If a row's content can change
   later (a per-day aggregate), add its `source` prefix to `UPSERT`.
3. In `todo.py`, add its source prefix to `SRC` for the dashboard's source filter.
4. Give it a `--selftest` that runs on canned data.

## Nightly refresh

cron (Linux or macOS). cron starts with a minimal `PATH`, so set one that finds `python3`, `git`, `gh` and `claude`:

```
PATH=/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin
45 23 * * * python3 -I /path/to/worktrail/refresh.py --home "$HOME/work-log" >> "$HOME/work-log/import/cron.log" 2>&1
```

launchd (macOS). Set the three variables, then paste the block. It runs at 23:45 with your current `PATH` and umask 077:

```sh
CODE=/path/to/worktrail; TRACKER_HOME=$HOME/work-log; LABEL=com.$USER.work-tracker-refresh
(umask 077; mkdir -p "$TRACKER_HOME/import"); cat > ~/Library/LaunchAgents/$LABEL.plist <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
 <key>Label</key><string>$LABEL</string>
 <key>Umask</key><integer>63</integer>
 <key>ProgramArguments</key><array><string>/bin/sh</string><string>-c</string>
  <string>export PATH='$PATH'; python3 -I '$CODE/refresh.py' --home '$TRACKER_HOME'</string></array>
 <key>StandardOutPath</key><string>$TRACKER_HOME/import/refresh-launchd.log</string>
 <key>StandardErrorPath</key><string>$TRACKER_HOME/import/refresh-launchd.log</string>
 <key>StartCalendarInterval</key><dict><key>Hour</key><integer>23</integer><key>Minute</key><integer>45</integer></dict>
</dict></plist>
PLIST
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/$LABEL.plist && launchctl print gui/$(id -u)/$LABEL | grep -m1 state
```

Remove it with `launchctl bootout gui/$(id -u)/$LABEL`. By hand:

```sh
python3 -I refresh.py --home "$TODO_HOME"                    # every source, then the journal
python3 -I refresh.py --home "$TODO_HOME" --only git,github  # just these (add "journal" to include it)
python3 -I refresh.py --home "$TODO_HOME" --no-llm           # skip the journal, the only step that uses tokens
```

Re-running is safe: imports dedupe on the source key.

## Privacy

- Everything stays on your machine. Every source is read-only: no script posts, edits or sends anything. The GitHub
  importer only makes GET requests through your own `gh` login.
- The store, logs and rendered files are created owner-only (0600) and are work data. `.gitignore` keeps them out of git
  if the home is this folder; better, keep the home outside the repo. `config.json` holds your paths and patterns.
- The journal sends your asks, the assistants' final replies and the URLs they touched (no tool output) to the model
  through `claude -p`, so to the same provider your Claude Code uses, with no tools, from an empty temp dir, with no session
  saved. Pasted secrets are scrubbed first. Automated security-review sessions are skipped. `--no-llm` turns it off.
- The `personal` profile also scrubs money amounts, percentages and quantities, keeps no evidence text for `sensitive`
  projects, and never writes the model's raw output to disk.
- The Kiro importer copies the Kiro CLI database into memory and reads only its conversation table; the same database
  holds auth tokens, which are never read or written.
- The sample data and the screenshot are synthetic.

## Tests

```sh
python3 -I todo.py selftest
python3 -I refresh.py --selftest
python3 -I extract_todos.py --selftest
python3 -I import/build_transcripts.py --selftest
python3 -I import/kiro_sessions.py --selftest
python3 -I import/github_fetch.py --selftest
```

`dashboard/shot.sh <file-url> <out.png>` takes a headless screenshot with Chrome (temp profile, no window).

## License

MIT, see `LICENSE`. Apache ECharts (Apache-2.0) and Radix Colors (MIT) are vendored in `dashboard/vendor/` with their
licenses; see `NOTICE`.
