import hashlib
import json
import re
import shutil
import tempfile
import time
from datetime import date
from urllib.parse import urlsplit
from .core import assess, canonical, profile
from .resume import generate, cleanup
from .security import load_state, save_state

class NeedsHuman(Exception): pass

def job_hash(job):
    return hashlib.sha256(json.dumps(job,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

def policy_for(job, cfg):
    for adapter in cfg.get('adapters',[]):
        if adapter.get('job_url') != job['url']: continue
        policy=adapter.get('policy',{})
        if not policy.get('automation_permitted') or not policy.get('evidence_url') or not policy.get('permission_quote'):
            raise NeedsHuman('Falta permissão documentada de automação do formulário')
        try:
            reviewed = date.fromisoformat(policy['reviewed_on'])
            age=(date.today()-reviewed).days
        except (KeyError,ValueError): raise NeedsHuman('Data de revisão da política inválida')
        if age<0 or age>30: raise NeedsHuman('Política precisa de nova revisão')
        if adapter.get('reviewed_job_sha256')!=job_hash(job): raise NeedsHuman('Vaga não revisada ou alterada')
        canonical(adapter['form_url'])
        canonical(policy['evidence_url'])
        if not adapter.get('confirmation_selector') or not adapter.get('confirmation_regex') or not adapter.get('confirmation_url_regex'):
            raise NeedsHuman('Adaptador não define confirmação inequívoca')
        return adapter
    raise NeedsHuman('Sem adaptador autorizado para esta vaga; candidatura assistida necessária')

def guard(page, adapter):
    host=urlsplit(page.url).hostname
    if host!=urlsplit(adapter['form_url']).hostname: raise NeedsHuman('Redirecionamento para domínio não autorizado')
    # Conservative by design. Human completes checks directly; no CAPTCHA-solving service.
    if page.locator('iframe[src*="captcha"], [class*="captcha"], [id*="captcha"], input[autocomplete="one-time-code"]').count():
        raise NeedsHuman('CAPTCHA ou código de segurança: intervenção manual necessária')
    if page.locator('input[type="password"]').count(): raise NeedsHuman('Login necessário; use o comando login')
    body=page.locator('body').inner_text()
    if re.search(r'access denied|verify you are human|verifique que voce|too many requests|checking your browser',body,re.I):
        raise NeedsHuman('Controle de acesso ou limite da plataforma')
    if re.search(r'position has been filled|no longer accepting|vaga encerrada|applications are closed',body,re.I):
        raise NeedsHuman('Vaga encerrada')

def fill(page, adapter, person, pdf):
    allowed={'name','email','phone','location','linkedin'}
    for field in adapter.get('fields',[]):
        key=field['profile_key']
        if key in allowed: value=person[key]
        elif key.startswith('answers.') and key[8:] in person.get('answers',{}): value=person['answers'][key[8:]]
        else: raise NeedsHuman('Resposta não documentada no perfil: '+key)
        locator=page.locator(field['selector'])
        if locator.count()!=1: raise NeedsHuman('Campo ausente ou ambíguo')
        action=field.get('action','fill')
        if action=='fill': locator.fill(str(value))
        elif action=='select': locator.select_option(str(value))
        elif action=='check' and isinstance(value,bool): locator.set_checked(value)
        else: raise NeedsHuman('Tipo de resposta não suportado')
    upload=page.locator(adapter['resume_selector'])
    if upload.count()!=1: raise NeedsHuman('Upload de currículo ausente ou ambíguo')
    upload.set_input_files(str(pdf))
    # Browser-native constraints plus adapter-specific required questions.
    invalid=page.locator('input:invalid, select:invalid, textarea:invalid')
    if invalid.count(): raise NeedsHuman('Campos obrigatórios pendentes; nenhuma resposta será inventada')
    for selector in adapter.get('required_review_selectors',[]):
        if page.locator(selector).count(): raise NeedsHuman('Pergunta adicional exige revisão')

def run_one(store,cfg,submit=False):
    cleanup(store.root,cfg.get('artifact_ttl_hours',24))
    cutoff=time.time()-86400
    used=store.db.execute("SELECT count(*) FROM applications WHERE (status IN ('submitted','unknown','submitting') OR checkpoint='submit_intent') AND updated>?",(cutoff,)).fetchone()[0]
    if used>=cfg.get('daily_limit',3): return {'status':'daily_limit'}
    job_id=store.claim()
    if job_id is None: return {'status':'idle_or_pilot_gate'}
    intent=False
    directory=None
    try:
        _,job=store.job(job_id)
        person=profile(store.root)
        if not assess(job,person)['eligible']: raise NeedsHuman('Elegibilidade mudou')
        adapter=policy_for(job,cfg)
        from playwright.sync_api import sync_playwright
        artifacts=store.root/'data'/'artifacts'
        artifacts.mkdir(parents=True,exist_ok=True)
        directory=tempfile.mkdtemp(prefix=f'job-{job_id}-',dir=artifacts)
        pdf,docx,manifest=generate(person,job,directory)
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True)
            state=load_state(store.root/'data'/'auth'/f"{urlsplit(adapter['form_url']).hostname}.dpapi")
            context=browser.new_context(storage_state=state)
            context.set_default_timeout(15000)
            page=context.new_page()
            response=page.goto(adapter['form_url'],wait_until='domcontentloaded',timeout=45000)
            if not response or response.status>=400: raise NeedsHuman('Formulário indisponível ou acesso limitado')
            guard(page,adapter)
            # Guard against stale/misdirected adapters. This literal marker must identify the exact vacancy.
            if not adapter.get('job_marker') or adapter['job_marker'] not in page.locator('body').inner_text():
                raise NeedsHuman('Identidade da vaga não confirmada no formulário')
            if page.locator(adapter['confirmation_selector']).count():
                raise NeedsHuman('Confirmação já presente antes do envio; revisar possível duplicata')
            fill(page,adapter,person,pdf)
            guard(page,adapter)
            if not submit:
                store.transition(job_id,'prepared',checkpoint='filled')
                return {'job_id':job_id,'status':'prepared','note':'Nenhum envio realizado'}
            # Durable write BEFORE the external side effect. Never auto-retry past this point.
            store.transition(job_id,'submitting',checkpoint='submit_intent')
            intent=True
            page.locator(adapter['submit_selector']).click(timeout=15000)
            confirmation=page.locator(adapter['confirmation_selector'])
            confirmation.wait_for(state='visible',timeout=30000)
            text=confirmation.inner_text()
            if not re.search(adapter['confirmation_regex'],text,re.I) or not re.search(adapter['confirmation_url_regex'],page.url):
                raise NeedsHuman('Envio sem confirmação inequívoca')
            evidence_dir=store.root/'data'/'evidence'
            evidence_dir.mkdir(parents=True,exist_ok=True)
            screenshot=evidence_dir/f'{job_id}.png'
            page.screenshot(path=str(screenshot),full_page=False)
            receipt={'at':time.time(),'url':page.url,'confirmation':text[:3000],
                     'screenshot_sha256':hashlib.sha256(screenshot.read_bytes()).hexdigest(),
                     'screenshot':str(screenshot.relative_to(store.root)),'resume':manifest,'mode':'browser_verified'}
            store.transition(job_id,'submitted',checkpoint='confirmed',receipt=receipt)
            context.close()
            browser.close()
            return {'job_id':job_id,'status':'submitted'}
    except NeedsHuman as exc:
        state='unknown' if intent else 'needs_human'
        store.transition(job_id,state,checkpoint='submit_intent' if intent else '',error=str(exc))
        return {'job_id':job_id,'status':state,'reason':str(exc)}
    except Exception as exc:
        # No exception text: browser errors can contain credentials or personal answers.
        attempts=store.db.execute('SELECT attempts FROM applications WHERE job_id=?',(job_id,)).fetchone()[0]
        state='unknown' if intent else ('failed' if attempts>=3 else 'retry')
        store.transition(job_id,state,checkpoint='submit_intent' if intent else '',error=type(exc).__name__)
        return {'job_id':job_id,'status':state,'error_type':type(exc).__name__}
    finally:
        if directory: shutil.rmtree(directory,ignore_errors=True)
        store.release()

def login(root,url):
    canonical(url)
    from playwright.sync_api import sync_playwright
    host=urlsplit(url).hostname
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=False)
        context=browser.new_context()
        page=context.new_page()
        page.goto(url)
        input('Faça login manualmente no navegador, incluindo MFA. Depois pressione Enter aqui. ')
        if urlsplit(page.url).hostname!=host: raise ValueError('Volte ao domínio original antes de salvar')
        save_state(root/'data'/'auth'/f'{host}.dpapi',context.storage_state())
        browser.close()

