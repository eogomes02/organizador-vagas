import argparse
import importlib.util
import json
import sys
import time
from pathlib import Path
from .core import ROOT, Store, config, profile, load_json

def main():
    parser=argparse.ArgumentParser(description='AI_JOB_AGENT — automação local sem API paga')
    parser.add_argument('--root',type=Path,default=ROOT)
    sub=parser.add_subparsers(dest='command',required=True)
    for name in ('init','doctor','search','status','cleanup'): sub.add_parser(name)
    imp=sub.add_parser('import-jobs');imp.add_argument('file',type=Path)
    for name in ('prepare','queue','retry','validate-pilot','adapter-template'):
        p=sub.add_parser(name);p.add_argument('id',type=int)
    p=sub.add_parser('work');p.add_argument('--submit',action='store_true')
    p=sub.add_parser('cycle');p.add_argument('--submit',action='store_true')
    p=sub.add_parser('dashboard');p.add_argument('--port',type=int,default=8765)
    p=sub.add_parser('login');p.add_argument('url')
    args=parser.parse_args()
    store=Store(args.root)
    cfg=config(args.root)
    person=profile(args.root)
    result={}
    try:
        if args.command=='init':
            result={'database':str(store.path),'sources':[s['filename'] for s in person['sources']],'ai_calls':0}
        elif args.command=='doctor':
            result={'python':sys.version.split()[0],'root':str(args.root),'dependencies':{m:importlib.util.find_spec(m) is not None for m in ('playwright','docx','reportlab','pypdf')},'adapters_enabled':len(cfg['adapters']),'pilot_validated':store.get('pilot_validated',False)}
            if result['dependencies']['playwright']:
                from playwright.sync_api import sync_playwright
                with sync_playwright() as p: result['chromium_installed']=Path(p.chromium.executable_path).exists()
        elif args.command in ('search','cycle'):
            from .sources import search
            result=search(store,cfg,person)
            if args.command=='cycle':
                from .worker import run_one, policy_for, NeedsHuman
                # Only enqueue individually reviewed jobs with documented automation permission.
                for row in store.db.execute('SELECT id,content FROM jobs WHERE eligible=1 ORDER BY score DESC').fetchall():
                    try: policy_for(json.loads(row['content']),cfg)
                    except NeedsHuman: continue
                    store.queue(row['id'])
                result['worker']=run_one(store,cfg,args.submit)
        elif args.command=='import-jobs':
            jobs=load_json(args.file)
            if not isinstance(jobs,list): raise ValueError('Esperada lista JSON de vagas')
            ids=[]
            for j in jobs:
                if not all(k in j for k in ('title','company','description','url','remote','brazil_eligible','source')): raise ValueError('Vaga incompleta')
                if not isinstance(j['remote'],bool) or not isinstance(j['brazil_eligible'],bool): raise ValueError('Remoto/elegibilidade devem ser booleanos')
                ids.append(store.add(j,person))
            result={'imported_ids':ids}
        elif args.command=='prepare':
            from .resume import generate,cleanup
            cleanup(args.root,cfg['artifact_ttl_hours'])
            _,job=store.job(args.id)
            directory=args.root/'data'/'artifacts'/f'preview-{args.id}'
            pdf,docx,manifest=generate(person,job,directory)
            result={'pdf':str(pdf),'docx':str(docx),'manifest':manifest,'temporary_hours':cfg['artifact_ttl_hours']}
        elif args.command=='queue': store.queue(args.id);result={'queued':args.id}
        elif args.command=='retry':
            row=store.db.execute('SELECT status,checkpoint FROM applications WHERE job_id=?',(args.id,)).fetchone()
            if not row or row['status'] not in ('needs_human','failed','prepared') or row['checkpoint']=='submit_intent':
                raise ValueError('Não é seguro repetir; envios incertos ou confirmados nunca são reenviados automaticamente')
            store.db.execute("UPDATE applications SET status='queued',attempts=0,next_run=0,updated=? WHERE job_id=?",(time.time(),args.id));store.db.commit()
            result={'queued':args.id}
        elif args.command=='validate-pilot': store.validate_pilot(args.id);result={'pilot_validated':True}
        elif args.command=='work':
            from .worker import run_one
            result=run_one(store,cfg,args.submit)
        elif args.command=='login':
            from .worker import login
            login(args.root,args.url);result={'authentication':'saved_with_DPAPI'}
        elif args.command=='adapter-template':
            from .worker import job_hash
            _,job=store.job(args.id)
            result={'job_url':job['url'],'reviewed_job_sha256':job_hash(job),'form_url':'','job_marker':'',
                    'policy':{'automation_permitted':False,'evidence_url':'','permission_quote':'','reviewed_on':''},
                    'fields':[{'selector':'','profile_key':'name','action':'fill'}], 'resume_selector':'','submit_selector':'',
                    'confirmation_selector':'','confirmation_regex':'','confirmation_url_regex':'','required_review_selectors':[]}
        elif args.command=='cleanup':
            from .resume import cleanup
            cleanup(args.root,cfg['artifact_ttl_hours']);result={'cleanup':'done'}
        elif args.command=='dashboard':
            from .dashboard import serve
            serve(args.root,args.port)
        elif args.command=='status':
            result={'jobs':store.db.execute('SELECT count(*) FROM jobs').fetchone()[0],
                    'eligible':store.db.execute('SELECT count(*) FROM jobs WHERE eligible=1').fetchone()[0],
                    'applications':[dict(r) for r in store.db.execute('SELECT job_id,status,error FROM applications')],
                    'pilot_validated':store.get('pilot_validated',False)}
        print(json.dumps(result,ensure_ascii=False,indent=2))
    finally: store.close()

if __name__=='__main__':
    try: main()
    except (ValueError,RuntimeError) as exc:
        print(str(exc),file=sys.stderr)
        sys.exit(2)

