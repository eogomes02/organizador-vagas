"""Read-only documented public APIs. No scraping of restricted job platforms."""
import json
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from .core import norm

def fetch(store, url, ttl=21600):
    row = store.db.execute('SELECT * FROM cache WHERE url=?',(url,)).fetchone()
    if row and row['next_fetch'] > time.time():
        if row['error']: raise RuntimeError(row['error'])
        return json.loads(row['body'])
    try:
        req = Request(url, headers={'User-Agent':'AI_JOB_AGENT/1.0 (personal job search)', 'Accept':'application/json'})
        with urlopen(req, timeout=30) as response:
            raw = response.read(15_000_001)
            if len(raw)>15_000_000: raise ValueError('Resposta excede limite')
            data = json.loads(raw)
        store.db.execute('INSERT OR REPLACE INTO cache VALUES(?,?,?,NULL)', (url,json.dumps(data),time.time()+ttl))
        store.db.commit()
        return data
    except Exception as exc:
        delay = 3600
        if isinstance(exc, HTTPError) and exc.code==429:
            try: delay = max(delay, int(exc.headers.get('Retry-After','3600')))
            except ValueError: pass
        # Redacted error: do not log request bodies, cookies or applicant details.
        message = f'{type(exc).__name__}: fonte indisponível; nova tentativa após cooldown'
        store.db.execute('INSERT OR REPLACE INTO cache VALUES(?,NULL,?,?)',(url,time.time()+delay,message))
        store.db.commit()
        raise RuntimeError(message) from None

def remotive(store):
    data = fetch(store,'https://remotive.com/api/remote-jobs')
    for j in data['jobs']:
        loc = norm(j.get('candidate_required_location',''))
        yield {'source':'Remotive','source_id':str(j['id']), 'title':j['title'], 'company':j['company_name'],
               'description':j['description'],'url':j['url'],'remote':True,
               'brazil_eligible':any(x in loc for x in ('brazil','brasil','worldwide','anywhere','latin america','latam','south america')),
               'location':j.get('candidate_required_location',''), 'language':'en', 'published':j.get('publication_date','')}

def himalayas(store, queries, pages=1):
    for query in queries:
        for page in range(1,min(pages,3)+1):
            url = 'https://himalayas.app/jobs/api/search?'+urlencode({'q':query,'country':'BR','sort':'recent','page':page})
            data = fetch(store,url)
            for j in data['jobs']:
                locs = j.get('locationRestrictions')
                eligible = isinstance(locs,list) and (not locs or any(norm(x) in ('brazil','brasil','br') for x in locs))
                zones = j.get('timezoneRestrictions',[])
                if zones and -3 not in zones: eligible = False
                text = norm(j['title']+' '+j.get('description',''))
                lang = 'pt' if any(x in text for x in ('voce','requisitos','responsabilidades','suporte tecnico','administrativo')) else 'en'
                yield {'source':'Himalayas','source_id':j['guid'],'title':j['title'],'company':j['companyName'],
                       'description':j.get('description',j.get('excerpt','')),'url':j['applicationLink'],
                       'remote':True,'brazil_eligible':eligible,'location':', '.join(locs or ['Worldwide']),
                       'language':lang,'expires':j.get('expiryDate',0),'published':j.get('pubDate',0)}
            if not data['jobs']: break
            time.sleep(1)

def search(store, cfg, person):
    result = {}
    for name in cfg['sources']:
        count = 0
        try:
            if name=='remotive': iterator = remotive(store)
            elif name=='himalayas': iterator = himalayas(store,cfg['queries'],cfg.get('search_pages',1))
            else: raise ValueError('Fonte não implementada')
            for job in iterator:
                store.add(job, person)
                count += 1
            result[name] = {'processed':count}
        except Exception as exc:
            result[name] = {'processed':count,'error':str(exc)}
            store.event(None,'source_error',name+': '+str(exc))
            store.db.commit()
    store.set('last_search', {'at':time.time(),'result':result})
    return result

