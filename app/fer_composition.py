"""Ordered FER narrative with immutable Bench Note snapshot references."""
from html.parser import HTMLParser
from app.fer_markup import clean_html

MAX_BLOCKS = 200


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_endtag(self, tag):
        if tag in ('p', 'h2', 'h3', 'li', 'tr'):
            self.parts.append('\n')


def plain_text(html):
    parser = _Text()
    parser.feed(clean_html(html))
    return ''.join(parser.parts).strip()


def validate_blocks(blocks, available_findings):
    """Normalize client content; reject missing or repeated imported snapshots.

    ``available_findings`` maps finding IDs to already-snapshotted DB rows.
    The client cannot supply source text, photographs, or image classifications.
    """
    if not isinstance(blocks, list) or len(blocks) > MAX_BLOCKS:
        raise ValueError('Invalid report narrative')
    clean = []
    seen = set()
    for block in blocks:
        if not isinstance(block, dict):
            raise ValueError('Invalid narrative block')
        if block.get('kind') == 'text':
            html = clean_html(str(block.get('html', '')))
            if html:
                clean.append({'kind': 'text', 'html': html})
        elif block.get('kind') == 'bench_note':
            finding_id = block.get('finding_id')
            if finding_id not in available_findings or finding_id in seen:
                raise ValueError('Selected Bench Note snapshot is invalid or repeated')
            seen.add(finding_id)
            clean.append({'kind': 'bench_note', 'finding_id': finding_id})
        else:
            raise ValueError('Unsupported narrative block')
    return clean


def compose(blocks, findings):
    """Read the exact saved source snapshots in user-selected narrative order."""
    validated = validate_blocks(blocks, findings)
    output = []
    for block in validated:
        if block['kind'] == 'text':
            output.append({'kind': 'text', 'html': block['html'], 'text': plain_text(block['html'])})
        else:
            finding = findings[block['finding_id']]
            output.append({'kind': 'bench_note', 'finding_id': finding.id,
                           'source_note_id': finding.source_note_id,
                           'source_revision': finding.source_revision,
                           'text': finding.source_text, 'explanation': finding.explanation})
    return output
