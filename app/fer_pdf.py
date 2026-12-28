from app.site_config import SITE, LOGO
"""Unsigned FER PDF composition from explicit, reviewed report data.

The caller supplies snapshots, never live source objects. Restricted images are
excluded before PDF composition so their bytes cannot survive in a derivative.
"""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, PageTemplate, Frame, Paragraph,
                                Spacer, Table, TableStyle, Image, PageBreak,
                                KeepTogether, KeepInFrame)
from reportlab.platypus.tableofcontents import TableOfContents

_FONT_DIR = Path('/usr/share/fonts/truetype/liberation')


def _fonts():
    from app.publication_fonts import register
    register()
    
class _Document(BaseDocTemplate):
    def __init__(self, stream, **kwargs):
        super().__init__(stream, pagesize=(612, 792), leftMargin=51,
                         rightMargin=51, topMargin=48, bottomMargin=48, **kwargs)
        frame = Frame(self.leftMargin, self.bottomMargin, self.width, self.height,
                      leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
        self.addPageTemplates(PageTemplate(id='body', frames=[frame], onPage=self._footer))

    def _footer(self, canvas, doc):
        if doc.page == 1 and hasattr(doc,'author_block'):
            style=_styles()['ReportSmall']
            if getattr(doc,'center_author',False):
                style=ParagraphStyle('Prepared',parent=style,alignment=TA_CENTER,fontSize=10,leading=15,
                                     textColor=colors.HexColor('#152d42'))
            text=_paragraph(doc.author_block,style)
            box=KeepInFrame(510,105,[text],mode='shrink')
            box.wrapOn(canvas,510,105)
            if getattr(doc,'center_author',False):
                canvas.saveState()
                canvas.setStrokeColor(colors.HexColor('#c5d2dc'))
                canvas.line(110,79+box.height,502,79+box.height)
                canvas.restoreState()
            box.drawOn(canvas,51,63)
            canvas.setFont('ReportSans',8)
            canvas.drawString(51,30,doc.notice)
        if doc.page > 1:
            canvas.setFont('ReportSans', 8)
            canvas.drawString(51, 30, getattr(doc,'notice','DRAFT · Not an authorized release copy'))
            canvas.drawRightString(561, 30, f'Page {doc.page}')

    def afterFlowable(self, flowable):
        if isinstance(flowable, Paragraph) and hasattr(flowable, '_toc_level'):
            self.notify('TOCEntry', (flowable._toc_level, flowable.getPlainText(),
                                     self.page, flowable._bookmark))
            self.canv.bookmarkPage(flowable._bookmark)


def _styles():
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name='ReportTitle', fontName='ReportSans-Bold',
                              fontSize=18, leading=23, alignment=TA_CENTER, textColor=colors.white))
    styles.add(ParagraphStyle(name='ReportSubtitle', fontName='ReportSans-Bold',
                              fontSize=13, leading=18, alignment=TA_CENTER, textColor=colors.white))
    styles.add(ParagraphStyle(name='ReportBody', fontName='ReportSans', fontSize=10,
                              leading=14, spaceAfter=7))
    styles.add(ParagraphStyle(name='ReportHeading', fontName='ReportSans-Bold',
                              fontSize=12, leading=16, spaceBefore=13, spaceAfter=8,
                              keepWithNext=True, textColor=colors.HexColor('#12314d')))
    styles.add(ParagraphStyle(name='ReportSubheading', parent=styles['ReportHeading'],
                              fontSize=10, leading=14))
    styles.add(ParagraphStyle(name='ReportSmall', parent=styles['ReportBody'],
                              fontSize=8, leading=11))
    return styles


def _paragraph(value, style):
    return Paragraph(escape(str(value or '')).replace('\n', '<br/>'), style)


def make_pdf(data, *, sanitized=False):
    """Return PDF bytes. ``images`` entries have bytes, caption and classification.

    This routine does not itself authorize distribution or decide whether a
    designation is accurate. A caller must review the sanitized derivative.
    """
    _fonts()
    s = _styles()
    buffer = BytesIO()
    story = []
    title = data.get('report_type', 'Forensic Examination Report')
    if title not in ('Forensic Examination Report', 'Digital Evidence Processing Report'):
        raise ValueError('Unknown report type')
    header = Table([[_paragraph(SITE['name'], s['ReportTitle'])],
                    [_paragraph(title, s['ReportSubtitle'])]], colWidths=[510])
    header.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), colors.black),
                                ('TOPPADDING', (0, 0), (-1, 0), 12),
                                ('BOTTOMPADDING', (0, -1), (-1, -1), 12)]))
    story += [header, Spacer(1, 24)]
    logo = data.get('logo')
    if logo:
        import PIL.Image
        with PIL.Image.open(BytesIO(logo)) as original:
            width, height = original.size
        image = Image(BytesIO(logo), width=2.85*inch, height=2.85*inch*height/width)
        image.hAlign = 'CENTER'
        story += [image, Spacer(1, 18)]
    classified = any(i.get('classification') == 'csam' for i in data.get('images', []))
    if classified:
        warning = ('SANITIZED REPORT<br/>CSAM IMAGERY REMOVED' if sanitized else
                   'WARNING<br/>THIS DOCUMENT CONTAINS CSAM')
        style = ParagraphStyle('warning', parent=s['ReportHeading'], fontSize=16,
                               leading=22, alignment=TA_CENTER,
                               textColor=colors.green if sanitized else colors.red)
        story += [Paragraph(warning, style), Spacer(1, 12)]
    facts = [('Case', data.get('case_name')), ('Agency case number', data.get('incident')),
             ('Requesting agency', data.get('agency')), ('Agency reference', data.get('aoj'))]
    cells = [[_paragraph(facts[i][0], s['ReportSmall']),
              _paragraph(facts[i][1] or 'Not recorded', s['ReportSmall']),
              _paragraph(facts[i+1][0], s['ReportSmall']),
              _paragraph(facts[i+1][1] or 'Not recorded', s['ReportSmall'])]
             for i in (0, 2)]
    table = Table(cells, colWidths=[76, 178, 96, 160], hAlign='LEFT')
    table.setStyle(TableStyle([('GRID', (0, 0), (-1, -1), .35, colors.HexColor('#b7c0c8')),
                               ('VALIGN', (0, 0), (-1, -1), 'TOP')]))
    story += [table, Spacer(1, 300 if not logo else 115)]
    examiner = data.get('examiner') or {}
    for key in ('name', 'credentials', 'department', 'affiliation', 'address', 'city_state_zip'):
        value = examiner.get(key)
        if value: story.append(_paragraph(value, s['ReportBody']))
    story.append(PageBreak())
    story.append(_paragraph('TABLE OF CONTENTS', s['ReportHeading']))
    toc = TableOfContents()
    toc.levelStyles = [s['ReportBody'], s['ReportSmall']]
    story += [toc, PageBreak()]
    order = ('Case Summary', 'Examiner Curriculum Vitae', 'Glossary of Terms',
             'Laboratory Disclaimer', 'Forensic Lab Examination Process',
             'Evidence Submitted', 'Evidence Inventory, Inspection and Analysis',
             'Hardware and Software Used', 'Device Acquisition', 'Analysis Overview',
             'Findings & Analysis', 'Conclusions and Limitations',
             'Attachments and Included Files', 'Final Disclaimer', 'Examiner Signature')
    for index, heading in enumerate(order):
        p = _paragraph(heading, s['ReportHeading'])
        p._toc_level = 0
        p._bookmark = f'section-{index}'
        story.append(p)
        section = (data.get('sections') or {}).get(heading, '')
        if section: story.append(_paragraph(section, s['ReportBody']))
        if heading == 'Evidence Submitted':
            entries = data.get('items', [])
            if entries:
                rows = [[_paragraph(x, s['ReportSmall']) for x in ('Item', 'Description', 'Finding')]]
                for item in entries:
                    rows.append([_paragraph(item.get('number'), s['ReportSmall']),
                                 _paragraph(item.get('description'), s['ReportSmall']),
                                 _paragraph(item.get('designation') or 'Not designated', s['ReportSmall'])])
                evidence_table = Table(rows, colWidths=[55, 320, 135], repeatRows=1)
                evidence_table.setStyle(TableStyle([('GRID', (0, 0), (-1, -1), .3, colors.grey),
                                                    ('VALIGN', (0, 0), (-1, -1), 'TOP')]))
                story.append(evidence_table)
        if heading == 'Evidence Inventory, Inspection and Analysis':
            for item in data.get('items', []):
                story.append(_paragraph(f"Item #{item.get('number')} · {item.get('description')}", s['ReportSubheading']))
                details = [(key, value) for key, value in (item.get('inventory') or {}).items() if value is not None and value != '']
                if details:
                    rows = [[_paragraph(k, s['ReportSmall']), _paragraph(v, s['ReportSmall'])] for k, v in details]
                    grid = Table(rows, colWidths=[150, 360], hAlign='LEFT')
                    grid.setStyle(TableStyle([('LINEBELOW', (0, 0), (-1, -1), .25, colors.lightgrey),
                                              ('VALIGN', (0, 0), (-1, -1), 'TOP')]))
                    story.append(grid)
        if heading == 'Device Acquisition':
            attempts = data.get('acquisitions', [])
            if attempts:
                rows = [[_paragraph(x, s['ReportSmall']) for x in ('Item', 'Tool', 'Type', 'Result')]]
                rows += [[_paragraph(entry.get(key), s['ReportSmall']) for key in
                          ('number', 'tool', 'type', 'result')] for entry in attempts if entry.get('include', True)]
                if len(rows) > 1:
                    grid = Table(rows, colWidths=[45, 165, 155, 145], repeatRows=1)
                    grid.setStyle(TableStyle([('GRID', (0, 0), (-1, -1), .3, colors.grey),
                                              ('VALIGN', (0, 0), (-1, -1), 'TOP')]))
                    story.append(grid)
        if heading == 'Findings & Analysis':
            for item in data.get('images', []):
                content = item['content']
                if sha256(content).hexdigest() != item['sha256']:
                    raise ValueError('Report image integrity mismatch')
                if sanitized and item.get('classification') in ('csam', 'sensitive'):
                    story.append(_paragraph('[Designated image removed from sanitized report]', s['ReportSmall']))
                else:
                    import PIL.Image
                    with PIL.Image.open(BytesIO(content)) as original:
                        width, height = original.size
                    scale = min(460/width, 300/height)
                    story.append(KeepTogether([Image(BytesIO(content), width=width*scale,
                                                       height=height*scale),
                                               _paragraph(item.get('caption'), s['ReportSmall'])]))
    _Document(buffer, title=title).multiBuild(story)
    return buffer.getvalue()
