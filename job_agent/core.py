import hashlib
import html
import json
import re
import sqlite3
import time
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

ROOT = Path(__file__).resolve().parent.parent

def norm(value):
    return ''.join(c for c in unicodedata.normalize('NFKD', str(value).lower()) if not unicodedata.combining(c))

def plain(value):
    return re.sub(r'\s+', ' ', html.unescape(re.sub('<[^>]+>', ' ', value or ''))).strip()

def canonical(url):
    p = urlsplit(url)
    if p.scheme != 'https' or not p.hostname or p.username or p.password:
        raise ValueError('Somente URLs HTTPS públicas sem credenciais')
    query = [(k,v) for k,v in parse_qsl(p.query) if not k.lower().startswith(('utm_', 'ref'))]
    return urlunsplit(('https', p.netloc.lower(), p.path.rstrip('/'), urlencode(sorted(query)), ''))

def load_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))

def profile(root=ROOT):
    return load_json(root / 'profile.json')

def config(root=ROOT):
    return load_json(root / 'config.json')

ROLES = ('suporte', 'help desk', 'helpdesk', 'service desk', 'technical support', 'it support',
         'administrativo', 'administrativa', 'administrative', 'infraestrutura', 'infrastructure', 'desktop support')

def assess(job, person):
    title, body = norm(job['title']), norm(job['description'])
    alltext = title + ' ' + body
    reasons = []
    if not any(r in title for r in ROLES): reasons.append('fora das funções prioritárias')
    if re.search(r'\b(senior|sr\.?|pleno|manager|director|lead|coordenador|gerente|especialista)\b', title):
        reasons.append('senioridade acima do alvo')
    if re.search(r'\b(hybrid|hibrid[oa]|on.site|presencial)\b', alltext):
        reasons.append('regime presencial/híbrido ou ambíguo')
    if not job.get('remote'): reasons.append('100% remoto não comprovado')
    if not job.get('brazil_eligible'): reasons.append('elegibilidade no Brasil não comprovada')
    if re.search(r'(fluent|fluency|native|advanced|c1|c2|b2).{0,25}english|english.{0,25}(fluent|fluency|native|advanced|c1|c2|b2)|ingles.{0,25}(fluente|avancado)', alltext):
        reasons.append('exige inglês acima de B1 ou requer revisão')
    if job.get('expires', 0) and job['expires'] < time.time(): reasons.append('vaga expirada')
    matched = [s['id'] for s in person['skills'] if any(norm(a) in alltext for a in s['aliases'])]
    score = min(100, 45 + len(matched)*5 + (15 if re.search(r'\b(n1|junior|jr|entry|level 1|tier 1)\b', title) else 0))
    return {'eligible': not reasons, 'reasons': reasons, 'score': score, 'skills': matched}

class Store:
    def __init__(self, root=ROOT):
        self.root = Path(root)
        (self.root/'data').mkdir(parents=True, exist_ok=True)
        self.path = self.root/'data'/'jobs.sqlite3'
        self.db = sqlite3.connect(self.path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY, identity TEXT UNIQUE NOT NULL, url TEXT UNIQUE NOT NULL,
            company TEXT NOT NULL, title TEXT NOT NULL, content TEXT NOT NULL,
            score INTEGER NOT NULL, eligible INTEGER NOT NULL, reasons TEXT NOT NULL,
            seen REAL NOT NULL);
          CREATE TABLE IF NOT EXISTS applications (
            job_id INTEGER PRIMARY KEY REFERENCES jobs(id), status TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0, next_run REAL NOT NULL DEFAULT 0,
            lease_until REAL NOT NULL DEFAULT 0, checkpoint TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '', receipt TEXT, updated REAL NOT NULL);
          CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY, at REAL NOT NULL, job_id INTEGER, kind TEXT NOT NULL, detail TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS cache (
            url TEXT PRIMARY KEY, body TEXT, next_fetch REAL NOT NULL, error TEXT);
          CREATE TABLE IF NOT EXISTS worker_lock (id INTEGER PRIMARY KEY CHECK(id=1), until REAL NOT NULL);
          PRAGMA user_version=1;
        ''')

    def close(self): self.db.close()

    def event(self, job_id, kind, detail=''):
        self.db.execute('INSERT INTO events(at,job_id,kind,detail) VALUES(?,?,?,?)', (time.time(),job_id,kind,detail))

    def get(self, key, default=None):
        row = self.db.execute('SELECT value FROM kv WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        self.db.execute('INSERT OR REPLACE INTO kv VALUES(?,?)', (key,json.dumps(value)))
        self.db.commit()

    def add(self, job, person):
        job = dict(job)
        job['description'] = plain(job['description'])
        url = canonical(job['url'])
        # Conservative cross-source duplicate suppression: company + exact normalized role.
        identity = hashlib.sha256((norm(job['company']).strip()+'|'+norm(job['title']).strip()).encode()).hexdigest()
        result = assess(job, person)
        self.db.execute('INSERT OR IGNORE INTO jobs(identity,url,company,title,content,score,eligible,reasons,seen) VALUES(?,?,?,?,?,?,?,?,?)',
                        (identity,url,job['company'],job['title'],json.dumps(job,ensure_ascii=False),result['score'],int(result['eligible']),json.dumps(result['reasons'],ensure_ascii=False),time.time()))
        row = self.db.execute('SELECT id FROM jobs WHERE identity=? OR url=?', (identity,url)).fetchone()
        self.db.commit()
        return row[0]

    def job(self, job_id):
        row = self.db.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
        if not row: raise ValueError('Vaga não encontrada')
        return dict(row), json.loads(row['content'])

    def queue(self, job_id):
        row, job = self.job(job_id)
        if not assess(job, profile(self.root))['eligible']: raise ValueError('Vaga não elegível; revise os motivos no painel')
        self.db.execute('INSERT OR IGNORE INTO applications(job_id,status,updated) VALUES(?,?,?)',(job_id,'queued',time.time()))
        self.event(job_id,'queued')
        self.db.commit()

    def claim(self):
        now = time.time()
        self.db.execute('BEGIN IMMEDIATE')
        try:
            self.db.execute("UPDATE applications SET status=CASE WHEN checkpoint='submit_intent' THEN 'unknown' ELSE 'retry' END, error='Processo interrompido; checkpoint recuperado' WHERE status IN ('working','submitting') AND lease_until<?",(now,))
            # Pilot gate is durable and global, including indeterminate submissions.
            used = self.db.execute("SELECT count(*) FROM applications WHERE status IN ('submitted','unknown','submitting') OR checkpoint='submit_intent'").fetchone()[0]
            if used and not self.get('pilot_validated',False):
                self.db.commit()
                return None
            lock = self.db.execute('SELECT until FROM worker_lock WHERE id=1').fetchone()
            if lock and lock[0]>now:
                self.db.commit()
                return None
            row = self.db.execute("SELECT job_id FROM applications WHERE status IN ('queued','retry') AND next_run<=? AND attempts<3 ORDER BY job_id LIMIT 1",(now,)).fetchone()
            if row:
                self.db.execute('INSERT OR REPLACE INTO worker_lock VALUES(1,?)',(now+900,))
                self.db.execute("UPDATE applications SET status='working',attempts=attempts+1,lease_until=?,updated=? WHERE job_id=?",(now+900,now,row[0]))
            self.db.commit()
            return row[0] if row else None
        except BaseException:
            self.db.rollback()
            raise

    def transition(self, job_id, state, checkpoint='', error='', receipt=None):
        self.db.execute('UPDATE applications SET status=?,checkpoint=?,error=?,receipt=COALESCE(?,receipt),updated=?,next_run=? WHERE job_id=?',
                        (state,checkpoint,error,json.dumps(receipt,ensure_ascii=False) if receipt else None,time.time(),time.time()+3600,job_id))
        self.event(job_id,state,error)
        self.db.commit()

    def release(self):
        self.db.execute('DELETE FROM worker_lock WHERE id=1')
        self.db.commit()

    def validate_pilot(self, job_id):
        row = self.db.execute("SELECT receipt FROM applications WHERE job_id=? AND status='submitted'",(job_id,)).fetchone()
        if not row or not row[0]: raise ValueError('É necessária confirmação real registrada antes de ampliar')
        self.set('pilot_validated', True)
        self.event(job_id, 'pilot_validated')
        self.db.commit()

