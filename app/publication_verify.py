"""In-memory test report with generated swatches. No writes to the lab database or files."""
from app.main import app, health
from app.publication_output import generate, PROCESS, ARIAL
from io import BytesIO
from PIL import Image
import pypdfium2 as pdfium
from zipfile import ZipFile

def verify():
    result=health()
    assert result['schema']==17 and result['version']=='0.1.0-beta.1'
    assert {'/workspace/{rid}','/report-profile','/cases/{cid}/workspace','/workspace/{rid}/{action}'} <= {r.path for r in app.routes}
    b=BytesIO();Image.new('RGB',(660,340),'teal').save(b,'PNG')
    media={'sample':b.getvalue()}
    pic=dict(id='sample',omit=False,classification='sensitive',caption='Figure 99 - Synthetic reference swatch')
    items=[dict(id=str(i),number=str(i),description='Test '+k,facts={'Type':k,'Authority':'Synthetic',**{'Field '+str(j):'Synthetic value' for j in range(30)}}) for i,k in enumerate(['Phone','Computer','Connected device','Digital production'],1)]
    d=dict(facts=dict(agency='Example Department',case_name='Synthetic exercise',incident='TEST-080',items=items,attempts=[],software=[['1','GrayKey','1.2'],['2','graykey','1.3'],['3','GreyKey','1.2'],['4','Sample viewer','2.1']],hardware=[]),
        author=dict(name='Detective Example',department='Example Department',credentials='Training profile',address='100 Example Street',city_state_zip='Example, PA 00000'),
        summary='<h2>Context</h2><p>Sample <b>summary</b> with a <a href="https://example.invalid">link</a>.</p>',
        methods=PROCESS,confirmed=True,conclusions='Synthetic conclusion',limitations='Training only',references='Example',
        hardware='',signatures='',attempts={},items={x['id']:dict(extras={},photos=[pic] if x['id']=='1' else [],designation='Inconclusive') for x in items},
        blocks=[dict(kind='text',html='<p>Testing narrative.</p><table><tr><th>Column</th><td>Result</td></tr></table><ol><li>First</li><li>Second</li></ol>')],date='12/12/2026')
    d['blocks'].append(dict(kind='image',eid='1',images=[dict(pic,width=50)]))
    d['blocks'].append(dict(kind='text',html='<p><br></p>'))
    d['blocks'].append(dict(kind='image',eid='1',images=[dict(pic,width=50)]))
    for kind in ('FER','DEPR'):
        if kind=='FER':
            d['items']['2']['photos']=[dict(pic,inventory=True,caption='Training photo '+str(n)) for n in range(4)]
        else:d['items']['2']['photos']=[]
        for variant in ('original','sanitized'):
            pdf,word=generate(d,kind,media,variant,True)
            with pdfium.PdfDocument(pdf) as doc:
                assert len(doc)>=5
                pages=[' '.join(page.get_textpage().get_text_range().split()) for page in doc]
                text=' '.join(pages)
                assert text.count('GrayKey')==1 and '1.2, 1.3' in text and 'Sample viewer' in text
                assert 'Figure 3.' in text and 'Figure 99' not in text and 'Synthetic reference swatch' in text
                if kind=='FER':
                    assert any(all('Training photo '+str(n) in page for n in range(4)) for page in pages)
                assert ('Image removed' in text)==(variant=='sanitized')
            if kind=='FER':
                with ZipFile(BytesIO(word)) as z:
                    assert b'Figure 99' not in z.read('word/document.xml') and b'Synthetic reference swatch' in z.read('word/document.xml')
                    assert z.testzip() is None and b'Arial' in z.read('word/styles.xml')
                    assert len([n for n in z.namelist() if n.startswith('word/media/')])==(1 if variant=='sanitized' else 2)
    print("Synthetic FER and DEPR checks passed. PDF font", "Arial" if ARIAL else "Liberation Sans")

if __name__=='__main__':verify()
