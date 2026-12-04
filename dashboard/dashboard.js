(() => {
const $ = s => document.querySelector(s);
const D = JSON.parse($('#data').textContent);
// Optional per-home config (<home>/config.json, injected by todo.py worklog): title, subtitle, kind groups. Defaults = work log.
const CFG = D.config || {};
if (CFG.title) { document.title = CFG.title; $('header h1').textContent = CFG.title; }
// Categorical slots in the validated fixed order (dataviz reference palette, slots 1-8); Other is the neutral fold (keep it last).
const GROUPS = CFG.groups || [
  {n: 'Pull requests', c: '#2a78d6', cats: ['pr', 'commit']},
  {n: 'Reviews', c: '#eb6834', cats: ['pr-review', 'review']},
  {n: 'Issues', c: '#1baf7a', cats: ['issue']},
  {n: 'Deep dives & docs', c: '#eda100', cats: ['deep-dive', 'report', 'doc']},
  {n: 'Comms', c: '#e87ba4', cats: ['reply', 'comms', 'meeting']},
  {n: 'Tooling', c: '#008300', cats: ['tool', 'tooling', 'enhancement']},
  {n: 'Tasks', c: '#6250d6', cats: ['task', 'session', 'planning']},
  {n: 'Ops', c: '#e34948', cats: ['ops', 'deploy']},
  {n: 'Other', c: '#a3abb7', cats: []}];
GROUPS.forEach(g => { if (!/^#[0-9a-f]{3,8}$/i.test(g.c || '')) g.c = '#a3abb7'; });   // config colours go into styles: hex only
const NG = GROUPS.length, OTHER = NG - 1;
// Theme. The head script set html.dark and data-mode (auto, light or dark). Chart chrome mirrors the Radix slate steps in dashboard.css.
// Kind colours: the reference palette's dark column (dataviz palette.md, validated on the dark panel #18191b); other config hex stays as is.
const ROOT = document.documentElement, MQ = matchMedia('(prefers-color-scheme: dark)');
let MODE = ROOT.dataset.mode || 'auto';
const DARK = {'#2a78d6': '#3987e5', '#eb6834': '#d95926', '#1baf7a': '#199e70', '#eda100': '#c98500', '#e87ba4': '#d55181', '#008300': '#0ca30c', '#6250d6': '#9085e9', '#e34948': '#e66767', '#a3abb7': '#777b84'};
const THEMES = {
  light: {ink: '#1c2024', ink2: '#60646c', grid: '#e8e8ec', base: '#cdced6', sheet: '#fcfcfd', line: '#d9d9e0', acc: '#0d74ce', cell: '#f3f3f5', shade: 'rgba(28,32,36,.06)', fill: 'rgba(13,116,206,.08)', sel: '#86b6ef', shadow: 'rgba(28,32,36,.12)',
    ramp: ['#e8e8ec', '#86b6ef', '#5598e7', '#2a78d6', '#1c5cab', '#0d366b']},   // validated ordinal: light end 2.06:1 on the panel
  dark: {ink: '#edeef0', ink2: '#b0b4ba', grid: '#272a2d', base: '#43484e', sheet: '#18191b', line: '#363a3f', acc: '#70b8ff', cell: '#1d1e20', shade: 'rgba(237,238,240,.06)', fill: 'rgba(112,184,255,.12)', sel: '#3987e5', shadow: 'rgba(0,0,0,.5)',
    ramp: ['#272a2d', '#184f95', '#256abf', '#3987e5', '#6da7ec', '#b7d3f6']}};   // dark grows lighter with more work; light end 2.17:1
let C = THEMES.light, RAMP = C.ramp;
const gc = i => ROOT.classList.contains('dark') && DARK[GROUPS[i].c.toLowerCase()] || GROUPS[i].c;
const GI = {}; GROUPS.forEach((g, i) => g.cats.forEach(c => GI[c] = i));
const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const MONTH = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
const WD = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const dn = s => Date.UTC(+s.slice(0, 4), +s.slice(5, 7) - 1, +s.slice(8, 10)) / 864e5;   // day number
const ds = n => new Date(n * 864e5).toISOString().slice(0, 10);
const wd = n => (n + 3) % 7;                       // 0 = Monday (day 0 = Thu 1970-01-01)
const wk = n => n - wd(n);
const mi = d => { const s = ds(d); return +s.slice(0, 4) * 12 + +s.slice(5, 7) - 1; };   // month index
const m2d = m => Date.UTC(Math.floor(m / 12), m % 12, 1) / 864e5;
// Stored times are wall-clock 'YYYY-MM-DD HH:MM' in the home's zone; the page reads them in the browser's zone (open it on the same machine).
const ms = s => new Date(+s.slice(0, 4), +s.slice(5, 7) - 1, +s.slice(8, 10), +s.slice(11, 13) || 0, +s.slice(14, 16) || 0).getTime();
const p2 = v => String(v).padStart(2, '0'), wall = n => { const d = new Date(n); return `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())} ${p2(d.getHours())}:${p2(d.getMinutes())}`; };
const fd = s => `${+s.slice(8, 10)} ${MON[+s.slice(5, 7) - 1]}`;
const fy = s => `${fd(s)} ${s.slice(0, 4)}`;
const now = Date.now(), today = wall(now).slice(0, 10), T = dn(today), Y = today.slice(0, 4);
const sum = a => a.reduce((s, v) => s + v, 0);
const num = v => v.toLocaleString('en-US');
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const h = (tag, props, ...kids) => {
  const e = document.createElement(tag);
  for (const k in props || {}) { const v = props[k]; if (v == null || v === false) continue; k === 'class' ? e.className = v : e.setAttribute(k, v); }
  for (const c of kids) if (c != null && c !== false) e.append(c);
  return e;
};

// Artifact chips: label each link by what it is, parsed from the URL.
function chip(u) {
  const href = /^https?:\/\//.test(u) ? u : u.startsWith('/') ? 'file://' + encodeURI(u) : null, L = (t, k) => ({href, t, k, u});
  let m;
  if ((m = u.match(/github\.com\/([\w.-]+\/[\w.-]+)\/pull\/(\d+)/))) return L(`${m[1]}#${m[2]}`, 'PR');
  if ((m = u.match(/github\.com\/([\w.-]+\/[\w.-]+)\/issues\/(\d+)/))) return L(`${m[1]}#${m[2]}`, 'Issue');
  if ((m = u.match(/github\.com\/([\w.-]+\/[\w.-]+)\/commit\/([0-9a-f]{7})/))) return L(`${m[1]}@${m[2]}`, 'Commit');
  if (!href) return L(u.length > 40 ? u.slice(0, 40) + '…' : u);
  if (u.startsWith('/')) return L(u.replace(/\/+$/, '').split('/').pop(), 'File');
  return L(u.replace(/^https?:\/\/(www\.)?/, '').split('/')[0]);
}
const chipEl = l => h(l.href ? 'a' : 'span', l.href ? {class: 'lk', href: l.href, target: '_blank', rel: 'noopener', title: l.u} : {class: 'lk', title: l.u},
  l.k ? h('span', {class: 'k'}, l.k) : null, l.t);

const OPEN = new Set(['open', 'waiting', 'in_progress']);
const EVPRE = /^[\w.-]+ session \w+ task #\d+:\s*/;   // extract_todos.py evidence prefix
// one chip per artifact even if two URL forms point at it (a PR's /files page); hosts and files dedupe on the full URL
const ident = l => ['PR', 'Issue', 'Commit'].includes(l.k) ? l.k + l.t : l.u;
const items = D.items.map(x => {
  const cat = x.category || x.kind || 'task', done = x.status === 'done';
  const when = (done ? x.closed || x.updated || x.created : x.created || x.updated) || D.generated;
  const seen = new Set(), links = (x.links || []).map(chip).filter(l => !seen.has(ident(l)) && seen.add(ident(l)));
  const ev = (x.evidence || '').replace(EVPRE, '').trim();
  return Object.assign({}, x, {cat, g: GI[cat] ?? OTHER, done, when, day: when.slice(0, 10), d: dn(when), links, ev: ev && ev !== x.title ? ev : '',
    q: [x.id, x.title, x.evidence, cat, x.owner, x.updated_by, x.note, x.src, ...(x.links || []), ...links.map(l => l.t)].join(' ').toLowerCase()});
});
const doneAll = items.filter(x => x.done).sort((a, b) => a.when < b.when ? 1 : a.when > b.when ? -1 : 0);
const lastD = Math.max(T, doneAll.length ? doneAll[0].d : 0), FIRST = doneAll.length ? doneAll[doneAll.length - 1].d : T;
const YEARS = [...new Set(doneAll.map(x => x.day.slice(0, 4)))].sort().reverse();

// Controls
const F = {q: '', who: '', src: '', from: '', to: '', hide: new Set(), gran: 'auto', year: '', anchor: ''};
const PERIODS = [['all', 'All time', '', ''], ['week', 'This week', ds(wk(T)), today], ['lastweek', 'Last week', ds(wk(T) - 7), ds(wk(T) - 1)],
  ['month', 'This month', today.slice(0, 8) + '01', today], ['30', 'Last 30 days', ds(T - 29), today],
  ...YEARS.map(y => [y, y, y + '-01-01', y === Y ? today : y + '-12-31']), ['custom', 'Custom range', null, null]];
PERIODS.forEach(p => $('#period').append(h('option', {value: p[0]}, p[1])));
const rangeText = (a, b) => a === b ? fy(a) : `${a.slice(0, 4) === b.slice(0, 4) ? fd(a) : fy(a)} to ${fy(b)}`;
const periodLabel = () => {
  const p = PERIODS.find(p => p[0] === $('#period').value);
  return p && p[0] !== 'custom' ? p[1] : rangeText(F.from || ds(FIRST), F.to || today);
};
const monthEnd = s => ds(m2d(mi(dn(s)) + 1) - 1);
// The range one step back or forward in its own unit (calendar year, month or week, else its length in days), clipped to today.
function shifted(dir, unit) {
  const a = F.from, b = F.to; if (!a || !b) return null;
  const A = dn(a), Z = dn(b), toNow = b === today;
  let r;
  if (unit === 'day' && A === Z) r = [ds(A + dir), ds(A + dir)];   // the day panel steps days, even on a Monday or the 1st
  else if (unit === 'week' && wd(A) === 0) r = [ds(A + 7 * dir), ds(A + 7 * dir + 6)];   // a week that starts on the 1st is still a week
  else if (a.endsWith('-01-01') && (b === a.slice(0, 4) + '-12-31' || toNow && b.startsWith(a.slice(0, 4)))) { const y = +a.slice(0, 4) + dir; r = [y + '-01-01', y + '-12-31']; }
  else if (a.endsWith('-01') && (b === monthEnd(a) || toNow && b.startsWith(a.slice(0, 7)))) { const m = mi(A) + dir; r = [ds(m2d(m)), ds(m2d(m + 1) - 1)]; }
  else if (wd(A) === 0 && (Z === A + 6 || toNow && wk(Z) === A)) r = [ds(A + 7 * dir), ds(A + 7 * dir + 6)];
  else { const L = Z - A + 1; r = [ds(A + L * dir), ds(Z + L * dir)]; }
  return r[0] > today || dn(r[1]) < FIRST ? null : [r[0], r[1] > today ? today : r[1]];
}
const unitOf = () => /week/.test($('#period').value) ? 'week' : undefined;   // This week / Last week step weeks
const syncPeriod = () => {
  const p = PERIODS.find(p => p[2] === F.from && p[3] === F.to); $('#period').value = p ? p[0] : 'custom';
  $('#prev').disabled = !shifted(-1, unitOf()); $('#next').disabled = !shifted(1, unitOf());
};
$('#gen').textContent = `${CFG.subtitle ? CFG.subtitle + ' ' : ''}Updated ${fy(D.generated)}, ${D.generated.slice(11, 16)}. All times are ${CFG.tz || 'local'}.`;
// Refresh status (todo.py refresh_status(): import/state.json + refresh.log). Staleness is judged when the page is viewed, not rendered.
const SVGNS = 'http://www.w3.org/2000/svg';   // namespace id, not a fetch
const ico = n => { const s = document.createElementNS(SVGNS, 'svg'), u = document.createElementNS(SVGNS, 'use'); s.setAttribute('class', 'ic'); s.setAttribute('aria-hidden', 'true'); u.setAttribute('href', '#i-' + n); s.append(u); return s; };
(R => { try {
  if (!R) return;
  if (R.error) { $('#rf').append(h('div', {class: 'rfp'}, h('p', {class: 'st bad'}, ico('x'), 'Refresh status unreadable'), h('p', {class: 'fix'}, 'import/state.json: ' + R.error))); $('#rf').hidden = false; return; }
  const STALE = 36, when = s => s ? `${fd(s)} ${s.slice(11, 16)}` : 'never';
  const ago = hrs => hrs === Infinity ? 'never succeeded' : hrs < 1 ? 'under 1 h ago' : hrs < 48 ? `${Math.round(hrs)} h ago` : `${Math.round(hrs / 24)} d ago`;
  let nx = ms(`${today} ${R.at}`); if (nx <= now) nx += 864e5;
  const next = wall(nx);
  const rows = R.sources.map(s => { const hrs = s.last_ok ? (now - ms(s.last_ok)) / 36e5 : Infinity; return {...s, hrs, stale: hrs > STALE}; });
  const nf = rows.filter(s => !s.ok).length, ns = rows.filter(s => s.stale).length, run = R.run || {};
  const lvl = ns ? 'bad' : nf ? 'warn' : 'ok';
  const said = ns ? `${ns} stale` + (nf ? `, ${nf} failed` : '') : nf ? `${nf} of ${rows.length} failed on the last run` : `all ${rows.length} sources ok`;
  const runTxt = !run.start ? 'Never run' : run.end && run.end >= run.start
    ? `Last run ${when(run.start)}${run.end !== run.start ? '–' + run.end.slice(11, 16) : ''}` : `Run started ${when(run.start)}, no end logged`;
  // Status is icon shape + word + colour, never colour alone: OK = check, Failed = cross, Stale = clock.
  const st = s => s.stale ? 'bad' : !s.ok ? 'warn' : 'ok', WORD = {ok: 'OK', warn: 'Failed', bad: 'Stale'}, ICO = {ok: 'ok', warn: 'x', bad: 'clock'};
  const tag = s => h('span', {class: 'st ' + st(s)}, ico(ICO[st(s)]), WORD[st(s)]);
  const res = s => s.ok ? (s.imported == null ? '' : `${num(s.imported)} new, ${num(s.updated || 0)} updated`)
    : s.error || 'failed (no error text logged)';
  const order = [...rows].sort((p, q) => 'bwo'.indexOf(st(p)[0]) - 'bwo'.indexOf(st(q)[0]));   // stale, failed, then ok
  const pills = h('ul', {class: 'rfs', 'aria-label': 'Sources'}, ...order.map(s => { const k = st(s), age = s.last_ok ? ago(s.hrs).replace(/ ago$/, '') : 'never succeeded';
    return h('li', {class: 'pill ' + k, title: `${s.name}: ${WORD[k]}. Last success ${when(s.last_ok)}${s.last_ok ? ` (${ago(s.hrs)})` : ''}.${k === 'ok' ? '' : ' ' + res(s)}`},
      ico(ICO[k]), h('b', null, s.name), k === 'ok' ? h('span', {class: 'sr'}, 'OK, ') : h('span', {class: 'w'}, WORD[k]), h('span', null, age)); }));
  const nok = rows.filter(s => st(s) === 'ok').length;
  if (lvl !== 'ok' && nok) { pills.classList.add('some'); pills.append(h('li', {class: 'pill okall', 'aria-hidden': 'true'}, ico('ok'), h('b', null, `${nok} other${nok === 1 ? '' : 's'}`), 'OK')); }
  const tb = h('table', {}, h('thead', {}, h('tr', {}, ...['Source', 'Status', 'Last success', 'Last run', 'Result of the last run'].map(t => h('th', {scope: 'col'}, t)))),
    h('tbody', {}, ...order.map(s => h('tr', {class: st(s) === 'ok' ? '' : st(s)}, h('th', {scope: 'row'}, s.name), h('td', {'data-l': 'Status'}, tag(s)),
      h('td', {'data-l': 'Last success'}, `${when(s.last_ok)}`, s.last_ok ? ` (${ago(s.hrs)})` : ''), h('td', {'data-l': 'Last run'}, s.at ? when(s.at) : ''), h('td', {class: 'e', 'data-l': 'Result'}, res(s))))));
  const d = h('div', {class: 'rfp ' + lvl},
    h('div', {class: 'rfh'}, h('p', {class: 'st ' + lvl}, ico(ICO[lvl]), lvl === 'ok' ? 'Refresh ok' : lvl === 'warn' ? 'Refresh failed' : 'Data is stale'),
      h('span', {}, said), h('span', {}, runTxt), h('span', {}, `Next run ${when(next)} (nightly)`)),
    pills,
    ns ? h('p', {class: 'fix'}, `No success in over ${STALE} h for ${rows.filter(s => s.stale).map(s => s.name).join(', ')}. Run `, h('code', {}, R.cmd),
      ' (log in to that tool again first if the error says auth or credentials).') : null,
    h('details', {}, h('summary', {}, 'Details and errors for each source'), tb, h('p', {class: 'lg'}, 'Log: ', h('code', {}, R.log))));
  $('#rf').append(d); $('#rf').hidden = false;
} catch (e) { console.error('refresh panel', e); } })(D.refresh);   // the panel must never take the page down
const chips = GROUPS.map((g, i) => {
  const b = h('button', {class: 'chip', type: 'button', 'aria-pressed': 'true', style: `--c:var(--k${i})`, title: `Click to hide or show ${g.n}. Shift-click to show only ${g.n}.`},
    h('i'), g.n, h('span', {class: 'n'}));
  b.onclick = e => {
    if (e.shiftKey) { const solo = F.hide.size === NG - 1 && !F.hide.has(i); F.hide = new Set(solo ? [] : GROUPS.map((_, j) => j).filter(j => j !== i)); }
    else F.hide.has(i) ? F.hide.delete(i) : F.hide.add(i);
    render();
  };
  $('#chips').append(b);
  return b;
});
const sess = {};
items.forEach(x => new Set([x.owner, x.updated_by]).forEach(s => s && (sess[s] = (sess[s] || 0) + 1)));
Object.keys(sess).sort((a, b) => sess[b] - sess[a]).forEach(s => $('#who').append(h('option', {value: s}, s)));
// Source filter: where an item came from (Claude Code, Kiro, Git, GitHub, ...), from todo.py src_of()
const srcs = {};
items.forEach(x => x.src && (srcs[x.src] = (srcs[x.src] || 0) + 1));
Object.keys(srcs).sort((a, b) => srcs[b] - srcs[a]).forEach(s => $('#src').append(h('option', {value: s}, `${s} (${num(srcs[s])})`)));
$('#src').onchange = e => { F.src = e.target.value; render(); };
// Every date change goes through here: bar size goes back to Auto and the Shift-click anchor is dropped.
const setRange = (a, b) => { F.from = $('#from').value = a; F.to = $('#to').value = b; F.gran = 'auto'; F.anchor = ''; syncPeriod(); render(); };
let deb;
$('#q').oninput = e => { clearTimeout(deb); deb = setTimeout(() => { F.q = e.target.value; render(); }, 120); };
$('#who').onchange = e => { F.who = e.target.value; render(); };
$('#period').onchange = e => { const p = PERIODS.find(p => p[0] === e.target.value); p[2] != null ? setRange(p[2], p[3]) : syncPeriod(); };
$('#from').onchange = e => setRange(e.target.value, F.to);
$('#to').onchange = e => setRange(F.from, e.target.value);
$('#prev').onclick = () => { const r = shifted(-1, unitOf()); if (r) setRange(...r); };
$('#next').onclick = () => { const r = shifted(1, unitOf()); if (r) setRange(...r); };
$('#clear').onclick = () => { Object.assign(F, {q: '', who: '', src: ''}); F.hide.clear(); $('#q').value = $('#who').value = $('#src').value = ''; setRange('', ''); };
document.querySelectorAll('#gran [data-g]').forEach(b => b.onclick = () => { F.gran = b.dataset.g; drawBars(lastDone); });

// Top band: fixed periods, so it follows search, session and kinds but not the date range.
function band(done, open) {
  const ws = ds(wk(T)), mo = today.slice(0, 7), first = done.length ? done[done.length - 1].day : '';
  const n = v => h('b', null, num(v)), nw = (...k) => h('span', {class: 'nw'}, ...k);
  $('#band').replaceChildren(nw(n(done.filter(x => x.day >= ws).length), ' done this week,'), ' ', nw(n(done.filter(x => x.day.startsWith(mo)).length), ' this month,'), ' ',
    nw(n(done.filter(x => x.day.startsWith(Y)).length), ` in ${Y},`), ' ',
    nw(n(done.length), first ? ` since ${MON[+first.slice(5, 7) - 1]} ${first.slice(0, 4)}.` : ' in total.'), ' ', h('span', {class: 'nw op'}, n(open.length), ' open.'));
}

// One sentence for the selected range: active days, average per active day (idle days left out), best day, the period before.
function summary(done, prev, prevN) {
  const per = new Map(); done.forEach(x => per.set(x.day, (per.get(x.day) || 0) + 1));
  let best = ''; per.forEach((v, k) => { if (!best || v > per.get(best)) best = k; });
  const p = $('#fsum'), avg = done.length / (per.size || 1); p.textContent = '';
  if (!done.length) return p.append('Nothing done in this range for these filters.');
  p.append(`${num(done.length)} done on ${num(per.size)} active day${per.size === 1 ? '' : 's'}`,
    per.size > 1 ? `, ${avg < 10 ? avg.toFixed(1) : num(Math.round(avg))} a day on average, most on ${WD[wd(dn(best))]} ${fy(best)} (${per.get(best)})` : '',
    prev ? `. The period before (${rangeText(...prev)}): ${num(prevN)}` : '', '. ', h('a', {href: selection() ? '#day' : '#dh2'}, selection() ? `See what I did that ${selection().k}` : 'See the list'));
}

// Most worked on: the artifacts behind the most done items in the range. Clicking one searches for it.
function topWork(done) {
  const m = new Map();
  for (const x of done) for (const l of x.links) {
    if (!l.href || l.k === 'File' || l.t === l.u.replace(/^https?:\/\/(www\.)?/, '').split('/')[0]) continue;
    const c = m.get(l.t); c ? c.n++ : m.set(l.t, {l, n: 1});
  }
  const top = [...m.values()].filter(c => c.n > 1).sort((a, b) => b.n - a.n).slice(0, 7), box = $('#most');
  box.hidden = !top.length;
  box.replaceChildren(h('span', {class: 'ml'}, 'Most worked on'), ...top.map(({l, n}) => {
    const b = h('button', {class: 'lk', type: 'button', title: `Search for ${l.t}`}, l.k ? h('span', {class: 'k'}, l.k) : null, l.t, h('span', {class: 'k'}, '×' + n));
    b.onclick = () => { $('#q').value = F.q = l.t; render(); };
    return b;
  }));
}

// Shared chart bits. Tooltip values lead, names follow, keyed with a short line of the series color.
const FONT = getComputedStyle(document.body).fontFamily;
const RM = matchMedia('(prefers-reduced-motion: reduce)').matches, FC = matchMedia('(forced-colors: active)').matches, FINE = matchMedia('(pointer: fine)').matches;
let TIP;
function applyTheme() {
  ROOT.classList.toggle('dark', MODE === 'dark' || MODE === 'auto' && MQ.matches);
  C = THEMES[ROOT.classList.contains('dark') ? 'dark' : 'light']; RAMP = C.ramp;
  GROUPS.forEach((_, i) => ROOT.style.setProperty('--k' + i, gc(i)));   // chips, badges and headings read these
  TIP = {backgroundColor: C.sheet, borderColor: C.line, borderWidth: 1, padding: [8, 10], transitionDuration: 0, className: 'etip',
    textStyle: {color: C.ink, fontFamily: FONT, fontSize: 12}, extraCssText: `box-shadow:0 6px 20px ${C.shadow};border-radius:8px;min-width:150px`};
  const NAME = {auto: 'Auto', light: 'Light', dark: 'Dark'}, NEXT = {auto: 'light', light: 'dark', dark: 'auto'}, b = $('#theme');
  b.querySelector('use').setAttribute('href', '#i-' + {auto: 'auto', light: 'sun', dark: 'moon'}[MODE]); b.lastChild.textContent = NAME[MODE];
  b.title = `Colour theme: ${NAME[MODE]}${MODE === 'auto' ? ' (follows the system)' : ''}. Click for ${NAME[NEXT[MODE]]}.`;
  b.setAttribute('aria-label', b.title);
}
applyTheme();
const tipBox = (title, a) => `<div class="tt">${esc(title)}</div>` + [[sum(a), 'done'], ...a.map((v, g) => [v, GROUPS[g].n, gc(g)]).filter(r => r[0])]
  .map(([v, name, c]) => `<div class="tr"><b>${num(v)}</b>${c ? `<i style="background:${c}"></i>` : ''}<span>${esc(name)}</span></div>`).join('');
const say = (title, a) => $('#sr').textContent = `${title}: ${sum(a)} done` + a.map((v, g) => v ? `, ${v} ${GROUPS[g].n}` : '').join('');
const ZERO = Array(NG).fill(0);
const rangeDays = () => [Math.max(F.from ? dn(F.from) : FIRST, FIRST), Math.min(F.to ? dn(F.to) : lastD, lastD)];

// Bars: stacked by kind. Auto picks days for ranges up to ~2 months, else weeks; long ranges open on the latest bars with a slider for the rest.
const barsEl = $('#bars'), bars = echarts.init(barsEl);
let B = {n: 0, cnt: [], g: 'week'}, zoom = null, zoomKey = '', focusI = -1, lastDone = [];
function bucketize(done, a, b, g) {
  const Dy = g === 'day', W = g === 'week', k0 = Dy ? a : W ? wk(a) : mi(a);
  const n = a > b ? 0 : (Dy ? b - a : W ? (wk(b) - k0) / 7 : mi(b) - k0) + 1;
  const start = Dy ? i => a + i : W ? i => k0 + i * 7 : i => m2d(k0 + i), end = Dy ? start : W ? i => k0 + i * 7 + 6 : i => m2d(k0 + i + 1) - 1;
  const cnt = Array.from({length: n}, () => Array(NG).fill(0));
  for (const x of done) { const i = Dy ? x.d - a : W ? (wk(x.d) - k0) / 7 : mi(x.d) - k0; if (i >= 0 && i < n) cnt[i][x.g]++; }
  return {g, n, start, end, cnt, keys: cnt.map((_, i) => ds(start(i)))};
}
const bucketTitle = i => {
  const a = ds(B.start(i)), z = ds(B.end(i));
  if (B.g === 'day') return `${WD[wd(B.start(i))]} ${fy(a)}`;
  return B.g === 'week' ? `${a.slice(0, 7) === z.slice(0, 7) ? +a.slice(8) : fd(a)}${a.slice(0, 4) === z.slice(0, 4) ? '' : ' ' + a.slice(0, 4)} to ${fy(z)}` : `${MONTH[+a.slice(5, 7) - 1]} ${a.slice(0, 4)}`;
};
// Axis labels sized to the visible window: the densest of every bar, Mondays, months, quarters or years whose labels stay 52px apart.
const LEVELS = {day: [[1, 'each'], [7, 'mon'], [30.4, 1], [91.3, 3], [365, 12]], week: [[1, 'each'], [4.35, 1], [13, 3], [52.2, 12]], month: [[1, 1], [3, 3], [12, 12]]};
function axisLabel() {
  const [s, e] = zoom || [0, B.n - 1], px = (bars.getWidth() - 60) / Math.max(1, e - s + 1), lv = LEVELS[B.g];
  const step = (lv.find(([v]) => px * v >= 52) || lv[lv.length - 1])[1];
  const L = B.keys.map((k, i) => {
    if (step === 'each' || step === 'mon') return step === 'each' || wd(B.start(i)) === 0 ? fd(k) : '';
    const a = B.start(i), m = k.endsWith('-01') ? mi(a) : mi(B.end(i)) !== mi(a) ? mi(B.end(i)) : -1;
    return m >= 0 && m % 12 % step === 0 ? (step === 12 ? String(Math.floor(m / 12)) : MON[m % 12] + (m % 12 === 0 ? ' ' + Math.floor(m / 12) : '')) : '';
  });
  const f = L.findIndex((l, i) => i >= s && l);   // the first label in view carries its year
  if (f >= 0 && step !== 12 && !/\d{4}$/.test(L[f])) L[f] += ' ' + B.keys[f].slice(0, 4);
  const LV = new Map(B.keys.map((k, i) => [k, L[i]]));   // the formatter's index counts from the zoom start, so look up by value
  return {color: C.ink2, fontSize: 11, interval: i => !!L[i], formatter: v => LV.get(v) || ''};
}
function drawBars(done) {
  lastDone = done;
  const [a, b] = rangeDays(), g = F.gran !== 'auto' ? F.gran : b - a <= 62 ? 'day' : 'week';
  document.querySelectorAll('#gran [data-g]').forEach(o => o.setAttribute('aria-pressed', String(o.dataset.g === g)));
  B = bucketize(done, a, b, g);
  const slider = B.n > 62, key = [a, b, g].join();
  if (key !== zoomKey) { zoomKey = key; zoom = slider ? [B.n - {day: 60, week: 26, month: 24}[g], B.n - 1] : null; focusI = -1; }
  const vis = GROUPS.map((_, i) => i).filter(i => !F.hide.has(i));
  const top = B.cnt.map(c => vis.reduce((t, k) => c[k] ? k : t, -1)), tot = B.cnt.map(sum), all = sum(tot);
  if (!slider) zoom = null;
  $('#fh').firstChild.textContent = `Done per ${g} `;
  $('#fsub').textContent = periodLabel();
  $('.hint').textContent = (slider ? `Drag the slider below the bars to see other ${g}s. ` : '') + `Click a bar to select that ${g}; the lists below follow. With the chart focused, arrow keys step through the ${g}s and Enter selects one.`;
  const desc = `Done per ${g} by kind of work, ${periodLabel()}, ${all} in total. The table below has the same numbers.`;
  barsEl.setAttribute('aria-label', desc);
  bars.setOption({
    animation: !RM, animationDuration: 400, animationDurationUpdate: 250, aria: {enabled: true, label: {description: desc}, decal: {show: FC}}, textStyle: {fontFamily: FONT},
    grid: {left: 48, right: 12, top: 18, bottom: slider ? 78 : 30},
    xAxis: {type: 'category', data: B.keys, axisTick: {show: false}, axisLine: {lineStyle: {color: C.base}}, axisLabel: axisLabel()},
    yAxis: {type: 'value', minInterval: 1, splitNumber: 4, axisLabel: {color: C.ink2, fontSize: 11}, splitLine: {lineStyle: {color: C.grid}}},
    tooltip: {...TIP, trigger: 'axis', confine: true, axisPointer: {type: 'shadow', shadowStyle: {color: C.shade}},
      formatter: ps => { const i = B.keys.indexOf(ps[0] && ps[0].axisValue); return i < 0 ? '' : tipBox(bucketTitle(i), B.cnt[i]); }},
    dataZoom: slider ? [{type: 'slider', startValue: zoom[0], endValue: zoom[1], bottom: 12, height: 28, left: 48, right: 12, brushSelect: false,
      borderColor: C.line, backgroundColor: C.sheet, fillerColor: C.fill, handleStyle: {color: C.sheet, borderColor: C.ink2},
      moveHandleStyle: {color: C.base}, emphasis: {handleStyle: {borderColor: C.acc}, moveHandleStyle: {color: C.acc}},
      dataBackground: {lineStyle: {color: C.base, width: 1}, areaStyle: {color: C.base, opacity: .35}},
      selectedDataBackground: {lineStyle: {color: C.sel, width: 1}, areaStyle: {color: C.sel, opacity: .3}},
      textStyle: {color: C.ink2, fontSize: 11}, labelFormatter: i => B.keys[i] ? (B.g === 'month' ? `${MON[+B.keys[i].slice(5, 7) - 1]} ${B.keys[i].slice(0, 4)}` : fy(B.keys[i])) : ''},
      ...(FINE ? [{type: 'inside', zoomOnMouseWheel: 'shift', moveOnMouseWheel: false, moveOnMouseMove: true}] : [])] : [],
    series: [
      // invisible total, listed first so the slider's preview traces the whole stack
      {id: 'total', name: 'Total', type: 'line', data: tot, symbol: 'none', lineStyle: {opacity: 0}, silent: true, tooltip: {show: false}, emphasis: {disabled: true}, z: 0},
      ...vis.map(k => ({id: 'g' + k, name: GROUPS[k].n, type: 'bar', stack: 'k', barMaxWidth: 28, barCategoryGap: '30%', color: gc(k),
        itemStyle: {borderColor: C.sheet, borderWidth: 1}, emphasis: {disabled: true},
        data: B.cnt.map((c, i) => !c[k] ? null : top[i] === k ? {value: c[k], itemStyle: {borderRadius: [4, 4, 0, 0]}} : c[k])}))],
    graphic: all ? [] : [{type: 'text', left: 'center', top: 'middle', style: {text: 'No done work matches these filters.', fill: C.ink2, font: '14px ' + FONT}}]
  }, {replaceMerge: ['series', 'dataZoom', 'graphic']});   // merge, so a filter change animates from the last frame instead of redrawing from zero
  if ($('#tv').open) table();
}
bars.on('datazoom', () => {
  const o = bars.getOption().dataZoom[0]; if (!o) return;
  zoom = [o.startValue, o.endValue];
  bars.setOption({xAxis: {axisLabel: axisLabel()}});
});
// Selecting a bar sets the range to it; Auto then shows a week as 7 day bars and a month as its days, so a click zooms in.
const drillBar = i => setRange(ds(B.start(i)), ds(Math.min(B.end(i), lastD)));
bars.getZr().on('click', e => {
  if (!B.n || !bars.containPixel('grid', [e.offsetX, e.offsetY])) return;
  const i = Math.round(bars.convertFromPixel({gridIndex: 0}, [e.offsetX, e.offsetY])[0]);
  if (i >= 0 && i < B.n) drillBar(i);
});
function focusBar(i) {
  focusI = i = Math.max(0, Math.min(B.n - 1, i));
  if (zoom && (i < zoom[0] || i > zoom[1])) {
    const len = zoom[1] - zoom[0], s = i < zoom[0] ? i : i - len;
    bars.dispatchAction({type: 'dataZoom', startValue: s, endValue: s + len});
  }
  const x = bars.convertToPixel({xAxisIndex: 0}, B.keys[i]);
  bars.dispatchAction({type: 'showTip', x, y: 60});
  say(bucketTitle(i), B.cnt[i]);
}
barsEl.addEventListener('focus', () => B.n && focusBar(focusI < 0 ? (zoom ? zoom[1] : B.n - 1) : focusI));
barsEl.addEventListener('blur', () => bars.dispatchAction({type: 'hideTip'}));
barsEl.addEventListener('keydown', e => {
  if (!B.n) return;
  if ((e.key === 'Enter' || e.key === ' ') && focusI >= 0) { e.preventDefault(); return drillBar(focusI); }
  const step = {ArrowLeft: -1, ArrowRight: 1, Home: -1e6, End: 1e6, PageUp: -8, PageDown: 8}[e.key];
  if (step) { e.preventDefault(); focusBar(focusI + step); }
});
function table() {
  const vis = GROUPS.map((_, i) => i).filter(i => !F.hide.has(i));
  const t = h('table', null, h('tr', null, h('th', null, {day: 'Day', week: 'Week of', month: 'Month'}[B.g]), ...vis.map(g => h('th', null, GROUPS[g].n)), h('th', null, 'Total')));
  for (let i = B.n - 1; i >= 0; i--) t.append(h('tr', null, h('td', null, B.g === 'month' ? B.keys[i].slice(0, 7) : B.keys[i]), ...vis.map(g => h('td', null, String(B.cnt[i][g]))), h('td', null, String(sum(B.cnt[i])))));
  $('#tvb').replaceChildren(t);
}
$('#tv').addEventListener('toggle', () => $('#tv').open && table());

// Calendar heatmap (GitHub style): always the whole year for the current kinds, session and search, so it stays a navigator.
// The selected range is drawn at full strength and the rest fades. Click selects a day, Shift-click extends to a range.
const calEl = $('#cal'), cal = echarts.init(calEl);
let CD = new Map(), calFocus = -1, calSpan = [0, -1], calKey = null, calAll = [];
const pickDay = (d, ext) => { const an = F.anchor; ext && an ? setRange(an < d ? an : d, an < d ? d : an) : setRange(d, d); F.anchor = ext && an ? an : d; };
function drawCal(all) {
  calAll = all;
  const [a, b] = rangeDays(), ranged = !!(F.from || F.to);
  if (calKey !== F.from + '|' + F.to || !YEARS.includes(F.year)) {
    calKey = F.from + '|' + F.to; calFocus = -1;
    F.year = YEARS.includes(ds(b).slice(0, 4)) ? ds(b).slice(0, 4) : YEARS[0] || Y;
  }
  $('#years').replaceChildren(...(YEARS.length > 1 ? YEARS : []).map(y => {
    const btn = h('button', {type: 'button', 'aria-pressed': String(y === F.year)}, y);
    btn.onclick = () => { F.year = y; calFocus = -1; drawCal(calAll); };
    return btn;
  }));
  const y0 = dn(F.year + '-01-01'), y1 = Math.min(dn(F.year + '-12-31'), lastD);
  calSpan = [y0, y1]; CD = new Map();
  for (const x of all) if (x.d >= y0 && x.d <= y1) { let c = CD.get(x.d); if (!c) CD.set(x.d, c = Array(NG).fill(0)); c[x.g]++; }
  const data = []; let tot = 0, inR = 0;
  for (let d = y0; d <= y1; d++) {
    const v = CD.has(d) ? sum(CD.get(d)) : 0, out = ranged && (d < a || d > b);
    tot += v; if (!out) inR += v;
    data.push(out ? {value: [ds(d), v], itemStyle: {opacity: .28}} : [ds(d), v]);
  }
  // five bins: quintiles of the days that had any done work
  const nz = data.map(r => (r.value || r)[1]).filter(Boolean).sort((p, q) => p - q), q = p => nz[Math.floor(p * (nz.length - 1))] || 0;
  const th = [0, q(.2), q(.4), q(.6), q(.8), Infinity];
  const pieces = [{value: 0, color: RAMP[0]}, ...[1, 2, 3, 4, 5].map(i => ({gt: th[i - 1], lte: th[i], color: RAMP[i]})).filter(p => p.lte > p.gt)];
  const sc = $('#scale'); sc.textContent = '';
  sc.append(h('span', null, h('i', {style: 'background:' + RAMP[0]}), 'None'), ...pieces.slice(1).map(p =>
    h('span', null, h('i', {style: 'background:' + p.color}), p.lte === Infinity ? `${p.gt + 1}+` : p.lte === p.gt + 1 ? String(p.lte) : `${p.gt + 1} to ${p.lte}`)), h('span', null, 'done a day.'),
    h('span', {class: 'sh'}, ranged ? 'Faded days are outside the selected range. ' : '', 'Click a day to select it, Shift-click another day to select the range between.'));
  $('#ch').firstChild.textContent = `Done per day in ${F.year} `;
  $('#csub').textContent = ranged ? `${num(inR)} in the selected range, ${num(tot)} in the year` : num(tot);
  const wrapW = $('#calwrap').clientWidth, cw = Math.max(11, Math.min(20, Math.floor((wrapW - 44) / 54)));
  calEl.style.width = (54 * cw + 44) + 'px'; calEl.style.height = (7 * cw + 30) + 'px';
  cal.resize();
  const desc = `Done per day in ${F.year}, ${tot} in total. Arrow keys move between days, Enter selects a day, Shift+Enter extends the selection to it.`;
  calEl.setAttribute('aria-label', desc);
  cal.setOption({
    animation: false, aria: {enabled: true, label: {description: desc}}, textStyle: {fontFamily: FONT},
    tooltip: {...TIP, appendTo: 'body', formatter: p => { const s = (p.data.value || p.data)[0], d = dn(s);
      return tipBox(`${WD[wd(d)]} ${fy(s)}` + (ranged && (d < a || d > b) ? ', outside the selected range' : ''), CD.get(d) || ZERO); }},
    visualMap: {type: 'piecewise', show: false, dimension: 1, pieces, seriesIndex: 0},
    calendar: {range: F.year, cellSize: cw, left: 40, right: 4, top: 22, bottom: 4, splitLine: {show: false},
      itemStyle: {color: C.cell, borderColor: C.sheet, borderWidth: 2},
      dayLabel: {firstDay: 1, nameMap: ['', 'Mon', '', 'Wed', '', 'Fri', ''], color: C.ink2, fontSize: 11, margin: 8},
      monthLabel: {nameMap: MON, color: C.ink2, fontSize: 11, margin: 6, align: 'left'}, yearLabel: {show: false}},
    series: [{type: 'heatmap', coordinateSystem: 'calendar', data, itemStyle: {borderColor: C.sheet, borderWidth: 2, borderRadius: 2},
      emphasis: {itemStyle: {borderColor: C.ink, borderWidth: 1.5}}}]
  }, {notMerge: true});
  $('#calwrap').scrollLeft = 1e6;   // narrow screens scroll the year; start at the latest weeks
}
cal.on('click', p => p.data && pickDay((p.data.value || p.data)[0], !!(p.event && p.event.event && p.event.event.shiftKey)));
function focusDay(d) {
  const [s, e] = calSpan; if (e < s) return;
  calFocus = d = Math.max(s, Math.min(e, d));
  const [x, y] = cal.convertToPixel({calendarIndex: 0}, ds(d));
  cal.dispatchAction({type: 'showTip', x, y});
  const w = $('#calwrap'); if (x < w.scrollLeft + 40 || x > w.scrollLeft + w.clientWidth - 20) w.scrollLeft = x - w.clientWidth / 2;
  say(`${WD[wd(d)]} ${fy(ds(d))}`, CD.get(d) || ZERO);
}
calEl.addEventListener('focus', () => focusDay(calFocus < 0 ? calSpan[1] : calFocus));
calEl.addEventListener('blur', () => cal.dispatchAction({type: 'hideTip'}));
calEl.addEventListener('keydown', e => {
  if ((e.key === 'Enter' || e.key === ' ') && calFocus >= 0) { e.preventDefault(); const d = calFocus; pickDay(ds(d), e.shiftKey); calEl.focus(); return focusDay(d); }
  const step = {ArrowLeft: -7, ArrowRight: 7, ArrowUp: -1, ArrowDown: 1, Home: -1e6, End: 1e6}[e.key];
  if (step) { e.preventDefault(); focusDay(calFocus + step); }
});

let lastW = 0;
new ResizeObserver(() => {
  const w = barsEl.clientWidth;
  if (w !== lastW) { lastW = w; bars.resize(); bars.setOption({xAxis: {axisLabel: axisLabel()}}); drawCal(calAll); }
  document.documentElement.style.setProperty('--stick', getComputedStyle($('#bar')).position === 'sticky' ? $('#bar').offsetHeight + 'px' : '0px');
}).observe(document.body);

// Open TODOs, grouped by kind, oldest first
const KINDS = [['reply', 'Replies owed'], ['promise', 'Promised'], ['task', 'Tasks'], ['waiting', 'Waiting on others']];
const kindOf = x => x.status === 'waiting' || x.kind === 'waiting' ? 'waiting' : x.kind === 'reply' || x.kind === 'promise' ? x.kind : 'task';
const showAll = new Set(), CAP = 6;
function openList(open) {
  const box = $('#open'); box.textContent = '';
  $('#on').textContent = open.length;
  for (const [k, name] of KINDS) {
    const xs = open.filter(x => kindOf(x) === k).sort((a, b) => a.when < b.when ? -1 : 1), ul = h('ul');
    (showAll.has(k) ? xs : xs.slice(0, CAP)).forEach(x => {
      const age = Math.max(0, Math.floor((now - ms(x.when)) / 864e5)), c = x.claim && ms(x.claim.until) > now ? x.claim : null;
      ul.append(h('li', {class: 'oi'},
        h('span', {class: 'age' + (age > 7 ? ' old' : ''), title: 'Opened ' + x.when}, age ? age + 'd' : 'new'),
        h('div', null, h('p', {class: 'ti'}, x.title),
          h('p', {class: 'om'}, h('span', null, x.id), x.owner ? h('span', null, x.owner) : null,
            c ? h('span', {class: 'cl'}, `Claimed by ${c.by} until ${fd(c.until)} ${c.until.slice(11, 16)}`) : x.status === 'in_progress' ? h('span', {class: 'cl'}, 'In progress') : null,
            x.due ? h('span', null, 'Due ' + fd(x.due)) : null),
          x.note ? h('p', {class: 'nt'}, x.note) : null,
          x.links.length ? h('div', {class: 'mt'}, ...x.links.map(chipEl)) : null)));
    });
    const sec = h('section', {class: 'og'}, h('h3', null, name, h('span', {class: 'n'}, String(xs.length))), xs.length ? ul : h('p', {class: 'empty'}, 'Nothing here.'));
    if (xs.length > CAP) {
      const b = h('button', {class: 'more', type: 'button'}, showAll.has(k) ? 'Show fewer' : `Show all ${xs.length}`);
      b.onclick = () => { showAll.has(k) ? showAll.delete(k) : showAll.add(k); openList(open); };
      sec.append(b);
    }
    box.append(sec);
  }
}

// Timeline: done work by day, newest first, rendered in batches as you scroll.
// GitHub-style collapse: 5+ items of one kind on one day become one row with their artifacts; search turns it off.
let days = [], pos = 0, lastMonth = '', lastList = [];
const tl = $('#tl'), older = $('#older'), GMIN = 5;
const tm = x => { const t = x.when.slice(11, 16);
  // ponytail: 12:00 is the placeholder `log`/`import` write for date-only entries, so it shows no time; a real noon close loses its time too
  return h('time', {class: 'tm', datetime: x.day + (t && t !== '12:00' ? 'T' + t : '')}, t === '12:00' ? '' : t); };
const badge = x => h('span', {class: 'bdg'}, h('i', {style: `background:var(--k${x.g})`}), x.cat);
function entry(x) {
  return h('li', {class: 'en'}, tm(x),
    h('div', null,
      h('p', {class: 'ti'}, badge(x), x.title, h('span', {class: 'ses'}, x.updated_by || x.owner || ''), ...x.links.map(chipEl)),
      x.ev ? h('details', {class: 'ev'}, h('summary', null, x.ev)) : null));
}
function group(ys) {
  const m = new Map();
  ys.forEach(y => y.links.forEach(l => { const k = l.k + l.t, c = m.get(k); c ? c.n++ : m.set(k, {l, n: 1}); }));
  const arts = [...m.values()].sort((p, q) => q.n - p.n);
  const det = h('details', {class: 'gd'}, h('summary', null, `Show all ${ys.length}`));
  det.addEventListener('toggle', () => { if (det.open && !det.querySelector('ol')) det.append(h('ol', null, ...ys.map(entry))); });
  return h('li', {class: 'en'}, tm(ys[0]), h('div', null,
    h('p', {class: 'ti'}, badge(ys[0]), `${ys.length} done`, arts.length ? ` on ${arts.length} artifact${arts.length === 1 ? '' : 's'}` : ''),
    arts.length ? h('div', {class: 'mt'}, ...arts.slice(0, 6).map(({l, n}) => { const e = chipEl(l); if (n > 1) e.append(h('span', {class: 'k'}, '×' + n)); return e; }),
      arts.length > 6 ? h('span', {class: 'ses'}, `and ${arts.length - 6} more`) : null) : null,
    det));
}
function more() {
  const frag = document.createDocumentFragment(), grp = !F.q.trim();
  for (let n = 0; pos < days.length && n < 250; pos++) {   // ~250 rows per batch
    const {day, xs} = days[pos], m = day.slice(0, 7), per = new Map(), seen = new Set(), rows = [];
    if (grp) xs.forEach(x => per.set(x.cat, (per.get(x.cat) || 0) + 1));
    for (const x of xs) {
      if (!grp || per.get(x.cat) < GMIN) rows.push(entry(x));
      else if (!seen.has(x.cat)) { seen.add(x.cat); rows.push(group(xs.filter(y => y.cat === x.cat))); }
    }
    n += rows.length;
    if (m !== lastMonth) { frag.append(h('h3', {class: 'month'}, `${MONTH[+m.slice(5) - 1]} ${m.slice(0, 4)}`)); lastMonth = m; }
    frag.append(h('section', {class: 'day'},
      h('h4', {class: 'dh'}, h('button', {class: 'dhb', type: 'button', 'data-day': day, 'aria-label': `What I did on ${WDL[wd(dn(day))]}, ${fy(day)}: ${xs.length} done`},
        h('span', {class: 'dn'}, String(+day.slice(8))), h('span', {class: 'dm'}, h('b', null, `${MON[+day.slice(5, 7) - 1]}, ${WD[wd(dn(day))]}`), `${xs.length} done`))),
      h('ol', null, ...rows)));
  }
  tl.append(frag);
  older.hidden = pos >= days.length;
  older.textContent = `Show older days (${days.length - pos} more)`;
}
older.onclick = more;
tl.addEventListener('click', e => { const b = e.target.closest('.dhb'); if (b) openDay(b.dataset.day); });
new IntersectionObserver(es => { if (es[0].isIntersecting && pos < days.length) more(); }, {rootMargin: '600px'}).observe(older);
function timeline(done) {
  tl.textContent = ''; days = []; pos = 0; lastMonth = ''; lastList = done;
  let cur = null;
  for (const x of done) { if (!cur || cur.day !== x.day) days.push(cur = {day: x.day, xs: []}); cur.xs.push(x); }
  $('#dn').textContent = num(done.length);
  $('#copied').textContent = '';
  if (!done.length) tl.append(h('p', {class: 'empty'}, 'No done work matches these filters. Clear filters to see everything.'));
  more();
}
// "What I did" panel: shown when one day or one Monday-to-Sunday week is selected, so "what did I do that day?" has a one-glance answer.
const WDL = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
// One phrase per kind (one per default group), with the verbs worth calling out (PRs merged or opened, issues closed) split out first.
const GNOUN = [['code change', 'code changes'], ['review', 'reviews'], ['issue update', 'issue updates'], ['deep dive or doc', 'deep dives and docs'],
  ['message', 'messages'], ['tooling change', 'tooling changes'], ['task', 'tasks'], ['ops change', 'ops changes'], ['other item', 'other items']];
// ponytail: the verb comes from the title's first word ("Merged PR …", "Closed issue …"); a title worded differently counts as a plain update
const noun = x => x.cat === 'pr' && /^merged\b/i.test(x.title) ? ['PR merged', 'PRs merged', 0]
  : x.cat === 'pr' && /^opened\b/i.test(x.title) ? ['PR opened', 'PRs opened', 0]
  : x.cat === 'issue' && /^closed\b/i.test(x.title) ? ['issue closed', 'issues closed', 0]
  : [...(CFG.groups ? [GROUPS[x.g].n + ' item', GROUPS[x.g].n + ' items'] : GNOUN[x.g] || GNOUN[GNOUN.length - 1]), 1];   // config groups: their own names
function countLine(xs) {
  const m = new Map();
  xs.forEach(x => { const [s, p, r] = noun(x), c = m.get(p); c ? c.n++ : m.set(p, {s, p, r, n: 1, g: x.g}); });
  return [...m.values()].sort((a, b) => a.g - b.g || a.r - b.r || b.n - a.n).map(c => `${c.n} ${c.n === 1 ? c.s : c.p}`).join(', ');
}
// Same kind and title on the same day or week ("Comment on own CR-1 …" x4) is one row with a count and all its links.
function merged(ys) {
  const m = new Map();
  ys.forEach(x => { const k = x.cat + '|' + x.title, c = m.get(k); if (!c) return m.set(k, {x, n: 1, links: [...x.links]});
    c.n++; x.links.forEach(l => c.links.some(o => ident(o) === ident(l)) || c.links.push(l)); });
  return [...m.values()];
}
function selection() {
  const a = F.from, b = F.to; if (!a || !b) return null;
  if (a === b) return {k: 'day', title: `What I did on ${WDL[wd(dn(a))]}, ${fy(a)}`};
  const A = dn(a);
  return wd(A) === 0 && (dn(b) === A + 6 || b === today && wk(T) === A) ? {k: 'week', title: `Week of ${fy(a)}`, sub: `Monday ${fd(a)} to ${WDL[wd(dn(b))]} ${fy(b)}`} : null;
}
const hhmm = x => { const t = x.when.slice(11, 16); return t === '12:00' ? '' : t; };   // 12:00 is the date-only placeholder (see tm above)
const whenText = (x, k) => k === 'day' ? hhmm(x) : k === 'week' ? `${WD[wd(x.d)]} ${hhmm(x)}`.trim() : `${x.day} ${hhmm(x)}`.trim();
// Plain text for chat or mail: a header line, the counts, then one line per item under plain kind headings: "HH:MM  kind  title  full URLs".
function plainText(xs) {
  const sel = selection(), out = [`${sel ? sel.title : 'Work done, ' + periodLabel()} (${xs.length} done)`];
  if (xs.length) out.push(countLine(xs));
  GROUPS.forEach((g, i) => {
    const ys = xs.filter(x => x.g === i); if (!ys.length) return;
    out.push('', `${g.n} (${ys.length})`, ...merged(ys).map(({x, n, links}) => [whenText(x, sel && sel.k), x.cat, x.title + (n > 1 ? ` (x${n})` : ''), ...links.map(l => l.u)].filter(Boolean).join('  ')));
  });
  return out.join('\n');
}
async function copyText(status) {
  const text = plainText(lastList);
  let ok = true;
  try { await navigator.clipboard.writeText(text); }
  catch (_) { const t = h('textarea'); t.value = text; document.body.append(t); t.select(); ok = document.execCommand('copy'); t.remove(); }
  status.textContent = ok ? `Copied ${num(lastList.length)} items as plain text.` : 'The browser blocked the clipboard. Try again from a click.';
}
const PCAP = 8, panelOpen = new Set();
let panelKey = '';
function dayPanel(done) {
  const sel = selection(), p = $('#day');
  p.hidden = !sel; if (!sel) return;
  if (panelKey !== F.from + F.to) { panelKey = F.from + F.to; panelOpen.clear(); $('#dcopied').textContent = ''; }
  const unit = sel.k;
  $('#dayh').textContent = sel.title;
  $('#days').textContent = sel.sub || '';
  $('#dprev').setAttribute('aria-label', 'Previous ' + unit); $('#dprev').title = 'Previous ' + unit; $('#dprev').disabled = !shifted(-1, unit);
  $('#dnext').setAttribute('aria-label', 'Next ' + unit); $('#dnext').title = 'Next ' + unit; $('#dnext').disabled = !shifted(1, unit);
  $('#dayc').textContent = done.length ? `${num(done.length)} done: ${countLine(done)}.` : `Nothing done this ${unit} for these filters.`;
  const box = $('#dayl'); box.textContent = '';
  GROUPS.forEach((g, i) => {
    const ys = done.filter(x => x.g === i); if (!ys.length) return;
    const ul = h('ul', {class: 'dl'});
    const rows = merged(ys);
    (panelOpen.has(i) ? rows : rows.slice(0, PCAP)).forEach(({x, n, links}) => ul.append(h('li', null, h('span', {class: 'tm'}, whenText(x, unit)),
      h('div', null, h('p', {class: 'ti', title: x.title.length > 140 ? x.title : null}, badge(x), x.title.length > 140 ? x.title.slice(0, 137) + '…' : x.title,
        n > 1 ? h('span', {class: 'ses'}, `${n} times`) : null),
        links.length ? h('div', {class: 'mt'}, ...links.map(chipEl)) : null))));
    const sec = h('section', {class: 'og'}, h('h3', null, h('i', {style: `background:var(--k${i})`}), g.n, h('span', {class: 'n'}, String(ys.length))), ul);
    if (rows.length > PCAP) {
      const b = h('button', {class: 'more', type: 'button'}, panelOpen.has(i) ? 'Show fewer' : `Show all ${rows.length} rows`);
      b.onclick = () => { panelOpen.has(i) ? panelOpen.delete(i) : panelOpen.add(i); dayPanel(done); };
      sec.append(b);
    }
    box.append(sec);
  });
}
$('#dprev').onclick = () => { const r = shifted(-1, (selection() || {}).k); if (r) setRange(...r); };
$('#dnext').onclick = () => { const r = shifted(1, (selection() || {}).k); if (r) setRange(...r); };
$('#dcopy').onclick = () => copyText($('#dcopied'));
$('#copy').onclick = () => copyText($('#copied'));
// From the timeline: a day header selects that day and moves focus to the panel, so keyboard users land on the answer.
const openDay = d => { setRange(d, d); const p = $('#day'); p.focus({preventScroll: true}); p.scrollIntoView({block: 'start'}); };

function render() {
  const terms = F.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const base = x => (!F.who || x.owner === F.who || x.updated_by === F.who) && (!F.src || x.src === F.src) && terms.every(t => x.q.includes(t));
  const shown = x => !F.hide.has(x.g);
  const pre = doneAll.filter(x => base(x) && (!F.from || x.day >= F.from) && (!F.to || x.day <= F.to));
  const n = Array(NG).fill(0); pre.forEach(x => n[x.g]++);
  chips.forEach((b, i) => { b.querySelector('.n').textContent = num(n[i]); b.setAttribute('aria-pressed', String(!F.hide.has(i))); });
  const done = pre.filter(shown), all = doneAll.filter(x => base(x) && shown(x));
  const open = items.filter(x => OPEN.has(x.status) && base(x) && shown(x));   // open items ignore the date range
  const prev = shifted(-1, unitOf()), prevN = prev ? all.filter(x => x.day >= prev[0] && x.day <= prev[1]).length : 0;
  band(all, open); drawBars(done); summary(done, prev, prevN); topWork(done); drawCal(all); dayPanel(done); openList(open); timeline(done);
  $('#clear').disabled = !(F.q || F.who || F.src || F.from || F.to || F.hide.size);
  $('#fst').textContent = F.hide.size ? `${F.hide.size} kind${F.hide.size === 1 ? '' : 's'} hidden` : '';   // the chips scroll away; the bar keeps saying so
}
// Theme button cycles Auto, Light, Dark and remembers the choice; Auto follows the OS live. Only the charts need redrawing, CSS follows html.dark.
const retheme = () => { applyTheme(); drawBars(lastDone); drawCal(calAll); };
$('#theme').onclick = () => { MODE = {auto: 'light', light: 'dark', dark: 'auto'}[MODE]; ROOT.dataset.mode = MODE; try { localStorage.setItem('worklog-theme', MODE); } catch (_) {} retheme(); };
MQ.addEventListener('change', () => MODE === 'auto' && retheme());
syncPeriod();
render();
})();
