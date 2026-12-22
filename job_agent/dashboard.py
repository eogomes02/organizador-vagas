"""Read-only loopback dashboard: no account secrets, no unauthenticated mutations."""
import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from .core import Store

STYLE='''body{margin:0;background:#101722;color:#e6edf5;font:15px system-ui}main{max-width:1250px;margin:36px auto;padding:0 24px}h1{margin-bottom:6px}small,.muted{color:#a4b3c7}.cards{display:flex;gap:14px;flex-wrap:wrap;margin:24px 0}.card{background:#1a2636;border:1px solid #304158;border-radius:12px;padding:20px;min-width:140px}.card strong{font-size:30px;display:block;color:#73d9c5}table{border-collapse:collapse;width:100%;background:#162232}th,td{text-align:left;padding:12px;border-bottom:1px solid #304158;vertical-align:top}a{color:#82bfff}code{background:#26364a;padding:2px 5px}input{width:95%;padding:12px;margin:12px 0;background:#1a2636;color:white;border:1px solid #53627a;border-radius:6px}summary{cursor:pointer}.badge{color:#9ce1c7}.warn{color:#ffcf85}pre{white-space:pre-wrap;overflow-wrap:anywhere}'''

def render(store):
    esc=lambda x:html.escape(str(x),quote=True)
    counts=dict(store.db.execute('SELECT status,count(*) FROM applications GROUP BY status').fetchall())
    total=store.db.execute('SELECT count(*) FROM jobs').fetchone()[0]
    eligible=store.db.execute('SELECT count(*) FROM jobs WHERE eligible=1').fetchone()[0]
    cards=''.join(f'<div class="card"><strong>{v}</strong>{k}</div>' for k,v in [('Vagas',total),('Elegíveis',eligible),('Enviadas',counts.get('submitted',0)),('Precisam de você',counts.get('needs_human',0)),('Envio incerto',counts.get('unknown',0))])
    rows=[]
    for r in store.db.execute('SELECT j.*,a.status,a.error,a.receipt FROM jobs j LEFT JOIN applications a ON a.job_id=j.id ORDER BY j.eligible DESC,j.score DESC,j.id DESC LIMIT 500'):
        job=json.loads(r['content'])
        reasons='; '.join(json.loads(r['reasons']))
        source=esc(job.get('source','Importada'))
        status=r['status'] or ('elegível' if r['eligible'] else 'filtrada')
        receipt=json.loads(r['receipt']) if r['receipt'] else None
        proof=f'<pre>{esc(receipt["confirmation"])}</pre>' if receipt else ''
        rows.append(f'''<tr><td>{r['id']}</td><td><a target="_blank" rel="noopener noreferrer" href="{esc(job['url'])}">{esc(r['title'])}</a><br><small>{esc(r['company'])} · Fonte: {source}</small><details><summary>Descrição e motivos</summary><p>{esc(job['description'])}</p><p class="warn">{esc(reasons)}</p>{proof}</details></td><td>{r['score']}</td><td>{esc(status)}<br><small>{esc(r['error'] or '')}</small></td></tr>''')
    last=store.get('last_search',{})
    pilot='Validado — limite diário ativo' if store.get('pilot_validated',False) else 'Piloto — no máximo um envio antes da validação'
    return f'''<!doctype html><html lang="pt-BR"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>AI_JOB_AGENT</title><style>{STYLE}</style><main><h1>AI_JOB_AGENT</h1><div class="muted">Busca remota • Currículos factuais • Execução local • Zero chamadas de IA</div>{cards}<p class="badge">{pilot}</p><p>Atualize a página para acompanhar. Painel somente leitura, acessível apenas neste computador.</p><details><summary>Última busca e comandos</summary><pre>{esc(json.dumps(last,ensure_ascii=False,indent=2))}</pre><p><code>.\agent.ps1 search</code> pesquisar · <code>.\agent.ps1 prepare ID</code> currículo · <code>.\agent.ps1 queue ID</code> fila · <code>.\agent.ps1 work</code> prévia · <code>.\agent.ps1 work --submit</code> enviar quando permitido.</p></details><table><thead><tr><th>ID</th><th>Vaga / empresa</th><th>Nota</th><th>Status</th></tr></thead><tbody>{''.join(rows)}</tbody></table></main></html>'''

def serve(root,port=8765):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get('Host') not in (f'127.0.0.1:{port}',f'localhost:{port}'):
                self.send_error(403);return
            if self.path!='/': self.send_error(404);return
            store=Store(root)
            try: content=render(store).encode()
            finally: store.close()
            self.send_response(200)
            self.send_header('Content-Type','text/html; charset=utf-8')
            self.send_header('Content-Length',str(len(content)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Frame-Options','DENY')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(content)
        def log_message(self,*args): pass
    print(f'Painel: http://127.0.0.1:{port}',flush=True)
    ThreadingHTTPServer(('127.0.0.1',port),Handler).serve_forever()

