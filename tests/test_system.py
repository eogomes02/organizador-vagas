import copy
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from job_agent.core import ROOT,Store,assess,canonical,profile,config
from job_agent.resume import generate,select,cleanup
from job_agent.worker import NeedsHuman,policy_for,job_hash,run_one
from job_agent.dashboard import render
from job_agent.security import protect,save_state,load_state

def vacancy(**changes):
    job={'title':'Suporte Técnico N1','company':'Empresa de teste','description':'100% remoto, Brasil. Windows, Excel e suporte ao usuário.',
         'url':'https://employer.example/jobs/1','source':'Fixture de teste','remote':True,'brazil_eligible':True,'language':'pt'}
    job.update(changes)
    return job

class SystemTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        (self.root/'profile.json').write_text((ROOT/'profile.json').read_text(encoding='utf-8'),encoding='utf-8')
        self.store=Store(self.root)
        self.person=profile()
    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()
    def add(self,**kw): return self.store.add(vacancy(**kw),self.person)
    def test_remote_brazil_is_eligible(self): self.assertTrue(assess(vacancy(),self.person)['eligible'])
    def test_hybrid_rejected(self): self.assertFalse(assess(vacancy(description='Trabalho híbrido'),self.person)['eligible'])
    def test_on_site_rejected(self): self.assertFalse(assess(vacancy(description='On-site weekly'),self.person)['eligible'])
    def test_remote_unconfirmed_rejected(self): self.assertFalse(assess(vacancy(remote=False),self.person)['eligible'])
    def test_brazil_unconfirmed_rejected(self): self.assertFalse(assess(vacancy(brazil_eligible=False),self.person)['eligible'])
    def test_advanced_english_rejected(self): self.assertFalse(assess(vacancy(description='English C1 required'),self.person)['eligible'])
    def test_senior_rejected(self): self.assertFalse(assess(vacancy(title='Senior Technical Support'),self.person)['eligible'])
    def test_expired_rejected(self): self.assertFalse(assess(vacancy(expires=time.time()-1),self.person)['eligible'])
    def test_unrelated_rejected(self): self.assertFalse(assess(vacancy(title='Backend Engineer'),self.person)['eligible'])
    def test_canonical_tracking(self): self.assertEqual(canonical('https://example.com/a/?utm_source=x&id=2#x'),'https://example.com/a?id=2')
    def test_unsafe_url_rejected(self):
        for url in ('javascript:alert(1)','http://example.com','https://user:password@example.com'):
            with self.assertRaises(ValueError): canonical(url)
    def test_duplicates_across_sources(self):
        a=self.add();b=self.add(url='https://another.example/1',source='Other')
        self.assertEqual(a,b)
    def test_duplicate_url(self):
        a=self.add();b=self.add(title='Help Desk')
        self.assertEqual(a,b)
    def test_queue_is_idempotent(self):
        a=self.add();self.store.queue(a);self.store.queue(a)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM applications').fetchone()[0],1)
    def test_ineligible_not_queued(self):
        a=self.add(remote=False)
        with self.assertRaises(ValueError): self.store.queue(a)
    def test_worker_claim_exclusive(self):
        a=self.add();b=self.add(title='Help Desk',url='https://example.com/2');self.store.queue(a);self.store.queue(b)
        self.assertEqual(self.store.claim(),a)
        second=Store(self.root)
        try: self.assertIsNone(second.claim())
        finally: second.close()
    def test_pilot_blocks_second_submission(self):
        a=self.add();b=self.add(title='Help Desk',url='https://example.com/2');self.store.queue(a);self.store.queue(b)
        self.store.transition(a,'submitted',receipt={'confirmation':'TEST ONLY'})
        self.assertIsNone(self.store.claim())
    def test_pilot_requires_receipt(self):
        a=self.add();self.store.queue(a)
        with self.assertRaises(ValueError): self.store.validate_pilot(a)
    def test_pilot_unlock_after_verified_receipt(self):
        a=self.add();self.store.queue(a);self.store.transition(a,'submitted',receipt={'confirmation':'TEST ONLY'})
        self.store.validate_pilot(a)
        self.assertTrue(self.store.get('pilot_validated'))
    def test_crash_after_intent_never_retries(self):
        a=self.add();self.store.queue(a)
        self.store.transition(a,'submitting','submit_intent')
        self.assertIsNone(self.store.claim())
        self.assertEqual(self.store.db.execute('SELECT status FROM applications').fetchone()[0],'unknown')
    def test_crash_before_intent_recovers(self):
        a=self.add();self.store.queue(a)
        self.store.db.execute("UPDATE applications SET status='working',lease_until=0");self.store.db.commit()
        self.assertEqual(self.store.claim(),a)
    def test_missing_policy_needs_human(self):
        with self.assertRaises(NeedsHuman): policy_for(vacancy(),{'adapters':[]})
    def test_worker_pauses_without_permission(self):
        a=self.add();self.store.queue(a)
        result=run_one(self.store,config(),submit=True)
        self.assertEqual(result['status'],'needs_human')
    def test_policy_tied_to_exact_content(self):
        from datetime import date
        a={'job_url':vacancy()['url'],'form_url':vacancy()['url'],'reviewed_job_sha256':'wrong',
           'policy':{'automation_permitted':True,'evidence_url':'https://example.com/terms','permission_quote':'fixture','reviewed_on':date.today().isoformat()}}
        with self.assertRaises(NeedsHuman): policy_for(vacancy(),{'adapters':[a]})
    def test_cv_does_not_promote_skills(self):
        lines=select(self.person,vacancy(description='Advanced Python Kubernetes Fluent English'))
        content=' '.join(t for _,t in lines)
        self.assertNotIn('Kubernetes',content)
        self.assertIn('básicos',content)
        self.assertIn('B1',content)
    def test_pdf_single_page_both_languages_and_docx_text(self):
        from pypdf import PdfReader
        from docx import Document
        for lang in ('pt','en'):
            pdf,docx,manifest=generate(self.person,vacancy(language=lang),self.root/lang)
            reader=PdfReader(pdf)
            self.assertEqual(len(reader.pages),1)
            self.assertIn('Candidato Exemplo',reader.pages[0].extract_text())
            text=' '.join(p.text for p in Document(docx).paragraphs)
            self.assertIn('B1',text)
            self.assertNotIn('Microsoft certified',text)
    def test_cleanup_preserves_receipts(self):
        import os
        old=self.root/'data'/'artifacts'/'old';old.mkdir(parents=True)
        (old/'cv.pdf').write_bytes(b'test');os.utime(old,(0,0))
        evidence=self.root/'data'/'evidence';evidence.mkdir();(evidence/'1.png').write_bytes(b'test')
        cleanup(self.root)
        self.assertFalse(old.exists());self.assertTrue((evidence/'1.png').exists())
    def test_dashboard_escapes_external_html(self):
        self.add(title='Suporte <script>alert(1)</script>')
        page=render(self.store)
        self.assertNotIn('<script>',page);self.assertIn('&lt;script&gt;',page)
    def test_dpapi_roundtrip_and_ciphertext(self):
        original=b'{"cookies": "SECRET"}'
        encrypted=protect(original)
        self.assertNotIn(b'SECRET',encrypted)
        self.assertEqual(protect(encrypted,decrypt=True),original)
    def test_state_saved_encrypted(self):
        path=self.root/'data'/'auth'/'test.dpapi'
        save_state(path,{'cookies':[]});self.assertEqual(load_state(path),{'cookies':[]})
    def test_cached_api_avoids_network(self):
        from job_agent.sources import fetch
        self.store.db.execute('INSERT INTO cache VALUES(?,?,?,NULL)',('https://example.com/api','{"jobs":[]}',time.time()+300));self.store.db.commit()
        with patch('job_agent.sources.urlopen') as call:
            self.assertEqual(fetch(self.store,'https://example.com/api'),{'jobs':[]});call.assert_not_called()
    def test_429_durable_cooldown(self):
        from urllib.error import HTTPError
        from job_agent.sources import fetch
        with patch('job_agent.sources.urlopen',side_effect=HTTPError('url',429,'limited',{'Retry-After':'7200'},None)) as call:
            with self.assertRaises(RuntimeError): fetch(self.store,'https://example.com/api')
            with self.assertRaises(RuntimeError): fetch(self.store,'https://example.com/api')
            self.assertEqual(call.call_count,1)
        self.assertGreater(self.store.db.execute('SELECT next_fetch FROM cache').fetchone()[0],time.time()+7000)

class BrowserTests(unittest.TestCase):
    def test_real_browser_form_fill_and_required_validation(self):
        try: from playwright.sync_api import sync_playwright
        except ImportError: self.skipTest('Playwright ainda não instalado')
        from job_agent.worker import fill
        with sync_playwright() as p:
            if not Path(p.chromium.executable_path).exists(): self.skipTest('Chromium ainda não instalado')
            browser=p.chromium.launch(headless=True)
            page=browser.new_page()
            page.set_content('<form><input id="name" required><input id="email" type="email" required><input id="cv" type="file" required><input id="unknown" required></form>')
            with tempfile.TemporaryDirectory() as folder:
                pdf,_,_=generate(profile(),vacancy(),Path(folder))
                adapter={'fields':[{'selector':'#name','profile_key':'name'},{'selector':'#email','profile_key':'email'}],'resume_selector':'#cv'}
                with self.assertRaises(NeedsHuman): fill(page,adapter,profile(),pdf)
                page.locator('#unknown').fill('resposta fornecida no teste')
                fill(page,adapter,profile(),pdf)
                self.assertEqual(page.locator('#name').input_value(),profile()['name'])
            browser.close()

if __name__=='__main__': unittest.main()

