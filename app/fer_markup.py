"""Small, strict HTML subset shared by the FER editor and exports."""
from html import escape
from html.parser import HTMLParser
from urllib.parse import urlsplit

ALLOWED = {'p', 'br', 'strong', 'b', 'em', 'i', 'u', 'h2', 'h3', 'ul', 'ol',
           'li', 'table', 'thead', 'tbody', 'tr', 'td', 'th', 'a'}
VOID = {'br'}


class _Clean(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.stack = []

    def handle_starttag(self, tag, attrs):
        if tag not in ALLOWED:
            self.stack.append(None)
            return
        attributes = ''
        if tag == 'a':
            href = dict(attrs).get('href', '')
            parsed = urlsplit(href)
            if parsed.scheme in ('https', 'http', 'mailto') and not parsed.username:
                attributes = ' href="' + escape(href, quote=True) + '" rel="noopener noreferrer"'
        self.parts.append('<' + tag + attributes + '>')
        if tag not in VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag not in ALLOWED or tag in VOID:
            return
        if tag in self.stack:
            while self.stack:
                opened = self.stack.pop()
                if opened:
                    self.parts.append('</' + opened + '>')
                if opened == tag:
                    break

    def handle_data(self, data):
        self.parts.append(escape(data))

    def handle_entityref(self, name):
        self.parts.append('&amp;' + name + ';')

    def finish(self):
        for tag in reversed(self.stack):
            if tag:
                self.parts.append('</' + tag + '>')
        return ''.join(self.parts)


def clean_html(value, *, limit=40000):
    if len(value) > limit:
        raise ValueError('Report section exceeds its size limit')
    parser = _Clean()
    parser.feed(value)
    parser.close()
    return parser.finish()
