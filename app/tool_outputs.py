from app.site_config import SITE, LOGO
"""Aggregate acquisition review downloads from the same filtered result as the page."""
from html import escape
from io import BytesIO
import re
from zipfile import ZipFile, ZIP_DEFLATED

from lxml import etree as xml
from PIL import Image, ImageDraw, ImageFont, PngImagePlugin
from reportlab.lib.colors import HexColor, white
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

from app.bench_pdf import FONT_PATH
from app.register_export import SHEET, workbook

TITLE = 'Acquisition tool usage'
STATUS = 'Development review only. No approval or submission.'
COLUMNS = (
    ('attempts', 'Attempts'), ('parents', 'Parents'), ('successful', 'Successful'),
    ('partial', 'Partial'), ('failed', 'Failed'), ('pending', 'In progress'),
    ('assisted', 'Assisted'), ('known_bytes', 'Recorded bytes'), ('unknown', 'Missing sizes'),
)
VIEWS = (('tools', 'Acquisition tool'), ('types', 'Extraction type'), ('trends', 'Start period'))
NOTES = (
    'Each view groups the same attempts by local start date. Repeated outputs count again. Use the overall row for totals.',
    'Parents are distinct submitted items. Assisted counts parents with any external laboratory assistance. A parent can occur in several rows.',
    'Recorded bytes sum known sizes for successful and partial attempts only. Missing sizes count those attempts without a measurement.',
    'Unknown means no size was recorded for those outcomes. Zero means a recorded zero. Device capacity and data processed are separate.',
)


def _counts(row):
    result = []
    for key, _ in COLUMNS:
        value = row[key]
        if key == 'known_bytes' and value is None:
            result.append('Unknown')
        elif type(value) is int and value >= 0:
            result.append(value)
        else:
            raise ValueError('Check aggregate values before exporting.')
    return result


def _groups(report):
    yield 'Overall', [('All selected attempts', *_counts(report['totals']))]
    for key, label in VIEWS:
        yield label, [(row['name'], *_counts(row)) for row in report[key]]


def _selection(report):
    return 'Filters · ' + (report.get('selection') or 'All')


def xlsx(report, span):
    """One filterable table. Large integers stay decimal strings to preserve every digit."""
    intro = [TITLE, span.label + '   /   lab time', _selection(report), STATUS, *NOTES,
             'Values longer than 15 digits are stored as exact text. Filtering rows leaves the overall counts unchanged.']
    headings = ['View', 'Group', *(label for _, label in COLUMNS)]
    lines = [[v] + [''] * (len(headings) - 1) for v in intro] + [headings]
    header = len(lines)
    for label, rows in _groups(report):
        if not rows:
            lines.append([label, 'No matching attempts'] + [''] * len(COLUMNS))
        for row in rows:
            lines.append([label, *row])

    def literal(v):
        return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]',
                      lambda m: f'[U+{ord(m[0]):04X}]', str(v))

    # The existing workbook writer emits inline strings with literal Excel escapes.
    with ZipFile(BytesIO(workbook('Acquisition review', [[literal(v) for v in r] for r in lines]))) as z:
        parts = {name: z.read(name) for name in z.namelist()}
    path = 'xl/worksheets/sheet1.xml'
    sheet = xml.fromstring(parts[path])
    tag = '{' + SHEET + '}'
    pane = sheet.find('.//{*}pane')
    pane.attrib.update({'xSplit': '2', 'ySplit': str(header), 'topLeftCell': f'C{header + 1}'})
    sheet.find('{*}autoFilter').set('ref', f'A{header}:K{len(lines)}')
    for col, width in zip(sheet.find('{*}cols'), (23, 37, 13, 13, 15, 12, 12, 15, 13, 32, 18), strict=True):
        col.set('width', str(width))
    merges = xml.SubElement(sheet, tag + 'mergeCells', count=str(len(intro)))
    for n, row in enumerate(sheet.find('{*}sheetData'), 1):
        if n < header:
            xml.SubElement(merges, tag + 'mergeCell', ref=f'A{n}:K{n}')
            height = min(400, 20 * (1 + sum(1 + len(s) // 135 for s in str(lines[n-1][0]).splitlines())))
            row.attrib.update({'ht': str(height if n == 3 else 25), 'customHeight': '1'})
        for i, cell in enumerate(row):
            value = lines[n-1][i]
            if n == header:
                cell.set('s', '1')
            if i >= 2 and type(value) is int and value < 10**15:
                cell.remove(cell.find(tag + 'is'))
                cell.attrib.update({'t': 'n', 's': '3'})
                xml.SubElement(cell, tag + 'v').text = str(value)
    props = xml.Element(tag + 'sheetPr')
    xml.SubElement(props, tag + 'pageSetUpPr', fitToPage='1')
    sheet.insert(0, props)
    xml.SubElement(sheet, tag + 'pageSetup', orientation='landscape', fitToWidth='1', fitToHeight='0')
    parts[path] = xml.tostring(sheet, encoding='utf-8', xml_declaration=True)
    out = BytesIO()
    with ZipFile(out, 'w', ZIP_DEFLATED) as z:
        for name, data in parts.items():
            z.writestr(name, data)
    return out.getvalue()


def pdf(report, span):
    out = BytesIO()
    doc = SimpleDocTemplate(out, pagesize=landscape(letter), author=SITE['name'],
                            title=TITLE, leftMargin=30, rightMargin=30, topMargin=82, bottomMargin=44)
    ink, accent = HexColor('#143349'), HexColor('#006962')
    cell = ParagraphStyle('data', fontName='Bench', textColor=ink, fontSize=8, leading=10)
    quantity = ParagraphStyle('value', parent=cell, alignment=TA_RIGHT)
    head = ParagraphStyle('header', parent=cell, fontName='BenchBold', textColor=white)
    note = ParagraphStyle('note', parent=cell, fontSize=9, leading=12, spaceAfter=3)
    glyphs = pdfmetrics.getFont('Bench').face.charToGlyph
    unsupported = False

    def label(text):
        nonlocal unsupported
        text = ' '.join(text.split())
        safe = ''.join(c if glyphs.get(ord(c)) else f'[U+{ord(c):04X}] ' for c in text)
        unsupported |= safe != text
        return escape(safe)

    def frame(canvas, layout):
        canvas.setFillColor(accent)
        canvas.setFont('BenchBold', 9)
        canvas.drawString(36, 575, SITE['name'].upper()+'    /    STATISTICS')
        canvas.setFillColor(ink)
        canvas.setFont('BenchBold', 18)
        canvas.drawString(36, 548, TITLE)
        canvas.setFont('Bench', 10)
        canvas.drawRightString(756, 548, span.label + '   /   lab time')
        canvas.setFillColor(accent)
        canvas.setFont('BenchBold', 8)
        canvas.drawString(36, 24, STATUS)
        canvas.drawRightString(756, 24, f'Page {layout.page}')

    story = [Paragraph(label(_selection(report)), note), *(Paragraph(s, note) for s in NOTES)]
    for title, rows in _groups(report):
        headings = [title, *(name for _, name in COLUMNS)]
        cells = [[Paragraph(text, head) for text in headings]]
        for name, *counts in rows:
            cells.append([Paragraph(label(name), cell), *(Paragraph(str(n), quantity) for n in counts)])
        if not rows:
            cells.append(['No matching attempts'] + [''] * len(COLUMNS))
        table = Table(cells, colWidths=[167, 53, 47, 64, 43, 43, 54, 52, 138, 59],
                      repeatRows=1, splitInRow=1, hAlign='LEFT', spaceBefore=11)
        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), accent if title == 'Overall' else ink),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [HexColor('#EDF5F6'), white]),
            ('FONTNAME', (0, 1), (-1, -1), 'Bench'),
            ('FONTSIZE', (0, 1), (-1, -1), 8),
            ('LINEBELOW', (0, 1), (-1, -1), .3, HexColor('#BDD3D7')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LEFTPADDING', (0, 0), (-1, -1), 4), ('RIGHTPADDING', (0, 0), (-1, -1), 4),
            ('TOPPADDING', (0, 0), (-1, -1), 5), ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
        ]))
        story.append(table)
    if unsupported:
        story.insert(0, Paragraph('Unsupported characters appear as [U+code]. See Excel for the original labels.', note))
    doc.build(story, onFirstPage=frame, onLaterPages=frame)
    return out.getvalue()


def png(report, span):
    """Only the standard period label and four outcome totals reach the chart."""
    totals = report['totals']
    outcomes = [(title, totals[key]) for key, title in COLUMNS[2:6]]
    total = totals['attempts']
    if (any(type(n) is not int or n < 0 for n in [total, *(n for _, n in outcomes)])
            or sum(n for _, n in outcomes) != total):
        raise ValueError('Check the acquisition result totals.')
    im = Image.new('RGB', (1440, 820), 'white')
    draw = ImageDraw.Draw(im)
    ink, teal, muted = '#143349', '#006962', '#455C68'

    def text(x, y, s, size, color=ink, bold=False, right=False):
        font = ImageFont.truetype(str(FONT_PATH / ('VeraBd.ttf' if bold else 'Vera.ttf')), size)
        draw.text((x, y), s, font=font, fill=color, anchor='rm' if right else 'lm')

    draw.rectangle((0, 0, 1440, 205), fill=ink)
    text(70, 48, SITE['name'].upper()+'    /    STATISTICS', 20, '#94E4DA', True)
    text(68, 115, 'Acquisition outcomes', 47, 'white', True)
    text(70, 171, f'{span.label}   /   Attempt start in lab time', 24, 'white')
    text(70, 268, 'Result', 23, muted, True)
    text(345, 268, f'Share of {total:,} selected attempts' if total else 'No matching attempts', 23, muted, True)
    text(1366, 268, 'Count', 23, muted, True, True)
    for i, (title, n) in enumerate(outcomes):
        y = 348 + i * 100
        text(70, y, title, 29, ink, True)
        draw.rectangle((345, y-17, 1015, y+17), fill='#E2EAEE')
        if n:
            draw.rectangle((345, y-17, 345 + round(670*n/total), y+17), fill=teal)
        text(1155, y, f'{100*n/total:.1f}%' if total else '—', 26, muted, right=True)
        text(1366, y, f'{n:,}', 28, ink, True, True)
    draw.line((70, 722, 1370, 722), fill='#B0C4CC', width=2)
    text(70, 766, 'See the review table for filters and recorded sizes.', 20, muted)
    text(1366, 766, 'Development review only', 20, teal, True, True)
    info = PngImagePlugin.PngInfo()
    info.add_text('Title', 'Acquisition outcomes')
    info.add_itxt('Description', f'{span.label}, local start dates. {total} selected attempts. ' +
                  '. '.join(f'{title} {n}' for title, n in outcomes) + '.')
    buf = BytesIO()
    im.save(buf, 'PNG', pnginfo=info)
    return buf.getvalue()
