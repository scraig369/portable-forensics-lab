from app.site_config import SITE, LOGO
"""Aggregate-only completed-unit review. No record or database access."""
from decimal import Decimal
from html import escape
from io import BytesIO
import re
from zipfile import ZipFile, ZIP_DEFLATED

from lxml import etree as xml
from reportlab.lib.colors import HexColor, white
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Table, TableStyle

from app.register_export import SHEET, workbook

TITLE = 'Completed examinations and grant review'
STATUS = 'Development review only. No grant approval or submission.'
HEADERS = ('Current mapping', 'Cases', 'Parent items', 'Units', 'Unlock events',
           'Items unlocked', 'Advanced pairs', 'Assisted items')
CATEGORIES = ('Grant category', *HEADERS[1:])
KEYS = ('cases', 'parents', 'units', 'unlock_events', 'successful_devices', 'advanced', 'assisted')
NOTES = (
    'An explicit item classification replaces the case-type mapping, including when the item has no categories. Only active categories count.',
    'Current active categories can overlap. Use the combined row for the distinct union. Never add category rows.',
    'Outside the union counts each measure independently. A case appears there only if none of its completed units were mapped.',
    'Cases, parent items and units follow first completion. Unlock events and advanced actions use event dates. Assisted items use acquisition start dates. Activity can occur without a new completion.',
    'Current classifications can change prior results. Confirm eligibility and historical submissions separately.',
)


def _period(span):
    start, end = span.start, span.end
    if start and start[:4] == end[:4] and int(start[5:]) in (1, 4, 7, 10) and int(end[5:]) == int(start[5:]) + 2:
        return f'Q{int(end[5:]) // 3} {start[:4]}   /   {span.label}   /   lab time'
    return span.label + '   /   lab time'


def _metrics(t):
    known = t['unlock_success'] + t['unlock_failed']
    rate = f"{100 * t['unlock_success'] / known:.1f}%" if known else 'Rate unavailable'
    size = Decimal(t['capacity_gb']) if t['capacity_gb'] is not None else 'Unknown'
    return [
        ('Completed units', t['units'], 'First qualifying completion across recorded history.'),
        ('Distinct parent items', t['parents'], 'Submitted items with at least one new unit.'),
        ('Distinct cases', t['cases'], 'Cases with at least one new unit.'),
        ('Completed sessions', t['sessions'], 'Completed outcome with an end time in the period.'),
        ('Repeat sessions', t['repeats'], 'Later completions excluded from units.'),
        ('Sessions requiring review', t['unresolved'], 'Unresolved timing or attribution. No unit credit.'),
        ('Examined drives', t['drives'], 'Drive components only. A chassis adds no unit.'),
        ('Computers with examined drives', t['computers'], 'Distinct desktop or laptop parent items.'),
        ('Known drive capacity (GB)', size, 'Examined components only. 1 TB = 1,024 GB.'),
        ('Drives missing capacity', t['unknown_capacity'], 'Excluded from the capacity total.'),
        ('Completed physical SIM units', t['sim'], 'Submitted SIMs and examined components.'),
        ('Completed memory card units', t['cards'], 'Submitted cards and examined components.'),
        ('Legacy physical SIM additions', t['supplement'], 'One per completed phone or tablet with a physical SIM.'),
        ('Legacy SIM-inclusive units', t['legacy'], 'Replaces embedded SIM completions with additions.'),
        ('Unlock events', t['unlock_events'], 'All recorded unlock events in the period.'),
        ('Successful attempts', t['unlock_success'], 'Numerator for the unlock success rate.'),
        ('Unsuccessful attempts', t['unlock_failed'], 'Included in the denominator.'),
        ('Other or unknown outcomes', t['unlock_unknown'], 'Excluded from the denominator.'),
        ('Known unlock outcomes', known, 'Successful plus unsuccessful attempts.'),
        ('Unlock success rate', rate, f"{t['unlock_success']} successful / {known} known outcomes."),
        ('Items unlocked', t['successful_devices'], 'Distinct parent items with at least one success.'),
        ('Advanced pairs', t['advanced'], 'Distinct parent items paired with a performed technique.'),
        ('Assisted items', t['assisted'], 'Distinct parent items with external laboratory assistance.'),
    ]


def _mappings(report):
    def counts(row):
        return tuple(row[k] for k in KEYS)
    totals, combined = counts(report['totals']), counts(report['combined'])
    outside = tuple(a - b for a, b in zip(totals, combined))
    if min(outside) < 0:
        raise ValueError('Combined counts exceed the laboratory totals.')
    return [('All active mappings combined', *combined), ('Outside all active mappings', *outside),
            ('Laboratory total', *totals),
            *((g['name'], *counts(g)) for g in report['grants'])]


def pdf(report, span):
    """Letter portrait, with repeated category headers and explicit date bases."""
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter, title=TITLE, author=SITE['name'],
                            leftMargin=30, rightMargin=30, topMargin=101, bottomMargin=51)
    navy, teal, line = map(HexColor, ('#163449', '#006B66', '#CCDDE1'))
    regular = ParagraphStyle('unit', fontName='Bench', fontSize=8.4, leading=11, textColor=navy)
    header = ParagraphStyle('head', parent=regular, fontName='BenchBold', textColor=white, fontSize=8)
    number = ParagraphStyle('value', parent=regular, alignment=TA_RIGHT, fontName='BenchBold')
    note = ParagraphStyle('note', parent=regular, fontSize=9, leading=12, spaceAfter=6)
    glyphs = pdfmetrics.getFont('Bench').face.charToGlyph

    def frame(canvas, layout):
        canvas.setFillColor(teal)
        canvas.setFont('BenchBold', 9)
        canvas.drawString(36, 751, SITE['name'].upper()+'    /    STATISTICS')
        canvas.setFillColor(navy)
        canvas.setFont('BenchBold', 18)
        canvas.drawString(36, 722, TITLE)
        canvas.setFont('Bench', 10)
        canvas.drawString(36, 701, _period(span))
        canvas.setStrokeColor(line)
        canvas.line(36, 44, 576, 44)
        canvas.setFillColor(teal)
        canvas.setFont('BenchBold', 8)
        canvas.drawString(36, 28, STATUS)
        canvas.drawRightString(576, 28, f'Page {layout.page}')

    def table(head, rows, widths):
        cells = [[Paragraph(escape(title), header) for title in head]]
        for row in rows:
            cells.append([Paragraph(escape(str(v)), number if i and (len(head) > 3 or i == 1) else regular)
                          for i, v in enumerate(row)])
        t = Table(cells, colWidths=widths, repeatRows=1, hAlign='LEFT')
        t.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), navy),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [white, HexColor('#F0F6F7')]),
            ('LINEBELOW', (0, 0), (-1, 0), 1.5, teal),
            ('LINEBELOW', (0, 1), (-1, -1), .25, line),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 5), ('RIGHTPADDING', (0, 0), (-1, -1), 5),
        ]))
        return t

    story = [table(('Measure', 'Value', 'Counting basis'), _metrics(report['totals']), [166, 100, 274]),
             PageBreak(), *(Paragraph(s, note) for s in NOTES)]
    rows = _mappings(report)
    replaced = False
    for i in range(3, len(rows)):
        label, *counts = rows[i]
        literal = ' '.join(label.split())
        printable = ''.join(c if glyphs.get(ord(c)) else f'[U+{ord(c):04X}] ' for c in literal)
        replaced |= printable != literal
        rows[i] = (printable, *counts)
    if replaced:
        story.append(Paragraph('Unsupported characters appear as [U+code]. Excel retains the original category names.', note))
    if not report['grants']:
        story.append(Paragraph('No active grant categories.', note))
    widths = [169, 43, 48, 42, 57, 61, 60, 60]
    story.append(table(HEADERS, rows[:3], widths))
    if report['grants']:
        categories = table(CATEGORIES, rows[3:], widths)
        categories.spaceBefore = 12
        story.append(categories)
    doc.build(story, onFirstPage=frame, onLaterPages=frame)
    return buf.getvalue()


def xlsx(report, span):
    """Reuse the self-contained register package and its literal inline text cells."""
    lines, merged, headings, numeric, tall = [], [], [], {}, set()

    def add(row, merge='', heading=False):
        n = len(lines) + 1
        if merge:
            merged.append(f'{merge}{n}:H{n}')
        if heading:
            headings.append(n)
        if heading or merge == 'A':
            tall.add(n)
        for col, value in enumerate(row):
            if type(value) is int or isinstance(value, Decimal) and len(value.as_tuple().digits) <= 15:
                numeric[n, col] = str(value)
        # XML 1.0 cannot encode certain controls, even in a text node.
        values = [re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]',
                         lambda m: f'[U+{ord(m[0]):04X}]', str(v)) for v in row]
        lines.append(values + [''] * (8 - len(row)))

    add((TITLE,), 'A', True)
    add((_period(span),), 'A')
    add((STATUS,), 'A')
    add(('Measure', 'Value', 'Counting basis'), 'C', True)
    for row in _metrics(report['totals']):
        add(row, 'C')
    for text in NOTES:
        add((text,), 'A')
    if not report['grants']:
        add(('No active grant categories.',), 'A')
    add(HEADERS, heading=True)
    rows = _mappings(report)
    for row in rows[:3]:
        add(row)
    if report['grants']:
        add(CATEGORIES, heading=True)
    for row in rows[3:]:
        add(row)

    with ZipFile(BytesIO(workbook('Unit review', lines))) as z:
        parts = {name: z.read(name) for name in z.namelist()}
    path = 'xl/worksheets/sheet1.xml'
    sheet = xml.fromstring(parts[path])
    auto = sheet.find('{*}autoFilter')
    if report['grants']:
        auto.set('ref', f'A{headings[-1]}:H{len(lines)}')
    else:
        sheet.remove(auto)
    pane = sheet.find('.//{*}pane')
    del pane.attrib['xSplit']
    pane.attrib.update({'ySplit': '3', 'topLeftCell': 'A4', 'activePane': 'bottomLeft'})
    for col, width in zip(sheet.find('{*}cols'), (43, 23, 14, 13, 14, 15, 14, 14), strict=True):
        col.set('width', str(width))
    for n, row in enumerate(sheet.find('{*}sheetData'), 1):
        if n in tall:
            row.attrib.update({'ht': '35', 'customHeight': '1'})
        for i, cell in enumerate(row):
            if n in headings:
                cell.set('s', '1')
            if (n, i) in numeric:
                cell.remove(cell.find('{*}is'))
                cell.set('t', 'n')
                xml.SubElement(cell, '{'+SHEET+'}v').text = numeric[n, i]
    merges = xml.SubElement(sheet, '{'+SHEET+'}mergeCells', count=str(len(merged)))
    for ref in merged:
        xml.SubElement(merges, '{'+SHEET+'}mergeCell', ref=ref)
    properties = xml.Element('{'+SHEET+'}sheetPr')
    xml.SubElement(properties, '{'+SHEET+'}pageSetUpPr', fitToPage='1')
    sheet.insert(0, properties)
    xml.SubElement(sheet, '{'+SHEET+'}pageSetup', orientation='landscape', fitToWidth='1', fitToHeight='0')
    parts[path] = xml.tostring(sheet, encoding='utf-8', xml_declaration=True)
    buf = BytesIO()
    with ZipFile(buf, 'w', ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    return buf.getvalue()
