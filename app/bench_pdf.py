"""Internal Bench Notes PDF rendering with offline report and image normalization."""
from base64 import b64decode
from binascii import Error as Base64Error
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path, PurePath
from xml.sax.saxutils import escape

from PIL import Image, ImageOps
import pypdfium2 as pdfium
import reportlab
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate, Frame, Image as PDFImage, KeepTogether,
    PageBreak, PageTemplate, Paragraph, Spacer, Table, TableStyle,
)
from reportlab.platypus.tableofcontents import TableOfContents

MAX_REPORT_PAGES = 60
MAX_EMBEDDED_PAGES = 120
MAX_SOURCE_BYTES = 160 * 1024 * 1024
MAX_OUTPUT_BYTES = 160 * 1024 * 1024
PHOTO_FRAME_HEIGHT = 180

FONT_PATH = Path(reportlab.__file__).parent / 'fonts'
for font, filename in [('Bench', 'Vera.ttf'), ('BenchBold', 'VeraBd.ttf')]:
    pdfmetrics.registerFont(TTFont(font, str(FONT_PATH / filename)))


class ExportError(ValueError):
    """A source cannot be represented faithfully in the requested export."""


class ReportText(HTMLParser):
    """Extract report text and table boundaries. Never interpret external resources."""

    BLOCKS = frozenset(('p', 'div', 'h1', 'h2', 'h3', 'h4', 'br', 'tr', 'li', 'pre'))
    OMIT = frozenset(('script', 'style', 'iframe', 'object', 'template', 'head', 'svg'))

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = []
        self.parts = []
        self.blocks = []

    def handle_starttag(self, tag, attrs):
        if tag in self.OMIT:
            self.hidden.append(tag)
        if not self.hidden:
            if tag == 'img':
                attributes = dict(attrs)
                source = attributes.get('src') or ''
                prefix, _, encoded = source.partition(',')
                if prefix.lower() in ('data:image/png;base64', 'data:image/jpeg;base64', 'data:image/webp;base64'):
                    self.flush_text()
                    try:
                        data = b64decode(''.join(encoded.split()), validate=True)
                    except Base64Error as error:
                        raise ExportError('The HTML report contains an invalid embedded image') from error
                    self.blocks.append(('image', data))
                elif source:
                    self.parts.append('\n[External image omitted]\n')
            if tag in self.BLOCKS:
                self.parts.append('\n')
            if tag in ('td', 'th') and self.parts and not self.parts[-1].endswith('\n'):
                self.parts.append(' | ')

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()
        if not self.hidden and tag in self.BLOCKS:
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)

    def flush_text(self):
        text = '\n'.join(' '.join(line.split()) for line in ''.join(self.parts).splitlines() if line.strip())
        if text:
            self.blocks.append(('text', text))
        self.parts.clear()


def paragraph(value, style):
    safe = ''.join(char if char in '\n\t' or (ord(char) >= 32 and char not in '\ufffe\uffff')
                   else ' ' for char in str(value))
    return Paragraph(escape(safe).replace('\n', '<br/>'), style)


def jpeg_for_pdf(image):
    image = ImageOps.exif_transpose(image)
    image.thumbnail((1600, 1600))
    if 'A' in image.getbands() or (image.mode == 'P' and 'transparency' in image.info):
        rgba = image.convert('RGBA')
        result = Image.new('RGB', rgba.size, 'white')
        result.paste(rgba, mask=rgba.getchannel('A'))
        image = result
    else:
        image = image.convert('RGB')
    output = BytesIO()
    image.save(output, format='JPEG', quality=90, optimize=True)
    return output.getvalue(), image.size


def photo_bytes(data):
    with Image.open(BytesIO(data)) as image:
        if image.format not in ('JPEG', 'PNG', 'WEBP') or image.width * image.height > 30_000_000:
            raise ExportError('Unsupported or oversized image')
        return jpeg_for_pdf(image)


def pdf_pages(data, remaining):
    with pdfium.PdfDocument(data) as source:
        if not len(source):
            raise ExportError('The PDF report has no pages')
        if len(source) > min(MAX_REPORT_PAGES, remaining):
            raise ExportError('The PDF report exceeds the page limit for this export. Choose fewer items.')
        for page in source:
            try:
                width, height = page.get_size()
                if not width or not height:
                    raise ExportError('The source PDF has an invalid page size')
                scale = min(2.1, 1600 / max(width, height))
                bitmap = page.render(scale=scale, draw_annots=True)
                try:
                    prepared = jpeg_for_pdf(bitmap.to_pil())
                finally:
                    bitmap.close()
                yield prepared
            finally:
                page.close()


def fitted_image(prepared, max_width, max_height):
    data, (width, height) = prepared
    factor = min(max_width / width, max_height / height)
    return PDFImage(BytesIO(data), width * factor, height * factor, hAlign='LEFT')


class BenchDocument(BaseDocTemplate):
    def afterFlowable(self, flowable):
        chapter = getattr(flowable, 'chapter', None)
        if chapter is not None:
            index, title = chapter
            key = f'section-{index}'
            self.canv.bookmarkPage(key)
            self.canv.addOutlineEntry(title, key)
            self.notify('TOCEntry', (0, escape(title), self.page, key))


def render_pdf(metadata, sections, load_original, logo_path):
    output = BytesIO()
    document = BenchDocument(output, pagesize=letter, leftMargin=42, rightMargin=42,
                             topMargin=54, bottomMargin=48, title='Bench Notes',
                             author=metadata['laboratory'])
    frame = Frame(42, 48, 528, 690, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    document.addPageTemplates(PageTemplate(id='notes', frames=[frame], onPage=lambda canvas, doc: decorate(canvas, doc, metadata)))
    styles = {
        'title': ParagraphStyle('Cover title', fontName='BenchBold', fontSize=31, leading=38, spaceAfter=16),
        'section': ParagraphStyle('Section', fontName='BenchBold', fontSize=16, leading=20, spaceAfter=9, keepWithNext=True),
        'event': ParagraphStyle('Event', fontName='BenchBold', fontSize=10, leading=14, spaceBefore=9, keepWithNext=True),
        'body': ParagraphStyle('Body', fontName='Bench', fontSize=10, leading=15, spaceAfter=6),
        'caption': ParagraphStyle('Caption', fontName='Bench', fontSize=8, leading=11, textColor=colors.HexColor('#34445b'), spaceAfter=5),
    }
    styles['photo_caption'] = ParagraphStyle('Photo caption', parent=styles['caption'], alignment=TA_CENTER)
    story = []
    if logo_path.is_file():
        with Image.open(logo_path) as original:
            logo = BytesIO()
            original.convert('RGBA').save(logo, format='PNG')
            ratio = min(94 / original.width, 94 / original.height)
            story.append(PDFImage(logo, original.width * ratio, original.height * ratio, mask='auto', hAlign='LEFT'))
        story.append(Spacer(1, 18))
    story.append(paragraph('Bench Notes', styles['title']))
    for label, text in metadata['cover']:
        if text:
            story.append(paragraph(f'{label}: {text}', styles['body']))
    story.append(Spacer(1, 20))
    story.append(paragraph('Contents', styles['section']))
    contents = TableOfContents()
    contents.levelStyles = [styles['body']]
    story.append(contents)
    budget = {'bytes': 0, 'pages': 0}
    for index, (title, events) in enumerate(sections, 1):
        story.append(PageBreak())
        heading = paragraph(title, styles['section'])
        heading.chapter = (index, title)
        story.append(heading)
        if not events:
            story.append(paragraph('No documented events in this section.', styles['body']))
        for event in events:
            append_event(story, styles, event, load_original, budget)
    document.multiBuild(story)
    if output.tell() > MAX_OUTPUT_BYTES:
        raise ExportError('The PDF exceeds the export size limit. Choose fewer items.')
    return output.getvalue()


def decorate(canvas, doc, metadata):
    canvas.setStrokeColor(colors.HexColor('#bac5d1'))
    canvas.line(42, 748, 570, 748)
    canvas.setFont('Bench', 8)
    canvas.setFillColor(colors.HexColor('#34445b'))
    canvas.drawString(42, 755, 'Internal laboratory record')
    canvas.drawRightString(570, 755, metadata['case_number'][:70])
    canvas.drawString(42, 29, metadata['export_id'])
    canvas.drawRightString(570, 29, f'Page {doc.page}')


def append_event(story, styles, event, load_original, budget):
    story.append(paragraph(event['title'], styles['event']))
    story.append(paragraph(event['metadata'], styles['caption']))
    # Attachment events use the intact source below, rather than the abbreviated screen preview.
    if event['body'] and not any(kind == 'report' for kind, _ in event['originals']):
        story.append(paragraph(event['body'], styles['body']))
    for revision in event.get('history', ()):
        story.append(paragraph(revision, styles['body']))

    image_cells = []
    for kind, identifier in event['originals']:
        name, data, checksum = load_original(kind, identifier)
        budget['bytes'] += len(data)
        if budget['bytes'] > MAX_SOURCE_BYTES:
            raise ExportError('The selected attachments exceed the export size limit. Choose fewer items.')
        suffix = PurePath(name).suffix.lower()
        caption = f'{name} · SHA-256 {checksum}'
        try:
            if kind != 'report' or suffix in ('.png', '.jpg', '.jpeg', '.webp'):
                image = fitted_image(photo_bytes(data), 246, PHOTO_FRAME_HEIGHT)
                image.hAlign = 'CENTER'
                image_cells.append((image, paragraph(name, styles['photo_caption']),
                                    paragraph(f'SHA-256 {checksum}', styles['photo_caption'])))
                if len(image_cells) == 2:
                    story.append(image_row(image_cells))
                    image_cells = []
                continue
            if image_cells:
                story.append(image_row(image_cells))
                image_cells = []
            story.append(paragraph(caption, styles['caption']))
            if suffix == '.pdf':
                for index, image in enumerate(pdf_pages(data, MAX_EMBEDDED_PAGES - budget['pages']), 1):
                    budget['pages'] += 1
                    story.append(KeepTogether([paragraph(f'{name} · source page {index}', styles['caption']),
                                               fitted_image(image, 528, 620), Spacer(1, 8)]))
            elif suffix in ('.html', '.htm'):
                parser = ReportText()
                parser.feed(data.decode('utf-8', errors='replace'))
                parser.flush_text()
                if not parser.blocks:
                    raise ExportError('No report content could be recovered from the HTML')
                for block, content in parser.blocks:
                    if block == 'text':
                        append_text(story, styles, content)
                    else:
                        story.append(fitted_image(photo_bytes(content), 528, 550))
            elif suffix == '.txt':
                append_text(story, styles, data.decode('utf-8-sig', errors='replace'))
            else:
                raise ExportError('Unsupported report format')
        except (OSError, SyntaxError, Image.DecompressionBombError, pdfium.PdfiumError, ExportError) as error:
            raise ExportError(f'Could not embed {name}: {error}') from error
    if image_cells:
        story.append(image_row(image_cells))


def append_text(story, styles, text):
    # Bound a single paragraph so long reports can flow across page boundaries.
    for offset in range(0, len(text), 3000):
        story.append(paragraph(text[offset:offset+3000], styles['body']))


def image_row(cells):
    """Use one shared photo frame and aligned caption rows for each pair."""
    columns = cells + [('', '', '')] * (2 - len(cells))
    gallery = Table(list(zip(*columns)), colWidths=[264, 264],
                    rowHeights=[max(image.drawHeight for image, _, _ in cells), None, None], hAlign='LEFT')
    gallery.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
        ('TOPPADDING', (0, 0), (-1, 0), 0),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 0),
        ('TOPPADDING', (0, 1), (-1, -1), 3),
        ('BOTTOMPADDING', (0, 1), (-1, 1), 0),
    ]))
    # Keep both photos, their captions and hashes on the same page.
    return KeepTogether([gallery, Spacer(1, 6)])
