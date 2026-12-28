"""Read the lab's ten-item Forms export without executing workbook content."""
import io
import re
import zipfile
from datetime import datetime,timedelta
from lxml import etree

HEAD=['Id','Start time','Completion time','Email','Name','Requesting Agency',
      'Investigator Rank and Full Name','Department Email Address','Investigator Phone Number',
      'Agency Address','Requesting Agency Case Number','Case Name / Investigative Title (e.g. Suspect Name_type)',
      'Case Type','Date of Incident','Municipality of Incident','Incident Address','Involved Parties / Device Owner(s)',
      'Type of Legal Authority','Search Warrant control number','Date of Legal Authority',
      'Scope of Examination / Restrictions','Additional Legal Authority Information (Optional)',
      'How will the submitted evidence inventory be provided?']
KEYS=['ID','Started','Completed','Respondent email','Respondent name','Agency','Investigator','Email',
      'Phone','Agency address','Incident','Case name','Case type','Incident date','Municipality',
      'Incident address','Involved parties','Legal authority','Control number','Authority date',
      'Scope','Other authority','Inventory']
ITEM=['Evidence Tag number','Evidence Type','Item Description','Item Belongs to / Obtained From',
      'Requested Service','Device Passcode (if available)','Item Condition / Special Instructions',
      'Are you submitting additional evidence items?']
FIELDS=['Number','Type','Description','Owner','Service','Passcode','Condition','Additional']
PAPER='Provide a printed evidence inventory at the time of delivery'
ONLINE='Enter items through this form'
EXTRA={'Additional Information / Special Instructions':'Instructions',
       'Submission Confirmation':'Confirmation',"Submitting Officer's Name":'Submitting officer'}

CERT_HEADER='I certify that the information provided is accurate to the best of my knowledge. I understand that submission of this request is subject to laboratory review and does not constitute physical acceptanc'

def norm(x):
    return ' '.join(x.replace('’',"'").split()).casefold()

def paper_inventory(value):
    return norm(value or "") == norm(PAPER)

def mapping(headers):
    names=KEYS.copy()
    expected=HEAD.copy()
    for i in range(10):
        for title,key in zip(ITEM,FIELDS):
            if i==9 and key=='Additional':continue
            expected.append(title+str(i or ''))
            names.append(f'Item {i+1} {key}')
    if len(headers)<len(expected):raise ValueError('Incomplete form. Download the ten-item Forms export.')
    for idx,label in enumerate(expected):
        if norm(headers[idx]).replace(' ','')!=norm(label).replace(' ',''):
            raise ValueError(f'Unexpected header in column {idx+1}. Check the form version.')
    for label in headers[len(expected):]:
        if norm(label) in (norm(CERT_HEADER),norm(CERT_HEADER+"e of evidence or transfer of custody.")):
            label="Submission Confirmation"
        key=next((v for k,v in EXTRA.items() if norm(k)==norm(label)),None)
        if not key or key in names:raise ValueError('Unrecognized or repeated final question. Review the export.')
        names.append(key)
    return names

def xml(z,name):
    root=etree.fromstring(z.read(name),etree.XMLParser(resolve_entities=False,load_dtd=False,no_network=True))
    if root.getroottree().docinfo.doctype:raise ValueError('Unsupported XML document.')
    return root

def strings(node):
    return ''.join(t.text or '' for t in node.iter('{*}t'))

def decode(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        files=z.infolist()
        if len(files)>100 or len(set(z.namelist()))!=len(files) or sum(f.file_size for f in files)>16000000:
            raise ValueError('Workbook too large or ambiguous.')
        if [p for p in z.namelist() if re.fullmatch(r'xl/worksheets/[^/]+\.xml',p)]!=['xl/worksheets/sheet1.xml']:
            raise ValueError('Use the original one-sheet Forms workbook.')
        book=xml(z,'xl/workbook.xml')
        props=book.find('{*}workbookPr')
        if props is not None and props.get('date1904','0') not in ('0','false'):raise ValueError('Unsupported date system.')
        shared=[strings(s) for s in xml(z,'xl/sharedStrings.xml')] if 'xl/sharedStrings.xml' in z.namelist() else []
        sheet=xml(z,'xl/worksheets/sheet1.xml').find('{*}sheetData')
        if sheet is None or not 2<=len(sheet)<=501:raise ValueError('Expected 1 to 500 responses.')
        result=[]
        for n,row in enumerate(sheet,1):
            cells={}
            for c in row:
                ref=re.fullmatch(r'([A-Z]{1,2})([1-9]\d*)',c.get('r',''))
                if not ref or ref[2]!=str(n) or c.find('{*}f') is not None:raise ValueError('Invalid cell or formula in response sheet.')
                col=0
                for char in ref[1]:col=26*col+ord(char)-64
                if col>105 or col in cells:raise ValueError('Unexpected response column.')
                typ=c.get('t','n')
                v=c.findtext('{*}v','')
                if typ=='inlineStr':v=strings(c)
                elif typ=='s' and v.isdecimal():v=shared[int(v)]
                elif typ!='n':raise ValueError('Unsupported cell type.')
                elif v and col in (2,3,14,20):
                    stamp=datetime(1899,12,30)+timedelta(days=float(v))
                    v=stamp.isoformat(timespec='seconds') if col<4 else stamp.date().isoformat()
                elif v and col>=29 and (col-29)%8==0:
                    raise ValueError('A passcode cell is numeric. Export it as text to preserve leading zeros.')
                if len(v)>10000:raise ValueError('Oversized answer.')
                cells[col]=v
            if n==1:
                names=mapping([cells.get(i,'') for i in range(1,max(cells,default=0)+1)])
            elif any(cells.values()):
                if max(cells)>len(names):raise ValueError('Missing column title.')
                result.append({key:cells.get(i,'') for i,key in enumerate(names,1)})
        return result

def parse_excel(raw):
    if len(raw)>2000000:raise ValueError('Maximum file size is 2 MB.')
    try:rows=decode(raw)
    except (zipfile.BadZipFile,etree.XMLSyntaxError,KeyError,IndexError,OverflowError,RuntimeError,TypeError,ValueError) as exc:
        if type(exc)==ValueError and exc.args and str(exc).endswith('.'):raise
        raise ValueError('Cannot read workbook. Download a fresh Forms export.') from None
    if not rows: raise ValueError('No responses found.')
    yield from validate_rows(rows)

def validate_rows(rows):
    ids=set()
    for row in rows:
        rid=row['ID']
        if not re.fullmatch('[1-9][0-9]{0,17}',rid) or rid in ids:raise ValueError('Invalid or duplicate response ID.')
        ids.add(rid)
        if not all(row[k].strip() for k in ('Agency','Incident','Case name','Investigator')):
            raise ValueError(f'Response {rid} lacks required case fields.')
        if paper_inventory(row['Inventory']): expect=False
        elif norm(row['Inventory'])==norm(ONLINE): expect=True
        else:raise ValueError(f'Check inventory choice on response {rid}.')
        numbers=set()
        for i in range(1,11):
            vals=[row.get(f'Item {i} {k}','').strip() for k in FIELDS]
            if not expect:
                if any(vals):raise ValueError(f'Response {rid} contains data in a skipped item.')
                continue
            if not all(vals[j] for j in (0,1,2,4)) or norm(vals[0]) in numbers:
                raise ValueError(f'Check response {rid}, item {i} for missing fields or duplicate tags.')
            numbers.add(norm(vals[0]))
            if i<10 and norm(vals[-1]) not in ('yes','no'):raise ValueError(f'Check branching on response {rid}.')
            expect=norm(vals[-1])=='yes'
        yield row

# Treat CSV (up to 20 items), workbook and mirror records as the same
# explicitly named vocabulary. The older unnumbered field occurs in the
# restore drill. It can be authenticated but has no item number for display.
RECORD_KEYS = frozenset(KEYS + list(EXTRA.values()) + ['Item Passcode'] + [
    f'Item {n} {field}' for n in range(1,21) for field in FIELDS
])


def check_original(data, source, response_id):
    """Validate the outer binding and field shape without opening the key."""
    if (not isinstance(source,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',source)
            or not isinstance(response_id,str) or not re.fullmatch(r'[1-9][0-9]{0,17}',response_id)
            or not isinstance(data,dict) or data.get('ID')!=response_id
            or not data.keys()<=RECORD_KEYS
            or any(not isinstance(value,str) for value in data.values())):
        raise ValueError('Check the Forms response identity and field mapping.')


