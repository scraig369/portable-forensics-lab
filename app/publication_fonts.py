"""Use the four release-pinned Liberation Sans faces. Word styling stays Arial."""
from pathlib import Path
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
import hashlib
ARIAL=False
folder=Path(__file__).resolve().parent/'report_templates'/'fallback'
files=[folder/('LiberationSans-'+face+'.ttf') for face in ['Regular','Bold','Italic','BoldItalic']]
PINS=('bade59d822652f76e6941aa87b40a87c13d1cc70db98ededb5011127efafd1d3', '1b5f2da6f4cadce4c05b9ecebe3a6fcd374eb95ae443605e799f4c3287978939', '93ff5260834141b6f9d8f2b846d427f3a5dc492dbdce8ebdad406e38a38f34bb', '352e9dc2be89f210dbd3c0fd5dfaf97135de70e0beb5f22378601861462493a7')
def check():
    for p,expected in zip(files,PINS,strict=True):
        if p.resolve()!=p or not p.is_file() or p.stat().st_nlink!=1 or not 0<p.stat().st_size<16000000 or hashlib.sha256(p.read_bytes()).hexdigest()!=expected:
            raise RuntimeError('Required PDF font is missing or changed')
def register():
    names=['ReportSans','ReportSans-Bold','ReportSans-Italic','ReportSans-BoldItalic']
    if names[-1] in pdfmetrics.getRegisteredFontNames():return
    check()
    loaded=[TTFont(name,str(path)) for name,path in zip(names,files,strict=True)]
    if any(font.face.familyName.lower()!=b'liberation sans' for font in loaded):
        raise ValueError('Liberation Sans font family required')
    for font in loaded:pdfmetrics.registerFont(font)
    pdfmetrics.registerFontFamily('ReportSans',*names)
