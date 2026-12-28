from app.site_config import SITE, LOGO
"""Generate PDF and DOCX from a single ordered list of reviewed content."""
import re
from pathlib import Path
from datetime import datetime
from io import BytesIO
from functools import lru_cache
from app.report_equipment import equipment
from html import escape
from lxml import html
from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.shared import Pt, Inches, RGBColor
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from PIL import Image as Picture, ImageOps
from reportlab.platypus import (Flowable, Paragraph, Table, TableStyle, PageBreak, Spacer, Image, KeepTogether, KeepInFrame)
from reportlab.platypus.tableofcontents import TableOfContents
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from app.fer_pdf import _Document, _styles, _paragraph
from app.publication_fonts import register, ARIAL
from app.fer_markup import clean_html
from app.fer_composition import plain_text

ROOT=Path(__file__).parent
PROCESS='<p>Describe the actual collection, examination and verification steps for this exercise.</p>'
def custom_methods(d):
    value=d.get('methods','')
    return bool(plain_text(value)) and value not in (PROCESS,clean_html(PROCESS))


DISCLAIMER='Training copy. Findings are limited to the material and scope described in this report.'
HASH_REFERENCE='The acquisitions folder of the report package contains a copy of the hash report.'
CLEAN_PACKAGE_NOTICE=('The hash report referenced above belongs to the original package. '
                      'This sanitized copy excludes supplemental files.')
TRUTH='Prepared for a fictional training exercise.'
CLOSING='Review all findings with the examiner.\n\n'+TRUTH
INTRO='The following findings relate to the items described in this report.'
LAB=SITE['name']

def figure_caption(number, text):
    # Keep the saved note intact and number figures in report order.
    description = re.sub(r'^\s*Figure\s+\d+\s*[.:–—-]\s+(?=\S)', '', text, count=1, flags=re.I)
    return f"Figure {number}. {description}".rstrip()


def png(blob,logo=False,alpha=False):
    with Picture.open(BytesIO(blob)) as im:
        im=ImageOps.exif_transpose(im).convert('RGBA' if alpha else 'RGB')
        im.thumbnail((900,900) if logo else (1900,1900))
        im.info.clear()
        buf=BytesIO();im.save(buf,format='PNG')
        return buf.getvalue(),im.width,im.height

@lru_cache(maxsize=1)
def logo():return png(LOGO.read_bytes(),True)

@lru_cache(maxsize=1)
def fer_logo():
    return png(LOGO.read_bytes(),logo=True,alpha=True)

def calendar_day(value):
    return datetime.strptime(value,'%Y-%m-%d').strftime('%m/%d/%Y') if value else 'Not recorded'

def exam_dates(items):
    exams=[e for it in items for e in it.get('examinations',[])]
    started=calendar_day(min((e['start'] for e in exams),default=None))
    finished='Not recorded'
    if any(e['outcome']=='In progress' for e in exams):
        finished='Pending'
    elif exams and all(it.get('examinations') for it in items) and all(e['end'] for e in exams):
        finished=calendar_day(max(e['end'] for e in exams))
    return started,finished

def fer_fields(d):
    facts=d['facts']
    items=facts['items']
    started,finished=exam_dates(items)
    def common(values):
        unique=set(values)
        return unique.pop() if len(unique)==1 else 'See item inventory'
    authority=common(it['facts'].get('Authority') or 'Not recorded' for it in items)
    issued=common(calendar_day(d['items'][it['id']].get('authority_date')) for it in items)
    return [
        ['Requesting Agency',facts['agency'],'Exam Requested By',facts.get('requested') or 'Not recorded'],
        ['Agency Case Number',facts['incident'],'Examiner',d['author']['name']],
        ['Search Authority',authority,'Date of Search Authority',issued],
        ['Date Started',started,'Date Completed',finished]
    ]

def cover_details(rows):
    label=ParagraphStyle('Field',fontName='ReportSans-Bold',fontSize=8.7,leading=11,textColor=colors.HexColor('#20394e'))
    value=ParagraphStyle('Value',fontName='ReportSans',fontSize=9.6,leading=12)
    t=Table([[_paragraph(v or 'Not recorded',value if col%2 else label) for col,v in enumerate(row)] for row in rows],
            colWidths=[101,177,111,121],minRowHeights=[21]*4)
    t.setStyle(TableStyle([
        ('BACKGROUND',(0,0),(0,-1),colors.HexColor('#edf2f6')),
        ('BACKGROUND',(2,0),(2,-1),colors.HexColor('#edf2f6')),
        ('GRID',(0,0),(-1,-1),.4,colors.HexColor('#ccd6df')),
        ('VALIGN',(0,0),(-1,-1),'MIDDLE'),
        ('TOPPADDING',(0,0),(-1,-1),3),('BOTTOMPADDING',(0,0),(-1,-1),3),
        ('LEFTPADDING',(0,0),(-1,-1),5),('RIGHTPADDING',(0,0),(-1,-1),4)]))
    return t

def compact_process(lines):
    style=ParagraphStyle('Procedure',fontName='ReportSans',fontSize=9,leading=10.5)
    t=Table([[Paragraph(line,style)] for line in lines],colWidths=[510],splitInRow=1)
    t.setStyle(TableStyle([
        ('ROWBACKGROUNDS',(0,0),(-1,-1),[colors.white,colors.HexColor('#eef3f7')]),
        ('LINEABOVE',(0,0),(-1,0),.4,colors.HexColor('#cddae3')),
        ('LINEBELOW',(0,-1),(-1,-1),.4,colors.HexColor('#cddae3')),
        ('TOPPADDING',(0,0),(-1,-1),3),('BOTTOMPADDING',(0,0),(-1,-1),3)]))
    return t

def inventory_groups(photos,fer):
    page,attachments=[],[]
    for i,p in enumerate(photos):
        on_page=p.get('inventory',i==0) if fer else i==0
        (page if on_page else attachments).append(p)
    if len(page)>4:raise ValueError('Inventory exceeds four photos')
    return page,attachments

class InventoryGallery(Flowable):
    """Use the actual frame left below this item's table, with no empty slots."""
    def __init__(self,photos):
        super().__init__()
        self.photos=photos

    def wrap(self,availWidth,availHeight):
        if availHeight<100:return availWidth,100
        self.width=availWidth
        count=len(self.photos)
        cols=1 if count==1 else 2
        # Two wide shots may be materially larger one above the other.
        if count==2 and all(photo and photo[1]>photo[2] for photo,_ in self.photos):
            if all((availHeight/2-36)*photo[1]/photo[2]>availWidth/2 for photo,_ in self.photos):
                cols=1
        rows=(count+cols-1)//cols
        cell=availWidth/cols
        caption_style=ParagraphStyle('Label',fontName='ReportSans',fontSize=9,leading=11,
                                     alignment=1,textColor=colors.HexColor('#253d51'))
        data=[]
        commands=[('ALIGN',(0,0),(-1,-1),'CENTER'),('VALIGN',(0,0),(-1,-1),'MIDDLE'),
                  ('LEFTPADDING',(0,0),(-1,-1),5),('RIGHTPADDING',(0,0),(-1,-1),5),
                  ('TOPPADDING',(0,0),(-1,-1),2),('BOTTOMPADDING',(0,0),(-1,-1),2)]
        for i in range(0,count,cols):
            group=self.photos[i:i+cols]
            captions=[_paragraph(c,caption_style) for _,c in group]
            span=len(group)<cols
            cap_height=max(c.wrap((availWidth if span else cell)-10,availHeight)[1] for c in captions)
            maxh=max(54,(availHeight-14)/rows-cap_height-13)
            images=[]
            for photo,_ in group:
                if photo is None:
                    images.append(redaction_box(cell-12))
                    continue
                blob,w,h=photo
                scale=min((cell-10)/w,maxh/h)
                images.append(Image(BytesIO(blob),w*scale,h*scale))
            if span:
                for r in (len(data),len(data)+1):commands.append(('SPAN',(0,r),(1,r)))
                images.append('');captions.append('')
            commands.extend([('TOPPADDING',(0,len(data)),(-1,len(data)),10),
                             ('VALIGN',(0,len(data)+1),(-1,len(data)+1),'TOP')])
            data.extend([images,captions])
        grid=Table(data,colWidths=[cell]*cols,style=TableStyle(commands))
        self.grid=KeepInFrame(availWidth,availHeight-1,[grid],mode='shrink',hAlign='CENTER')
        _,self.height=self.grid.wrapOn(self.canv,availWidth,availHeight-1)
        return availWidth,self.height

    def draw(self):
        self.grid.drawOn(self.canv,(self.width-self.grid.width)/2,0)

def redaction_box(width,height=48):
    # Text and vector geometry only. No source image or thumbnail is embedded.
    box=Table([['REDACTED']],colWidths=[width],rowHeights=[height],hAlign='CENTER')
    box.setStyle(TableStyle([
        ('BACKGROUND',(0,0),(-1,-1),colors.HexColor('#EDF1F4')),
        ('BOX',(0,0),(-1,-1),1,colors.HexColor('#536779')),
        ('FONT',(0,0),(-1,-1),'ReportSans-Bold',13),
        ('TEXTCOLOR',(0,0),(-1,-1),colors.HexColor('#22384B')),
        ('ALIGN',(0,0),(-1,-1),'CENTER'),('VALIGN',(0,0),(-1,-1),'MIDDLE')]))
    return box


def word_redaction(p):
    shade=OxmlElement('w:shd')
    shade.set(qn('w:fill'),'EDF1F4')
    p._p.get_or_add_pPr().append(shade)
    p.paragraph_format.line_spacing=Pt(36)
    run=p.add_run('REDACTED')
    run.bold=True
    run.font.size=Pt(13)
    run.font.color.rgb=RGBColor.from_string('22384B')


def word_gallery(doc,photos):
    cols=1 if len(photos)==1 else 2
    rows=(len(photos)+cols-1)//cols
    grid=doc.add_table(rows=rows,cols=cols)
    grid.autofit=False
    for i,(photo,caption) in enumerate(photos):
        row=grid.rows[i//cols]
        row._tr.get_or_add_trPr().append(OxmlElement('w:cantSplit'))
        cell=row.cells[i%cols]
        if len(photos)==3 and i==2:cell=cell.merge(row.cells[1])
        p=cell.paragraphs[0]
        p.alignment=1
        p.paragraph_format.space_after=Pt(3)
        if photo is not None:
            blob,w,h=photo
            scale=min((500/cols-16)/w,(288/rows)/h)
            p.add_run().add_picture(BytesIO(blob),width=Pt(w*scale),height=Pt(h*scale))
            p.add_run().add_break()
        else:
            word_redaction(p)
            p=cell.add_paragraph()
            p.alignment=1
        p.add_run(caption).font.size=Pt(9)

def package_size(size):
    if size<1000:return f'{size} B'
    for unit in ('kB','MB','GB','TB','PB'):
        size/=1000
        if size<1000 or unit=='PB':return f'{size:.1f} {unit}'


def content(d,kind,media,clean):
    facts=d['facts'];fer=kind=='FER'
    parts=[]
    def add(k,*v):parts.append((k,*v))
    def section(t):add('h',t)
    def body(t):
        if t:add('p',str(t))
    def rich(t):
        if not t or not plain_text(t):return
        root=html.fragment_fromstring(clean_html(t),create_parent='div')
        def walk(el):
            if el.text and el.text.strip():body(el.text)
            for i,x in enumerate(el):
                if x.tag=='table':
                    rows=[[c.text_content() for c in tr.xpath('./th|./td')] for tr in x.xpath('.//tr')]
                    rows=[r for r in rows if r]
                    if rows:add('table',rows)
                elif x.tag in ('ul','ol'):walk(x)
                elif x.tag in ('h2','h3'):add('sub',x.text_content())
                else:
                    pre=(str(i+1)+'. ' if el.tag=='ol' else '• ') if x.tag=='li' else ''
                    add('rich',pre,x)
                if x.tail and x.tail.strip():body(x.tail)
        walk(root)
    count=0
    def illustration(p):
        nonlocal count
        count+=1
        caption=figure_caption(count, p['caption'])
        if clean and (p['omit'] or p['classification']!='ordinary'):
            return None,'[Image removed from sanitized report] '+caption
        return png(media[p['id']]),caption
    def figure(p,small=False,width=100):
        data,caption=illustration(p)
        if data is None:add('redaction',caption,width)
        else:add('image',data,caption,small,width)
    def figures(images,paired_default):
        i=0
        def width(index):
            default=50 if paired_default and index<len(images)-len(images)%2 else 100
            return images[index].get('width',default)
        while i<len(images):
            if width(i)==50 and i+1<len(images) and width(i+1)==50:
                add('pair',[illustration(p) for p in images[i:i+2]])
                i+=2
            else:
                figure(images[i],width=width(i))
                i+=1
    section('Case Summary' if fer else 'Processing Summary')
    rich(d['summary'])
    if fer and d.get('lab_intro'):rich(d['lab_intro'])
    if fer and custom_methods(d) and d.get('confirmed'):rich(d['methods'])
    if fer:
        for label,key in [('Examiner Curriculum Vitae','cv'),('Glossary of Terms','glossary')]:
            section(label)
            if clean:body('Supplemental files are excluded from this copy.')
            elif d.get(key):add('link',d[key],d['author']['name']+' — CV.pdf' if key=='cv' else 'Glossary - Forensic Reports.pdf')
            else:body('File unavailable. Review the case package.')
        section('Laboratory Disclaimer');body(DISCLAIMER)
    else:
        section('Processing methods')
        if d.get('confirmed'):rich(d['methods'])
        else:body('Pending examiner confirmation.')
    section('Evidence Submitted')
    add('table',[['Item','Description','Finding' if fer else 'Requested service']]+[
        [it['number'],it['description'],d['items'][it['id']]['designation'] if fer else it['facts'].get('Service')] for it in facts['items']])
    extras=[]
    for i,it in enumerate(facts['items']):
        add('page')
        if i==0:section('Evidence Inventory, Inspection and Analysis' if fer else 'Intake and Inspection')
        add('item','Item #'+it['number']+' · '+it['description'][:90])
        row=d['items'][it['id']]
        pairs=[[k,str(v)] for k,v in {**it['facts'],**row['extras']}.items() if v]
        if fer and row.get('authority_date'):
            pairs.insert(0,['Date of Search Authority',calendar_day(row['authority_date'])])
        overflow=[x for n,x in enumerate(pairs) if n>=28 or len(x[1])>80]
        if overflow:extras.append((it,overflow))
        add('inventory',[x for x in pairs[:28] if x not in overflow])
        page,attached=inventory_groups(row['photos'],fer)
        if overflow or attached:body('Additional details or photographs appear in Attachments and Included Files.')
        if page:
            if fer:add('gallery',[illustration(p) for p in page])
            else:figure(page[0],True)
    add('page')
    section('Hardware and Software Used')
    rows=equipment(d)
    for group in ('hardware','software'):
        add('sub',group.title())
        hw=group=='hardware'
        headers=['Tool','Model / serial / firmware','Version'] if hw else ['Software','Version']
        values=[[r['name'],r['details'],r['version']] if hw else [r['name'],r['version']]
                for r in rows if r['kind']==group]
        if values:add('table',[headers]+values)
        elif not d.get('hardware' if hw else 'signatures'):body('No '+group+' information recorded.')
        body(d.get('hardware' if hw else 'signatures',''))
    section('Device Acquisition')
    attempts=[a for a in facts['attempts'] if d['attempts'][a['id']]['include']]
    if attempts:add('table',[['Item','Tool','Type','Result','Started / completed']]+[[a['number'],a['tool'],a['type'],a['result'],a['started']+' / '+(a['completed'] or '—')] for a in attempts])
    else:body('No acquisition attempts selected.')
    section('Acquisition and Verification' if fer else 'Processing and Verification')
    for a in attempts:
        add('sub','Item #'+a['number']+' · '+a['tool']+' · '+a['started'])
        for event in a['events']:body(event)
        body(d['attempts'][a['id']]['narrative'])
    if clean and any(HASH_REFERENCE in (d['attempts'][a['id']]['narrative'] or '') for a in attempts):
        body(CLEAN_PACKAGE_NOTICE)
    section('Findings & Analysis' if fer else 'Processing Notes')
    # Empty caret slots carry no report content. Pair adjacent half-width
    # uploads only within one item, never across prose or a note boundary.
    blocks=[b for b in d['blocks'] if b['kind']!='text' or plain_text(b['html']) or any(tag in b['html'] for tag in ('<table','<ol','<ul'))]
    i=0
    while i<len(blocks):
        b=blocks[i];i+=1
        if b['kind']=='text':
            rich(b['html'])
            continue
        num=next(it['number'] for it in facts['items'] if it['id']==b['eid'])
        if fer and b['kind']=='note':add('begin-note')
        heading='Item #'+num
        if 'note' in b:
            heading+=' · Bench note revision '+str(b['revision'])
            if fer and 'selection' in b:
                heading+=' · Selected content'
        add('sub',heading)
        body(b.get('text'))
        photos=b['images']
        if b['kind']=='image' and i<len(blocks) and photos[0].get('width')==50:
            other=blocks[i]
            if other['kind']=='image' and other['eid']==b['eid'] and other['images'][0].get('width')==50:
                photos=photos+other['images'];i+=1
        figures(photos,b['kind']=='note')
        if fer and b['kind']=='note':add('end-note')
    section('Conclusions and Limitations' if fer else 'Outcome and Limitations')
    if fer:body(INTRO)
    rich(d['conclusions'])
    if d['limitations']:add('sub','Limitations');rich(d['limitations'])
    section('Attachments and Included Files');rich(d['references'])
    for it,rows in extras:
        add('sub','Item #'+it['number']);add('table',rows)
    for item in d['items'].values():
        for p in inventory_groups(item['photos'],fer)[1]:figure(p)
    if not clean and d.get('files'):
        add('package',[['Package inventory','Size','Selected audience']]+[
            [(d['author']['name']+' — CV.pdf' if x['path']==d.get('cv') else x['path']),
             package_size(x['size']),x['audience']] for x in d['files']])
    elif clean:body('Supplemental files are excluded from this copy.')
    section('Final Disclaimer')
    if fer:add('closing',' '.join(CLOSING.split('\n\n')[:-1]),TRUTH)
    else:body(CLOSING)
    section('Examiner Signature')
    au=d['author']
    add('signature','\n'.join(filter(None,['__________________________________',au['name'],au.get('signature_identification'),au['department']])))
    return parts

def field(p,instruction):
    x=OxmlElement('w:fldSimple');x.set(qn('w:instr'),instruction);p._p.append(x)

def inline(node,p,clean,styles=()):
    tag=node.tag
    if tag in ('b','strong','i','em','u'):styles=styles+(tag,)
    if tag=='br':p.add_run().add_break();return '<br/>'
    def text(value):
        if not value:return ''
        run=p.add_run(value)
        run.bold=bool(set(styles)&{'b','strong'});run.italic=bool(set(styles)&{'i','em'});run.underline='u' in styles
        return escape(value)
    out=text(node.text)
    for child in node:out+=inline(child,p,clean,styles)+text(child.tail)
    if tag in ('b','strong','i','em','u'):
        t={'strong':'b','em':'i'}.get(tag,tag)
        out=f'<{t}>'+out+f'</{t}>'
    if tag=='a' and node.get('href') and not clean:
        url=node.get('href')
        out='<link color="blue" href="'+escape(url,quote=True)+'">'+out+'</link>'
        p.add_run(' ('+url+')')
    return out

def generate(d,kind,media,variant,draft):
    register()
    fer=kind=='FER'
    clean=variant=='sanitized'
    title='Forensic Examination Report' if kind=='FER' else 'Digital Evidence Processing Report'
    pics=[p for b in d['blocks'] for p in b.get('images',[])]+[p for x in d['items'].values() for p in x['photos']]
    warning=''
    if any(p['classification']=='csam' for p in pics):
        warning='SANITIZED REPORT\nCSAM IMAGERY REMOVED' if clean else 'WARNING\nTHIS DOCUMENT CONTAINS CSAM'
    elif clean and any(p['omit'] or p['classification']!='ordinary' for p in pics):warning='SANITIZED REPORT\nDESIGNATED IMAGERY REMOVED'
    s=_styles();body=s['ReportBody'];small=s['ReportSmall']
    if fer:
        for name in ('ReportHeading','ReportSubheading'):
            s[name].spaceBefore=9
            s[name].spaceAfter=5
    doc=Document()
    for style in doc.styles:
        if hasattr(style,'font'):style.font.name='Arial'
    doc.styles['Normal'].font.size=Pt(10)
    sec=doc.sections[0];sec.page_width=Inches(8.5);sec.page_height=Inches(11)
    sec.left_margin=sec.right_margin=sec.top_margin=sec.bottom_margin=Inches(.72)
    footer=sec.footer.paragraphs[0]
    footer.add_run('Examiner working copy  ·  Page ');field(footer,'PAGE')
    story=[]
    def table(rows,widths=None,compact=False):
        n=max(map(len,rows));widths=widths or [510/n]*n
        rows=[[str(v if v not in ('',None) else '—') for v in row]+['']*(n-len(row)) for row in rows]
        t=Table([[_paragraph(v,small) for v in row] for row in rows],colWidths=widths,repeatRows=0 if compact else 1,splitInRow=1)
        t.setStyle(TableStyle([('GRID',(0,0),(-1,-1),.35,colors.lightgrey),('VALIGN',(0,0),(-1,-1),'TOP'),
            ('BACKGROUND',(0,0),(0,-1) if compact else (-1,0),colors.HexColor('#edf2f6')),
            ('TOPPADDING',(0,0),(-1,-1),2),('BOTTOMPADDING',(0,0),(-1,-1),2)]))
        story.append(t)
        tw=doc.add_table(rows=0,cols=n);tw.style='Table Grid'
        if rows[0][0]=='Package inventory':
            tw.autofit=False
            for col,width in zip(tw.columns,widths):col.width=Pt(width)
        for row in rows:
            for cell,value,width in zip(tw.add_row().cells,row,widths):
                cell.width=Pt(width);p=cell.paragraphs[0];p.paragraph_format.space_after=Pt(0);p.add_run(value).font.size=Pt(8)
    cover=doc.add_table(rows=1,cols=1).cell(0,0)
    sh=OxmlElement('w:shd');sh.set(qn('w:fill'),'000000');cover._tc.get_or_add_tcPr().append(sh)
    for i,line in enumerate([LAB,title]):
        p=cover.add_paragraph() if i else cover.paragraphs[0];p.alignment=1
        run=p.add_run(line);run.bold=True;run.font.size=Pt((23 if i else 13) if fer else (13 if i else 16));run.font.color.rgb=RGBColor(255,255,255)
    header=Table([[_paragraph(LAB,s['ReportTitle'])],[_paragraph(title,s['ReportSubtitle'])]],colWidths=[510])
    header.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,-1),colors.black),('TOPPADDING',(0,0),(-1,0),12),('BOTTOMPADDING',(0,-1),(-1,-1),12)]))
    if fer:
        lab_style=ParagraphStyle('Lab',parent=s['ReportTitle'],fontSize=13,leading=16,textColor=colors.HexColor('#e2ebf2'))
        title_style=ParagraphStyle('FERTitle',parent=s['ReportTitle'],fontSize=24,leading=29)
        header=Table([[_paragraph(LAB,lab_style)],[_paragraph(title,title_style)]],colWidths=[510])
        header.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,-1),colors.black),
            ('TOPPADDING',(0,0),(-1,0),14),('BOTTOMPADDING',(0,0),(-1,0),1),
            ('TOPPADDING',(0,1),(-1,1),2),('BOTTOMPADDING',(0,1),(-1,1),15)]))
    story.extend([header,Spacer(1,18 if fer else 14)])
    f=d['facts'];a=d['author']
    if fer:
        rows=fer_fields(d)
        table(rows,[101,177,111,121],True)
        story[-1]=cover_details(rows)
        img,w,h=fer_logo();scale=222/max(w,h)
        story.extend([Spacer(1,65),Image(BytesIO(img),w*scale,h*scale,mask='auto')])
    else:
        times=sorted([a for a in f['attempts'] if d['attempts'][a['id']]['include']],key=lambda x:datetime.strptime(x['started'],'%m/%d/%Y %H:%M '+SITE['timezone_label']))
        table([['First attempt',times[0]['started'] if times else '', 'Last completion',max((a['completed'] for a in times if a['completed']),key=lambda t:datetime.strptime(t,'%m/%d/%Y %H:%M '+SITE['timezone_label']),default='')],['Case',f['case_name'],'Incident',f['incident']],['Agency',f['agency'],'AOJ / FPR',' / '.join(filter(None,[f.get('aoj'),f.get('fpr')]))],
            ['Requested by',f.get('requested'),'Examiner',a['name']],['Authority',', '.join(dict.fromkeys(x['facts'].get('Authority') or '—' for x in f['items'])),'Report date',d.get('date')]],
            [78,177,85,170],True)
        img,w,h=logo();scale=205/max(w,h)
        story.extend([Spacer(1,26),Image(BytesIO(img),w*scale,h*scale)])
    p=doc.add_paragraph();p.alignment=1;p.add_run().add_picture(BytesIO(img),width=Pt(w*scale))
    if warning:
        color='00743C' if clean else 'B10010'
        story.append(_paragraph(warning,ParagraphStyle('Warn',fontName='ReportSans-Bold',fontSize=16,leading=20,alignment=1,textColor=colors.HexColor('#'+color))))
        p=doc.add_paragraph();p.alignment=1;run=p.add_run(warning);run.bold=True;run.font.size=Pt(16);run.font.color.rgb=RGBColor.from_string(color)
    lines='\n'.join(filter(None,[a.get(k) for k in ('name','credentials','department','affiliation','address','city_state_zip')]))
    if fer:
        prepared=', '.join(' '.join(v.split()) for v in (a['name'],a.get('credentials')) if v and v.strip())
        lines='Prepared by: '+prepared+'\n'+LAB+'\n'+SITE['parent_agency']
    cover_block=KeepInFrame(510,548 if fer else 536,story,mode='shrink')
    story=[cover_block,PageBreak(),_paragraph('Table of Contents',s['ReportHeading'])]
    sec.different_first_page_header_footer=True
    if fer:sec.first_page_footer.paragraphs[0].alignment=1
    sec.first_page_footer.paragraphs[0].add_run(lines).font.size=Pt(10 if fer else 9)
    doc.add_page_break();doc.add_paragraph('Table of Contents')
    field(doc.add_paragraph(),r'TOC \o "1-2" \h \z \u')
    settings=OxmlElement('w:updateFields');settings.set(qn('w:val'),'true');doc.settings.element.append(settings)
    toc=TableOfContents();toc.levelStyles=[body,small];story.extend([toc,PageBreak()]);doc.add_page_break()
    note_start=None
    for i,(op,*args) in enumerate(content(d,kind,media,clean)):
        x=args[0] if args else ''
        if op=='page':story.append(PageBreak());doc.add_page_break()
        elif op in ('h','item','sub'):
            p=_paragraph(x,s['ReportHeading' if op=='h' else 'ReportSubheading'])
            if op!='sub':p._toc_level=int(op=='item');p._bookmark='chapter'+str(i)
            story.append(p);doc.add_heading(x,{'h':1,'item':2,'sub':3}[op])
        elif op=='process':
            lines_pdf=[]
            for _,prefix,node in x:
                p=doc.add_paragraph(prefix)
                p.paragraph_format.space_after=Pt(3)
                p.paragraph_format.line_spacing=1
                lines_pdf.append(escape(prefix)+inline(node,p,clean))
            story.append(compact_process(lines_pdf))
        elif op=='begin-note':
            note_start=len(story)
            if story and isinstance(story[-1],Paragraph) and story[-1].getPlainText()=='Findings & Analysis':
                note_start-=1
        elif op=='end-note':
            # An oversized note may span pages. Figure units remain atomic.
            story[note_start:]=[KeepTogether(story[note_start:])]
            note_start=None
        elif op=='closing':
            italics=ParagraphStyle('Final',parent=body,fontName='ReportSans-Italic')
            for line in args:
                story.append(_paragraph(line,italics))
                p=doc.add_paragraph()
                p.add_run(line).italic=True
            closing_start=len(story)-3
        elif op=='signature' and fer:
            p=doc.add_paragraph(x)
            p.paragraph_format.space_before=Pt(56)
            p.paragraph_format.keep_together=True
            story.extend([Spacer(1,56),_paragraph(x,body)])
            story[closing_start:]=[KeepTogether(story[closing_start:])]
        elif op=='rich':
            p=doc.add_paragraph(x)
            story.append(Paragraph(escape(x)+inline(args[1],p,clean),body))
        elif op=='package':table(x,[342,64,104])
        elif op=='table':table(x)
        elif op=='inventory':
            if x:
                table(x,[155,355],True)
                story[-1]=KeepInFrame(510,380,[story[-1]],mode='shrink')
        elif op=='gallery':
            story.append(InventoryGallery(x))
            word_gallery(doc,x)
        elif op=='pair':
            # Two pictures share a baseline for captions even with unlike aspect ratios.
            rows=[[],[]]
            # Only retained image dimensions are used. An entirely redacted
            # pair never loads the original bytes or preserves their geometry.
            height=max([48]+[min(235*pic[2]/pic[1],330) for pic,_ in x if pic is not None])
            pair=doc.add_table(rows=2,cols=2);pair.autofit=False
            for row in pair.rows:
                row._tr.get_or_add_trPr().append(OxmlElement('w:cantSplit'))
            for col,(data,caption) in enumerate(x):
                pic=pair.cell(0,col).paragraphs[0];pic.alignment=1
                pic.paragraph_format.keep_with_next=True
                if data is not None:
                    img,w,h=data;scale=min(235/w,330/h)
                    rows[0].append(Image(BytesIO(img),w*scale,h*scale))
                    pic.add_run().add_picture(BytesIO(img),width=Pt(w*scale),height=Pt(h*scale))
                else:
                    rows[0].append(redaction_box(234,height))
                    cell=pair.cell(0,col)
                    cell.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
                    shade=OxmlElement('w:shd')
                    shade.set(qn('w:fill'),'EDF1F4')
                    cell._tc.get_or_add_tcPr().append(shade)
                    word_redaction(pic)
                rows[1].append(_paragraph(caption,small))
                pair.cell(1,col).paragraphs[0].add_run(caption).font.size=Pt(9)
            if not any(rows[0]):pair._tbl.remove(pair.rows[0]._tr)
            pair_table=Table(rows if any(rows[0]) else rows[1:],colWidths=[252,252],splitByRow=0)
            pair_table.setStyle(TableStyle([('VALIGN',(0,0),(-1,0),'MIDDLE'),('VALIGN',(0,1),(-1,1),'TOP')]))
            story.append(pair_table)
        elif op=='redaction':
            story.append(KeepTogether([redaction_box(470*args[1]/100),Spacer(1,5),_paragraph(x,small)]))
            p=doc.add_paragraph()
            p.alignment=1
            p.paragraph_format.keep_with_next=True
            word_redaction(p)
            doc.add_paragraph(x)
        elif op=='image':
            img,w,h=x;scale=min(470*args[3]/100/w,(140 if args[2] else 330)/h)
            unit=[Image(BytesIO(img),w*scale,h*scale),_paragraph(args[1],small)]
            if note_start is None:story.append(KeepTogether(unit))
            else:story.append(Table([[unit]],colWidths=[510],splitByRow=0))
            p=doc.add_paragraph();p.alignment=1;p.paragraph_format.keep_with_next=True
            p.add_run().add_picture(BytesIO(img),width=Pt(w*scale),height=Pt(h*scale));doc.add_paragraph(args[1])
        elif op=='link':
            story.append(Paragraph('<link href="file:'+escape(x,quote=True)+'" color="blue">'+escape(args[1])+'</link>',body))
            p=doc.add_paragraph();link=OxmlElement('w:hyperlink')
            link.set(qn('r:id'),p.part.relate_to(x,RT.HYPERLINK,is_external=True))
            link.append(p.add_run(args[1])._r);p._p.append(link)
        else:
            para=_paragraph(x,body)
            story.append(KeepTogether([para]) if op=='signature' else para)
            p=doc.add_paragraph(x);p.paragraph_format.keep_together=op=='signature'
    buf=BytesIO();pdf=_Document(buf,title=title)
    pdf.center_author=fer
    pdf.author_block=lines
    pdf.notice=('DRAFT · Examiner preview' if draft else kind)+' · '+variant
    pdf.multiBuild(story)
    word=BytesIO()
    if kind=='FER':doc.save(word)
    return buf.getvalue(),word.getvalue() or None

