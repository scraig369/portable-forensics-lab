"""The installer writes this site's private settings outside the source tree."""
import json
import os
from pathlib import Path

STATE = Path(os.environ['PFL_STATE'])
SITE = json.loads((STATE / 'site.json').read_text(encoding='utf-8'))
LOGO = STATE / 'brand.webp'
