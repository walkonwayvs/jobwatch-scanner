#!/usr/bin/env python3
"""Careers pages of recently funded companies.

Every company on the crypto-fundraising weekly lists from the last 90 days gets
its own website checked for a careers / jobs / hiring page, once a week. Roles
that fit are returned as jobwatch hits for the job channel.

Test without posting or saving anything:
    python3 careers.py --company Sequent     one company, full detail
    python3 careers.py --preview 10          the 10 newest companies
"""
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

JW = Path(os.environ.get('JOBWATCH_DIR') or Path(__file__).resolve().parent)
if str(JW) not in sys.path:
    sys.path.insert(0, str(JW))

from discovery_site import _website, _fetch, _get, _text, _host  # noqa: E402
import html as H  # noqa: E402

ROWS_CACHE = JW / 'careers_rows.json'
EMPTY = 'This job board has no open roles right now.'
DAY = 86400

CAREER_WORDS = re.compile(
    r"\b(?:careers?|jobs|hiring|join\s+(?:us|the\s+team|our\s+team)|open\s+(?:roles|positions)"
    r"|work\s+with\s+us|we\s*'?re\s+hiring|vacancies)\b", re.I)
CAREER_PATH = re.compile(r'/(?:careers?|jobs|hiring|join(?:-us)?|open-roles|vacancies)(?:/|$|\.html)', re.I)
ATS = ('ashbyhq.com', 'greenhouse.io', 'lever.co', 'workable.com', 'wellfound.com', 'breezy.hr',
       'recruitee.com', 'teamtailor.com', 'bamboohr.com', 'workatastartup.com', 'gem.com', 'pinpointhq.com',
       'polymer.co', 'jobs.personio', 'rippling.com', 'web3.career', 'cryptojobslist.com', 'dover.com')
SOCIAL = ('x.com', 'twitter.com', 'linkedin.com', 't.me', 'discord', 'facebook', 'instagram', 'youtube',
          'medium.com', 'github.com', 'crypto-fundraising.info')

PROMPT = """You screen job openings for one person: a self-taught crypto infrastructure operator living in
Canada, no degree. He runs validators and nodes, writes Python and shell tooling, builds small onchain AI
agents, and does testing and verification work (he found 8 confirmed bugs in one project's privacy code).
He wants remote work he can do from Canada, full-time or contract.

Below is the careers page text of COMPANY, which recently raised money. List every open role on it.
For each role set keep to true only if ALL of these hold:
- remote or remote-friendly. Office-only or hybrid tied to one city is false.
- not senior, staff, principal, lead, head, director, VP or manager, and does not require 5+ years.
- the work is one of: testing, QA or verification (security review and auditing count), research engineer,
  node / validator / protocol infrastructure / DevOps / SRE work, AI agents or AI engineering,
  data or onchain analyst.
Sales, business development, marketing, growth, community, content, design, legal, finance, HR, recruiting
and operations/admin roles are always false. If the role is limited to the US (US only, US work
authorization) keep it if it otherwise fits, but set us_only true. If the page shows no specific roles
(only "send us your CV"), return an empty list.

Reply as JSON: {"roles": [{"title": "...", "url": "link to the role if the text shows one, else empty",
"where": "location or remote, a few words", "keep": true|false, "us_only": true|false,
"why": "at most 12 plain words on what the job is"}]}
"""


def ats_api(u):
    """(kind, api url) for job boards with a public feed, else None."""
    p = urlsplit(u)
    h, parts = (p.hostname or '').lower(), [x for x in p.path.split('/') if x]
    if h.endswith('.recruitee.com'):
        return 'recruitee', f"https://{h.split('.')[0]}.recruitee.com/api/offers/"
    if h in ('boards.greenhouse.io', 'job-boards.greenhouse.io') and parts:
        return 'greenhouse', f'https://boards-api.greenhouse.io/v1/boards/{parts[0]}/jobs'
    if h == 'jobs.lever.co' and parts:
        return 'lever', f'https://api.lever.co/v0/postings/{parts[0]}?mode=json'
    if h == 'jobs.ashbyhq.com' and parts:
        return 'ashby', f'https://api.ashbyhq.com/posting-api/job-board/{parts[0]}'
    return None


def ats_roles(kind, raw):
    """Role list from a job board feed as plain lines, or '' if it can't be read."""
    try:
        d = json.loads(raw)
    except Exception:
        return ''
    rows = []
    if kind == 'recruitee':
        rows = [(j.get('title'), j.get('location'), j.get('careers_url')) for j in d.get('offers', [])]
    elif kind == 'greenhouse':
        rows = [(j.get('title'), (j.get('location') or {}).get('name'), j.get('absolute_url')) for j in d.get('jobs', [])]
    elif kind == 'lever' and isinstance(d, list):
        rows = [(j.get('text'), (j.get('categories') or {}).get('location'), j.get('hostedUrl')) for j in d]
    elif kind == 'ashby':
        rows = [(j.get('title'), j.get('location'), j.get('jobUrl')) for j in d.get('jobs', [])]
    lines = [f'ROLE: {t} | location: {l or "not given"} | link: {u or ""}' for t, l, u in rows if t]
    return '\n'.join(lines) if lines else EMPTY


def read_page(u):
    """(base, text, raw) of a careers page or job board. Job boards with a public feed are read
    from the feed; other pages are read plainly and through the reader, keeping the fuller text."""
    if api := ats_api(u):
        kind, url = api
        _, raw = _get(url)
        txt = ats_roles(kind, raw) if raw else ''
        if txt:
            return u, txt, ''
    b1, p1 = _get(u)
    _, p2 = _get('https://r.jina.ai/' + u)
    t1, t2 = _text(p1), _text(p2)
    return b1, (t1 if len(t1) >= len(t2) else t2), p1 + '\n' + p2


GH_SKIP = {'sponsors', 'features', 'topics', 'marketplace', 'about', 'login', 'apps', 'settings', 'collections',
           'explore', 'enterprise', 'pricing', 'security', 'site', 'contact', 'customer-stories', 'readme'}


def github_owner(page, base):
    """GitHub org or user the company links from its own homepage, or None."""
    for u, _ in _links(page, base):
        if _host(u) not in ('github.com', 'www.github.com'):
            continue
        parts = [x for x in urlsplit(u).path.split('/') if x]
        if parts[:1] == ['orgs'] and len(parts) > 1:
            return parts[1]
        if parts and parts[0].lower() not in GH_SKIP:
            return parts[0]
    return None


def _gh(path):
    headers = {'Accept': 'application/vnd.github+json', 'User-Agent': 'jobwatch-careers'}
    tok = JW / 'token.txt'
    if tok.exists():
        headers['Authorization'] = 'Bearer ' + tok.read_text().strip()
    with urlopen(Request('https://api.github.com/' + path, headers=headers), timeout=20) as r:
        return json.loads(r.read())


def github_line(owner):
    """One short line on whether there is public code to contribute to before applying."""
    if not owner:
        return 'no GitHub linked on their site'
    try:
        from urllib.parse import quote
        user = _gh(f'users/{owner}')
        scope = 'org' if user.get('type') == 'Organization' else 'user'
        repos = _gh(f'users/{owner}/repos?sort=pushed&per_page=1')
        pushed = ''
        if repos:
            from datetime import datetime, timezone
            when = datetime.fromisoformat(repos[0]['pushed_at'].replace('Z', '+00:00'))
            pushed = f", last push {(datetime.now(timezone.utc) - when).days}d ago"
        counts = []
        for label in ('good first issue', 'help wanted'):
            q = quote(f'{scope}:{owner} is:issue is:open label:"{label}"')
            counts.append(_gh(f'search/issues?q={q}&per_page=1').get('total_count', 0))
        return (f"GitHub github.com/{owner}: {user.get('public_repos', 0)} repos{pushed}, "
                f"{counts[0]} good first issues, {counts[1]} help wanted")
    except Exception:
        return f'GitHub github.com/{owner} (could not check)'


def _key(name):
    return re.sub(r'[^a-z0-9]', '', name.lower())


def _links(page, base):
    """(url, link text) pairs from raw HTML and from reader-rendered markdown."""
    from urllib.parse import urljoin
    out = []
    for href, inner in re.findall(r'(?is)<a\b[^>]*?\bhref=["\']([^"\'#\s]+)["\'][^>]*>(.*?)</a>', page):
        out.append((urljoin(base, H.unescape(href)), re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', inner)).strip()[:80]))
    for text, href in re.findall(r'\[([^\]]{0,80})\]\((https?://[^)\s]+)\)', page):
        out.append((href, text.strip()))
    seen, uniq = set(), []
    for u, t in out:
        if u.startswith(('mailto:', 'javascript:', 'tel:')) or u in seen:
            continue
        seen.add(u)
        uniq.append((u, t))
    return uniq


def _same_site(u, site):
    a, b = re.sub(r'^www\.', '', _host(u)), re.sub(r'^www\.', '', _host(site))
    return bool(a) and (a == b or a.endswith('.' + b))


def _is_ats(u):
    return any(h in _host(u) for h in ATS)


def career_links(page, base, site):
    picks = []
    for u, text in _links(page, base):
        h = _host(u)
        if not h or any(s in h for s in SOCIAL):
            continue
        if _is_ats(u) or (CAREER_WORDS.search(text) and not re.search(r'\bblog\b', text, re.I)) \
                or (_same_site(u, site) and CAREER_PATH.search(urlsplit(u).path)):
            picks.append(u)
    # ATS boards first, they hold the actual role list
    picks.sort(key=lambda u: 0 if _is_ats(u) else 1)
    return picks[:2]


def _ai(name, pages):
    keyfile = JW / 'deepseek.key'
    if not keyfile.exists():
        raise RuntimeError('no deepseek.key')
    prompt = PROMPT.replace('COMPANY', name) + '\n\n' + '\n\n'.join(
        f'== page {u}\n{txt[:6000]}' for u, txt in pages)
    body = json.dumps({'model': 'deepseek-chat', 'temperature': 0, 'response_format': {'type': 'json_object'},
                       'messages': [{'role': 'user', 'content': prompt}]}).encode()
    headers = {'Authorization': 'Bearer ' + keyfile.read_text().strip(), 'Content-Type': 'application/json'}
    last = None
    for _ in range(2):
        try:
            with urlopen(Request('https://api.deepseek.com/chat/completions', data=body, headers=headers),
                         timeout=90) as r:
                out = json.loads(json.loads(r.read())['choices'][0]['message']['content'])
            roles = out.get('roles')
            if isinstance(roles, list):
                return [x for x in roles if isinstance(x, dict) and str(x.get('title') or '').strip()]
        except Exception as e:
            last = e
            time.sleep(3)
    raise RuntimeError(f'AI check failed: {type(last).__name__ if last else "bad reply"}')


def check_company(row):
    """Returns (status, roles, careers_url). status: done | retry. Never raises."""
    name = row['name']
    try:
        site, _ = _website(name, row.get('project_url'))
        if not site:
            return 'done', [], None, 'no website found'
        base, page = _fetch(site)
        if not page:
            return 'retry', [], None, 'website did not load'
        links = career_links(page, base, site)
        if not links:
            return 'done', [], None, 'no careers link on homepage'
        texts, fetched = [], set()
        for u in links:
            fetched.add(u)
            b, t, raw = read_page(u)
            texts.append((b, t))
            # a careers page that only points at a job board: read the board too
            for a in career_links(raw, b, site) if raw else []:
                if _is_ats(a) and a not in fetched and len(texts) < 3:
                    fetched.add(a)
                    texts.append(read_page(a)[:2])
        texts = [(b, t) for b, t in texts if t]
        feeds = [t for _, t in texts if t.startswith(('ROLE:', EMPTY))]
        if not feeds and sum(len(t) for _, t in texts) < 400:
            return 'retry', [], links[0], 'careers page unreadable'
        if feeds and all(t == EMPTY for t in feeds) and len(feeds) == len(texts):
            return 'done', [], texts[0][0], 'job board has no open roles'
        roles = _ai(name, texts)
        if any(r.get('keep') is True for r in roles):
            row['_github'] = github_line(github_owner(page, base))
        return 'done', roles, texts[0][0], f'{len(roles)} roles read'
    except Exception as e:
        return 'retry', [], None, f'{type(e).__name__}: {e}'


def funded_rows(days, log=print):
    """Every funded company from the last `days` days, newest raise first. Refreshed once a day."""
    try:
        c = json.loads(ROWS_CACHE.read_text())
        if c.get('day') == str(date.today()) and c.get('days') == days:
            return c['rows']
    except Exception:
        pass
    from discovery_funding import archive
    today = date.today()
    rows = {}
    for r in archive(today - timedelta(days=days), today):
        k = _key(r['name'])
        if not k:
            continue
        if k not in rows or r['week_ending'] > rows[k]['week_ending']:
            rows[k] = dict(name=r['name'], project_url=r.get('project_url'), amount=r.get('amount') or '',
                           week_ending=r['week_ending'])
    out = sorted(rows.values(), key=lambda r: r['week_ending'], reverse=True)
    try:
        ROWS_CACHE.write_text(json.dumps({'day': str(today), 'days': days, 'rows': out}))
    except Exception as e:
        log(f'  ! careers list not cached ({e})')
    return out


def to_hits(row, roles, careers_url):
    hits = []
    for r in roles:
        if r.get('keep') is not True:
            continue
        url = str(r.get('url') or '').strip()
        if not url.startswith('http'):
            url = careers_url
        label = 'JOB · funded · US-only?' if r.get('us_only') is True else 'JOB · funded'
        amount = row.get('amount') or 'undisclosed'
        hits.append({'source': f"{row['name']} (raised {amount})", 'title': str(r['title']).strip()[:120],
                     'detail': str(r.get('where') or '').strip()[:60] + (' · ' + row['_github'] if row.get('_github') else ''),
                     'url': url,
                     'matched': str(r.get('why') or 'role on their careers page').strip()[:120],
                     'label': label})
    return hits


def check(config, seen, log=print):
    """jobwatch source. Marks seen only for companies checked cleanly and roles posted."""
    cfg = config.get('careers', {})
    if cfg.get('enabled', True) is False:
        return []
    days = int(cfg.get('days', 90))
    every = int(cfg.get('recheck_days', 7)) * DAY
    cap = int(cfg.get('max_companies_per_run', 40))
    now = int(time.time())
    try:
        rows = funded_rows(days, log)
    except Exception as e:
        log(f'  ! careers: funding list failed ({type(e).__name__}: {e})')
        return []
    due = [r for r in rows if now - seen.get('careers-check:' + _key(r['name']), 0) >= every][:cap]
    hits = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(check_company, due))
    for row, (status, roles, curl, note) in zip(due, results):
        k = _key(row['name'])
        if status == 'done':
            seen['careers-check:' + k] = now
        else:  # try again tomorrow, not every 4 hours, so a dead site can't hog the queue
            seen['careers-check:' + k] = now - every + DAY
        for h in to_hits(row, roles, curl):
            rk = f"careers-role:{k}:{re.sub(r'[^a-z0-9]', '', h['title'].lower())[:40]}"
            if rk in seen:
                continue
            seen[rk] = now
            hits.append(h)
    retry = sum(1 for s, *_ in results if s == 'retry')
    log(f'  - careers: {len(rows)} funded companies, {len(due)} checked this run, '
        f'{retry} to retry, {len(hits)} roles kept')
    return hits


def _main():
    args = sys.argv[1:]
    if args[:1] == ['--company'] and len(args) > 1:
        want = _key(' '.join(args[1:]))
        rows = [r for r in funded_rows(90) if _key(r['name']) == want]
        if not rows:
            print('not on the funding lists from the last 90 days')
            return
        row = rows[0]
        site, _ = _website(row['name'], row.get('project_url'))
        print(f"{row['name']} | raised {row['amount']} | week {row['week_ending']} | site {site}")
        if site:
            b, p = _fetch(site)
            print('careers links:', career_links(p, b, site) if p else 'site did not load')
        status, roles, curl, note = check_company(row)
        print(f'status {status}: {note} | careers page {curl}')
        if row.get('_github'):
            print(row['_github'])
        for r in roles:
            print(f"  {'KEEP' if r.get('keep') is True else 'skip'} | {r.get('title')} | {r.get('where')} | {r.get('why')}")
        return
    if args[:1] == ['--preview']:
        n = int(args[1]) if len(args) > 1 else 10
        rows = funded_rows(90)
        print(f'{len(rows)} funded companies in the last 90 days, checking the newest {n}')
        rows = rows[:n]
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(check_company, rows))
        for row, (status, roles, curl, note) in zip(rows, results):
            kept = to_hits(row, roles, curl)
            print(f"{row['name'][:28]:28} {status:5} {note[:45]}" + (f' -> {len(kept)} kept' if kept else ''))
            for h in kept:
                print(f"     [{h['label']}] {h['title']} | {h['detail']}")
        return
    print(__doc__)


if __name__ == '__main__':
    _main()
