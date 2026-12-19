"""Offline tests for careers.py. Fakes every website and AI call, so nothing touches the network.
Run from the jobwatch folder: python3 test_careers.py"""
import json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import careers as C
FAILED = []
def ok(c, m):
    print(('PASS ' if c else 'FAIL ') + m)
    if not c:
        FAILED.append(m)

# link finding
home = '<nav><a href="/alan/">Alan</a><a href="/hiring/">Hiring</a><a href="https://x.com/s">X</a><a href="/blog/we-are-hiring">Blog: hiring news</a></nav>'
ok(C.career_links(home, 'https://sequent.inc/', 'https://sequent.inc/') == ['https://sequent.inc/hiring/'], 'Sequent-style Hiring link found')
md = 'Menu [Docs](https://docs.foo.xyz) [Careers](https://foo.notion.site/Careers-123) [Twitter](https://x.com/foo)'
ok(C.career_links(md, 'https://foo.xyz/', 'https://foo.xyz/') == ['https://foo.notion.site/Careers-123'], 'reader-rendered Careers link to notion found')
ats = '<a href="https://jobs.ashbyhq.com/foo">See roles</a><a href="/careers">Careers</a>'
ok(C.career_links(ats, 'https://foo.xyz/', 'https://foo.xyz/')[0] == 'https://jobs.ashbyhq.com/foo', 'job board link ranked first')
ok(C.career_links('<a href="https://linkedin.com/company/foo/jobs">Jobs</a><a href="https://other.com/jobs">x</a>', 'https://foo.xyz/', 'https://foo.xyz/') == [], 'LinkedIn and other sites ignored')
ok(C.career_links('<a href="/about">About</a>', 'https://foo.xyz/', 'https://foo.xyz/') == [], 'no careers link -> nothing')

# GitHub line, with a fake GitHub API
def fake_gh(path):
    if path.startswith('users/acme-labs/repos'): return [{'pushed_at': '2026-12-17T00:00:00Z'}]
    if path.startswith('users/acme-labs'): return {'type': 'Organization', 'public_repos': 12}
    if path.startswith('search/issues'): return {'total_count': 3 if 'good' in path else 1}
    raise RuntimeError('unexpected ' + path)
C._gh = fake_gh
ok(C.github_owner('<a href="https://github.com/acme-labs/core">Code</a>', 'https://acme.io/') == 'acme-labs', 'GitHub org found from a repo link')
ok(C.github_owner('[GitHub](https://github.com/orgs/acme-labs/repositories)', 'https://acme.io/') == 'acme-labs', 'GitHub org found from an orgs link')
ok(C.github_owner('<a href="https://github.com/sponsors/x">Sponsor</a>', 'https://acme.io/') is None, 'GitHub sponsor links ignored')
line = C.github_line('acme-labs')
ok('12 repos' in line and '3 good first issues' in line and '1 help wanted' in line, 'GitHub line has repos and open issues')
ok(C.github_line(None) == 'no GitHub linked on their site', 'says so when no GitHub is linked')
ok('could not check' in C.github_line('broken-org'), 'GitHub errors do not break the check')

# full flow with fake network
pages = {'https://sequent.inc/': home, 'https://sequent.inc/hiring/': '<h1>Research Engineer</h1>' + 'x '*300,
         'https://acme.io/': '<a href="/careers">Careers</a>', 'https://acme.io/careers': 'roles ' * 150}
C._website = lambda name, url: ({'Sequent':'https://sequent.inc/','Acme':'https://acme.io/','Nosite':None,'Down':'https://down.io/'}[name], None)
C._fetch = lambda u: (u, pages.get(u, ''))
C._get = lambda u: (u, pages.get(u, ''))
calls = []
def fake_ai(name, texts):
    calls.append(name)
    if name == 'Acme': raise RuntimeError('AI check failed')
    return [{'title':'Research Engineer','url':'','where':'Remote','keep':True,'us_only':False,'why':'verification agents'},
            {'title':'Senior Solidity Engineer','keep':False},
            {'title':'QA Engineer','url':'https://sequent.inc/hiring/qa','where':'Remote US','keep':True,'us_only':True,'why':'testing'}]
C._ai = fake_ai
rows = [dict(name=n, project_url='', amount='$2.2M', week_ending='2026-11-29') for n in ('Sequent','Acme','Nosite','Down')]
C.funded_rows = lambda days, log=print: rows
seen = {}
hits = C.check({}, seen, log=print)
ok(len(hits) == 2, 'only the 2 kept roles posted')
ok(hits[0]['url'] == 'https://sequent.inc/hiring/' and hits[0]['label'] == 'JOB · funded', 'role with no link points at hiring page')
ok('no GitHub linked' in hits[0]['detail'], 'posted role carries the GitHub line')
ok(hits[1]['label'] == 'JOB · funded · US-only?', 'US-only role tagged, not dropped')
ok('careers-check:sequent' in seen and 'careers-check:nosite' in seen, 'clean checks marked')
ok(seen['careers-check:acme'] < time.time()-6*86400 and seen['careers-check:down'] < time.time()-6*86400, 'AI failure and dead site retried tomorrow')
ok(C.check({}, seen, log=print) == [] and calls.count('Acme')==1, 'second run same day: nothing reposted, failures not retried yet')
ok(calls.count('Sequent') == 1, 'Sequent not re-read within the week')
seen['careers-check:sequent'] -= 8*86400
ok(C.check({}, seen, log=print) == [], 'a week later: re-read, same roles not reposted')
ok(calls.count('Sequent') == 2, 'weekly recheck happened')
ok(C.check({'careers':{'enabled':False}}, {}, log=print) == [], 'can be switched off in config')
seen2 = {}; C.check({'careers':{'max_companies_per_run':1}}, seen2, log=print)
ok(sum(k.startswith('careers-check') for k in seen2) == 1, 'per-run cap respected')
from datetime import date

# new cases
ok(C._is_ats('https://jobs.dover.com/acme'), 'Dover boards count as job boards')
ok(C.career_links('<a href="https://app.dover.com/jobs/proto?a=1&amp;b=2">Careers</a>','https://p.xyz/','https://p.xyz/')==['https://app.dover.com/jobs/proto?a=1&b=2'], '&amp; in links decoded')
ok(C.ats_api('https://hypepartners.recruitee.com/')[0]=='recruitee' and C.ats_api('https://jobs.ashbyhq.com/foo/123')[1].endswith('/job-board/foo'), 'job board feeds recognised')
ok(C.ats_roles('lever', json.dumps([{'text':'QA Engineer','categories':{'location':'Remote'},'hostedUrl':'https://jobs.lever.co/x/1'}])).startswith('ROLE: QA Engineer | location: Remote'), 'lever feed read')
pages.update({'https://hype.io/':'<a href="https://hype.recruitee.com/">Careers</a>','https://hype.recruitee.com/api/offers/':'{"offers": []}',
  'https://eth.fi/':'<a href="https://careers.eth.fi/">Careers</a>','https://careers.eth.fi/':'<div>Loading</div>',
  'https://dov.io/':'<a href="https://jobs.dover.com/dov">Jobs</a>','https://jobs.dover.com/dov':'<div id=root></div>',
  'https://r.jina.ai/https://jobs.dover.com/dov':'Market Analyst Founding Engineer '*30})
C._website = lambda name, url: ({'Hype':'https://hype.io/','Eth':'https://eth.fi/','Dov':'https://dov.io/'}[name], None)
n=len(calls)
r=C.check_company(dict(name='Hype')); ok(r[0]=='done' and r[3]=='job board has no open roles' and len(calls)==n, 'empty job board: done, no AI call')
r=C.check_company(dict(name='Eth')); ok(r[0]=='retry' and r[3]=='careers page unreadable', 'unreadable page retried, not marked as no roles')
r=C.check_company(dict(name='Dov')); ok(r[0]=='done' and calls[-1]=='Dov', 'JS-only board read through the reader')
fails = 0
print(f'{len(FAILED)} failed')
sys.exit(1 if FAILED else 0)
