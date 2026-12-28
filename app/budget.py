from app.site_config import SITE, LOGO
"""Annual ledger views. Only posted expense lines contribute to totals."""
from collections import defaultdict
from datetime import date
from decimal import Decimal
from io import BytesIO
import re

from reportlab.lib.colors import HexColor
from reportlab.pdfgen.canvas import Canvas
from reportlab.pdfbase import pdfmetrics
from sqlalchemy import select

from app import register_export
from app.models import LabEntry


def summary(db,year,today,options,dimension):
    funds=options['Funding'].split(';')
    categories=options['Expense category'].split(';')
    assets={row.id:row for row in db.scalars(select(LabEntry).where(
        LabEntry.kind.in_(('equipment','licenses'))))}
    amounts=defaultdict(lambda:dict.fromkeys(funds,Decimal('0.00')))
    counts=defaultdict(int)
    for entry in db.scalars(select(LabEntry).filter_by(kind='expenses')):
        data=entry.data
        posted=data['Transaction date']
        if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}',posted):
            raise ValueError()
        when=date.fromisoformat(posted)
        if when.year!=year:
            continue
        fund=data['Funding']
        category=data['Expense category']
        raw=data['Amount']
        if (fund not in funds or category not in categories or when>today
                or not re.fullmatch(r'[0-9]{1,10}(?:\.[0-9]{1,2})?',raw)
                or Decimal(raw)<=0 or (entry.parent and entry.parent not in assets)):
            raise ValueError()
        key=category if dimension=='category' else entry.parent
        amounts[key][fund]+=Decimal(raw)
        counts[key]+=1
    def label(key):
        if dimension=='category':
            return key
        if key is None:
            return 'No linked asset'
        asset=assets[key]
        name=asset.data.get('Equipment name' if asset.kind=='equipment' else 'Software')
        return ' '.join((name or 'Unnamed asset').split())+' · '+asset.id
    lines=[['Expense category' if dimension=='category' else 'Linked asset and record ID',
            'Transactions',*funds,'Total USD']]
    def row(name,count,totals):
        return [name,str(count),*[format(v,'.2f') for v in (*totals,sum(totals))]]
    for key in (categories if dimension=='category' else sorted(counts,key=label)):
        lines.append(row(label(key),counts[key],list(amounts[key].values())))
    lines.append(row('All expenditures',sum(counts.values()),
        [sum((a[f] for a in amounts.values()),Decimal('0.00')) for f in funds]))
    return lines


def budget_pdf(title,lines,today):
    """Keep a single row intact, including the full record identifier for asset views."""
    if len(lines)>502:
        raise ValueError('Choose the category view or download a spreadsheet for over 500 assets.')
    stream=BytesIO()
    pdf=Canvas(stream,pagesize=(792,612),pageCompression=1)
    pdf.setTitle(title)
    pdf.setAuthor(SITE['name'])
    dark='#122E46'
    teal='#00695F'
    ends=(348,449,549,667,762)
    def draw(x,y,text,size=9,fill=dark,bold=False,right=False):
        font='BenchBold' if bold else 'Bench'
        glyphs=pdfmetrics.getFont(font).face.charToGlyph
        if any(not glyphs.get(ord(c)) for c in text):
            raise ValueError('A character cannot be printed faithfully. Use Excel or CSV.')
        if right and pdf.stringWidth(text,font,size)>94:
            raise ValueError('A value exceeds the print width. Use Excel or CSV.')
        pdf.setFont(font,size)
        pdf.setFillColor(HexColor(fill))
        (pdf.drawRightString if right else pdf.drawString)(x,y,text)
    def page():
        draw(30,569,SITE['name'].upper()+'    /    MANAGER REVIEW',10,teal,True)
        draw(30,537,title,22,dark,True)
        draw(30,512,'Calendar year by transaction date in USD. Asset estimates and projected renewals are excluded.')
        draw(30,29,'Fictional training copy    /    '+today.isoformat()+' lab time',8)
        draw(762,29,'Page '+str(pdf.getPageNumber()),8,teal,right=True)
        draw(30,475,lines[0][0],9,teal,True)
        for x,name in zip(ends,lines[0][1:],strict=True):
            draw(x,475,name,8,teal,True,True)
        return 450
    y=page()
    for i,line in enumerate(lines[1:],1):
        end=i==len(lines)-1
        chunks=[]
        text=line[0]
        while text:
            n=min(56,len(text))
            while n>1 and pdf.stringWidth(text[:n],'BenchBold',9)>228:
                n-=1
            chunks.append(text[:n])
            text=text[n:]
        height=14*len(chunks)+13
        if height>395:
            raise ValueError('An asset name exceeds one page. Use Excel or CSV.')
        if y-height<45:
            pdf.showPage()
            y=page()
        if i%2 or end:
            pdf.setFillColor(HexColor('#D8F2EB' if end else '#EFF4F7'))
            pdf.rect(25,y-height+13,744,height,stroke=0,fill=1)
        for j,fragment in enumerate(chunks):
            draw(30,y-14*j,fragment,bold=end)
        for x,value in zip(ends,line[1:],strict=True):
            draw(x,y,value,8,dark,end,True)
        y-=height
    pdf.save()
    return stream.getvalue()


def download(lines,title,fmt,today,safe_cell):
    if fmt=='xlsx':
        return (register_export.workbook(title,lines,numeric=set(lines[0][1:])),
                'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    if fmt=='pdf':
        return budget_pdf(title,lines,today),'application/pdf'
    import io, csv
    out=io.StringIO()
    csv.writer(out).writerows([safe_cell(v) for v in row] for row in lines)
    return out.getvalue().encode('utf-8'),'text/csv'
