from app.site_config import SITE, LOGO
"""Administrative downloads from an already scoped and role-filtered register."""
from hashlib import sha256
from io import BytesIO
import re
from zipfile import ZipFile, ZIP_DEFLATED
from lxml import etree as xml

from reportlab.lib.colors import HexColor
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen.canvas import Canvas

from app import bench_pdf  # existing bundled Vera font registrations

SHEET='http://schemas.openxmlformats.org/spreadsheetml/2006/main'
DOC='http://schemas.openxmlformats.org/officeDocument/2006/relationships'
REL='http://schemas.openxmlformats.org/package/2006/relationships'
TYPES='http://schemas.openxmlformats.org/package/2006/content-types'
SPACE='{http://www.w3.org/XML/1998/namespace}space'
NUMERIC={'Hours','Amount','Purchase cost','Annual renewal cost','Seats','Revision'}


def rows_for_export(spec,rows):
    # Project by the caller's allowed column names. Do not enumerate raw JSON.
    lines=[['Recorded for','Linked asset','Revision',*spec]]
    size=0
    for row in rows:
        values=[row['who'],row['target'],str(row['rev']),*(row['data'].get(k,'') for k in spec)]
        if any(not isinstance(v,str) or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]',v) for v in values):
            raise ValueError('Review invalid text in the selected rows.')
        size+=sum(len(v.encode('utf-8')) for v in values)
        if size>4*1024*1024 or len(lines)>5000:
            raise ValueError('Narrow the selection to at most 5,000 records and 4 MiB of text.')
        lines.append(values)
    return lines


def workbook(title,lines,*,numeric=NUMERIC):
    """Single self-contained worksheet. All input text is literal, never formula XML."""
    def element(name,ns=SHEET,**attrs):
        return xml.Element('{'+ns+'}'+name,nsmap={None:ns},**attrs)
    def child(node,tag,**attrs):
        return xml.SubElement(node,'{'+xml.QName(node).namespace+'}'+tag,**attrs)
    types=element('Types',TYPES)
    child(types,'Default',Extension='rels',ContentType='application/vnd.openxmlformats-package.relationships+xml')
    child(types,'Default',Extension='xml',ContentType='application/xml')
    for name,kind in [('workbook','sheet.main'),('worksheets/sheet1','worksheet'),('styles','styles')]:
        child(types,'Override',PartName='/xl/'+name+'.xml',
              ContentType='application/vnd.openxmlformats-officedocument.spreadsheetml.'+kind+'+xml')
    base=element('Relationships',REL)
    child(base,'Relationship',Id='rId1',Type=DOC+'/officeDocument',Target='xl/workbook.xml')
    links=element('Relationships',REL)
    child(links,'Relationship',Id='rId1',Type=DOC+'/worksheet',Target='worksheets/sheet1.xml')
    child(links,'Relationship',Id='rId2',Type=DOC+'/styles',Target='styles.xml')
    book=element('workbook')
    child(child(book,'sheets'),'sheet',name=title,sheetId='1').set('{'+DOC+'}id','rId1')
    style=element('styleSheet')
    fonts=child(style,'fonts',count='2')
    for color in ('FF173247','FFFFFFFF'):
        font=child(fonts,'font')
        if color=='FFFFFFFF':child(font,'b')
        child(font,'sz',val='11')
        child(font,'color',rgb=color)
        child(font,'name',val='Calibri')
    fills=child(style,'fills',count='3')
    for pattern in ('none','gray125','solid'):
        fill=child(child(fills,'fill'),'patternFill',patternType=pattern)
        if pattern=='solid':child(fill,'fgColor',rgb='FF096B67')
    child(child(style,'borders',count='1'),'border')
    child(child(style,'cellStyleXfs',count='1'),'xf',numFmtId='0',fontId='0',fillId='0',borderId='0')
    formats=child(style,'cellXfs',count='4')
    for face,fill,number in [('0','0','0'),('1','2','0'),('0','0','2'),('0','0','1')]:
        fmt=child(formats,'xf',xfId='0',fontId=face,fillId=fill,borderId='0',numFmtId=number,
                  applyAlignment='1',applyFont='1',applyFill='1',applyNumberFormat='1')
        child(fmt,'alignment',vertical='top',wrapText='1')
    child(child(style,'cellStyles',count='1'),'cellStyle',name='Normal',xfId='0',builtinId='0')
    sheet=element('worksheet')
    if not lines or not 1<=len(lines[0])<=26:raise ValueError('Check the register columns.')
    extent='A1:'+chr(64+len(lines[0]))+str(len(lines))
    child(sheet,'dimension',ref=extent)
    view=child(child(sheet,'sheetViews'),'sheetView',workbookViewId='0')
    child(view,'pane',xSplit='1',ySplit='1',topLeftCell='B2',activePane='bottomRight',state='frozen')
    cols=child(sheet,'cols')
    for i,key in enumerate(lines[0],1):
        width=min(54,max(16,len(key)+6,max(len(row[i-1]) for row in lines)+2))
        child(cols,'col',min=str(i),max=str(i),width=str(width),customWidth='1')
    table=child(sheet,'sheetData')
    for n,values in enumerate(lines,1):
        row=child(table,'row',r=str(n))
        if n==1:row.attrib.update({'ht':'25','customHeight':'1'})
        for c,(name,value) in enumerate(zip(lines[0],values,strict=True)):
            ref=chr(65+c)+str(n)
            if n>1 and name in numeric and value:
                if not re.fullmatch(r'[0-9]{1,12}(?:\.[0-9]{1,2})?',value):
                    raise ValueError('Review invalid numeric values in the selected rows.')
                cell=child(row,'c',r=ref,t='n',s='3' if name in ('Seats','Revision','Transactions') else '2')
                child(cell,'v').text=value
            else:
                cell=child(row,'c',r=ref,t='inlineStr',s='1' if n==1 else '0')
                text=child(child(cell,'is'),'t')
                text.set(SPACE,'preserve')
                text.text=re.sub(r'_(?=[xX][0-9a-fA-F]{4}_)','_x005F_',value)
    child(sheet,'autoFilter',ref=extent)
    buffer=BytesIO()
    with ZipFile(buffer,'w',ZIP_DEFLATED) as archive:
        for name,node in [('[Content_Types].xml',types),('_rels/.rels',base),('xl/workbook.xml',book),
                          ('xl/_rels/workbook.xml.rels',links),('xl/worksheets/sheet1.xml',sheet),
                          ('xl/styles.xml',style)]:
            archive.writestr(name,xml.tostring(node,encoding='utf-8',xml_declaration=True))
    return buffer.getvalue()


def register_pdf(title,lines,today):
    """Paginate long observations and repeat record and field context on continuation."""
    if len(lines)>501:raise ValueError('Narrow the PDF selection to 500 records.')
    buffer=BytesIO()
    pdf=Canvas(buffer,pagesize=(612,792),pageCompression=1)
    pdf.setTitle('Lab Resources • '+title)
    pdf.setAuthor(SITE['name'])
    heading='#11334A'
    accent='#006A64'
    glyphs=pdfmetrics.getFont('Bench').face.charToGlyph
    def draw(x,y,value,font='Bench',size=9,color=heading):
        pdf.setFillColor(HexColor(color))
        pdf.setFont(font,size)
        pdf.drawString(x,y,value)
    def page():
        if pdf.getPageNumber()>250:
            raise ValueError('Narrow the selection for a PDF of 250 pages or fewer.')
        draw(42,746,SITE['name'].upper()+'    /    LAB RESOURCES','BenchBold',9,accent)
        draw(42,712,title,'BenchBold',20)
        draw(42,690,f'{len(lines)-1} selected records     /     {today.isoformat()} lab time')
        draw(42,30,'Internal use    /    Training copy','Bench',8,accent)
        draw(511,30,f'Page {pdf.getPageNumber()}','BenchBold',8)
        return 664
    def wrap(value):
        for line in value.replace('\r\n','\n').replace('\r','\n').expandtabs(4).split('\n'):
            if any(not glyphs.get(ord(c)) for c in line):
                raise ValueError('A character cannot be printed faithfully. Use Excel or CSV for this selection.')
            while pdf.stringWidth(line,'Bench',9)>355:
                lo,hi=1,len(line)
                while lo+1<hi:
                    mid=(hi+lo)//2
                    if pdf.stringWidth(line[:mid],'Bench',9)<=355:lo=mid
                    else:hi=mid
                end=line.rfind(' ',0,lo)+1 or lo
                yield line[:end]
                line=line[end:]
            yield line
    y=page()
    if len(lines)==1:draw(42,y,'No records match this selection.')
    for n,values in enumerate(lines[1:],1):
        if y<120:
            pdf.showPage()
            y=page()
        label=f'Record {n}    /    Revision {values[2]}'
        draw(42,y,label,'BenchBold',10,accent)
        y-=20
        for key,value in zip(lines[0],values,strict=True):
            if not value or key=='Revision':continue
            for i,text in enumerate(wrap(value)):
                first=i==0
                if y<54:
                    pdf.showPage()
                    y=page()
                    draw(42,y,label+'    /    Continued','BenchBold',10,accent)
                    y-=20
                    first=True
                if first:draw(42,y,key,'BenchBold',8)
                draw(205,y,text)
                y-=13
            y-=4
        y-=18
    pdf.save()
    return buffer.getvalue()
