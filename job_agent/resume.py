"""Fact selection and curated translations only; zero LLM calls."""
import hashlib
import json
import shutil
import time
from pathlib import Path
from xml.sax.saxutils import escape
from .core import assess

def select(person, job):
    lang = job.get('language','pt')
    if lang not in ('pt','en'): raise ValueError('Idioma não suportado')
    matched = assess(job,person)['skills']
    skills = sorted(person['skills'], key=lambda s:s['id'] not in matched)[:8]
    labels = {'pt':['RESUMO PROFISSIONAL','COMPETÊNCIAS','EXPERIÊNCIA PROFISSIONAL','FORMAÇÃO','CURSOS','IDIOMAS'],
              'en':['PROFESSIONAL SUMMARY','SKILLS','PROFESSIONAL EXPERIENCE','EDUCATION','COURSES','LANGUAGES']}[lang]
    # Job title is explicitly an objective, never an asserted prior role.
    lines = [('name',person['name']),('contact',person['location']+' | '+person['email']+' | '+person['phone']),
             ('contact',person['linkedin']),('objective',('Objetivo: ' if lang=='pt' else 'Target role: ')+job['title'][:150]),
             ('heading',labels[0]),('text',person['summary'][lang]),('heading',labels[1]),
             ('text','; '.join(s[lang] for s in skills)),('heading',labels[2])]
    for exp in person['experience']:
        lines.append(('role',exp['role'][lang]+' | '+exp['company']+' | '+exp['dates']))
        for bullet in sorted(exp['bullets'],key=lambda b:-len(set(b['tags']) & set(matched))):
            lines.append(('bullet',bullet[lang]))
    for key,label in zip(('education','courses','languages'),labels[3:]):
        lines.extend([('heading',label),('text',person[key][lang])])
    return lines

def generate(person, job, directory):
    from docx import Document
    from docx.shared import Pt, Cm
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.pagesizes import A4
    from pypdf import PdfReader
    directory = Path(directory)
    directory.mkdir(parents=True,exist_ok=True)
    lines = select(person,job)
    pdf, docx = directory/'curriculo.pdf', directory/'curriculo.docx'
    # Both formats have identical single-column plain-text content.
    for base in (10,9.5,9):
        story = []
        for kind,text in lines:
            size = 16 if kind=='name' else (base+0.5 if kind in ('heading','role') else base)
            style = ParagraphStyle(kind,fontName='Helvetica-Bold' if kind in ('name','heading','role') else 'Helvetica',fontSize=size,leading=size*1.18,spaceAfter=3 if kind!='heading' else 4,spaceBefore=5 if kind=='heading' else 0)
            story.append(Paragraph(escape(('- ' if kind=='bullet' else '')+text),style))
        SimpleDocTemplate(str(pdf),pagesize=A4,rightMargin=35,leftMargin=35,topMargin=30,bottomMargin=30).build(story)
        if len(PdfReader(pdf).pages)==1: break
    else:
        pdf.unlink(missing_ok=True)
        raise ValueError('Conteúdo não cabe em uma página; revisão necessária')
    document = Document()
    sec = document.sections[0]
    sec.page_width,sec.page_height = Cm(21),Cm(29.7)
    sec.top_margin=sec.bottom_margin=Cm(1.0)
    sec.left_margin=sec.right_margin=Cm(1.23)
    normal = document.styles['Normal']
    normal.font.name='Arial'
    normal.font.size=Pt(base)
    normal.paragraph_format.space_after=Pt(3)
    normal.paragraph_format.line_spacing=1.0
    for kind,text in lines:
        paragraph = document.add_paragraph()
        paragraph.paragraph_format.keep_with_next = kind in ('heading','role')
        run = paragraph.add_run(('- ' if kind=='bullet' else '')+text)
        run.bold = kind in ('name','heading','role')
        if kind=='name': run.font.size=Pt(16)
        if kind=='heading': paragraph.paragraph_format.space_before=Pt(5)
    document.save(docx)
    manifest = {'language':job.get('language','pt'),'profile_sha256':hashlib.sha256(json.dumps(person,sort_keys=True).encode()).hexdigest(),
                'job_url':job['url'],'pdf_pages':1,'files':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (pdf,docx)},
                'selected_skills':assess(job,person)['skills'],'created':time.time()}
    (directory/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
    return pdf,docx,manifest

def cleanup(root, hours=24):
    folder = Path(root)/'data'/'artifacts'
    if not folder.exists(): return
    for child in folder.iterdir():
        if child.is_dir() and not child.is_symlink() and child.stat().st_mtime < time.time()-hours*3600:
            shutil.rmtree(child)

