from app.site_config import SITE, LOGO
"""Downloadable, paginated laboratory statistics report."""
from io import BytesIO
from xml.sax.saxutils import escape
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Table, TableStyle, Spacer, KeepTogether
from reportlab.graphics.shapes import Drawing, Rect, Line, Circle, Polygon, String

NAVY=colors.HexColor('#17263a')
CYAN=colors.HexColor('#087f98')
LINE=colors.HexColor('#d8e1e8')
MUTED=colors.HexColor('#4b5b68')

def make_pdf(data):
    output=BytesIO()
    doc=SimpleDocTemplate(output,pagesize=letter,rightMargin=42,leftMargin=42,topMargin=45,bottomMargin=44,
                          title=SITE['name']+' - Statistics Report')
    styles=getSampleStyleSheet()
    styles.add(ParagraphStyle(name='ReportTitle',parent=styles['Title'],fontName='Helvetica-Bold',fontSize=18,leading=22,textColor=NAVY,spaceAfter=7))
    styles.add(ParagraphStyle(name='ReportSection',parent=styles['Heading2'],fontName='Helvetica-Bold',fontSize=11,leading=14,textColor=NAVY,spaceBefore=15,spaceAfter=6,keepWithNext=True))
    styles.add(ParagraphStyle(name='ReportCell',parent=styles['Normal'],fontSize=8.5,leading=11,textColor=NAVY))
    styles.add(ParagraphStyle(name='ReportSmall',parent=styles['Normal'],fontSize=8,leading=11,textColor=MUTED))
    p=lambda value: Paragraph(escape(str(value)),styles['ReportCell'])
    story=[Paragraph(SITE['name'],styles['ReportSmall']),Paragraph('Statistics Report',styles['ReportTitle']),
           Paragraph(f"{escape(data['period_label'])}  |  Generated {data['generated']:%m/%d/%Y %H:%M %Z}",styles['ReportSmall'])]
    numeric=ParagraphStyle('ReportNumber',parent=styles['ReportCell'],alignment=2)
    def section(title,rows,heading=('Category','Count')):
        story.append(Paragraph(title,styles['ReportSection']))
        cells=[[p(a),Paragraph(escape(str(b)),numeric)] for a,b in [heading,*rows]]
        t=Table(cells,colWidths=[410,118],repeatRows=1,hAlign='LEFT')
        t.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),colors.HexColor('#e8f1f5')),
            ('LINEBELOW',(0,0),(-1,0),1,CYAN),('LINEBELOW',(0,1),(-1,-2),.35,LINE),
            ('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),8),('RIGHTPADDING',(0,0),(-1,-1),8),
            ('TOPPADDING',(0,0),(-1,-1),6),('BOTTOMPADDING',(0,0),(-1,-1),6)]))
        story.append(t)
    section('Case and report activity',data['operations'])
    story.append(Paragraph('Cases and items follow receipt dates. Attempts and examinations follow start dates. Report activity follows recorded event dates.',styles['ReportSmall']))
    section('Key totals', [('Total examinations',data['total_exams']),('Component capacity (GB)',f"{data['volume']:.2f}" if data["volume"] is not None else "Not recorded"),
            ('GrayKey acquisitions',data['graykey']),('Inseyets acquisitions',data['inseyets']),
            ('Unlock activities',data['unlocks']),('Items with search warrants',data['warrants']),
            ('Passware examinations',data['passware'])])
    section('Grant tracking',data['grant_rows'],('Grant category','Evidence items'))
    story.append(Paragraph('Received items use active case-type mappings with item overrides. An evidence item may appear in more than one category.',styles['ReportSmall']))
    fmt=lambda value: f'{value:.1f} days' if value is not None else 'Not available'
    section('Backlog and turnaround',[
        ('Current backlog (all years)',data['backlog_count']),
        ('Average age of backlog',fmt(data['backlog_average'])),
        ('Oldest item in backlog',f"{data['backlog_oldest']} days" if data['backlog_oldest'] is not None else 'Not available'),
        ('Open 30+ days',data['backlog_30']),('Open 90+ days',data['backlog_90']),
        ('Average receipt-to-completion',fmt(data['turnaround_average'])),
        ('Items with a recorded completion date',data['turnaround_count'])],('Measure','Value'))
    story.append(Paragraph('Backlog is current across all years and excludes Completed, unable to process, and cancelled. Age uses lab calendar days. Turnaround uses only a recorded transition to Completed; the selected period limits it by receipt date.',styles['ReportSmall']))
    # Compact three-column device tiles with descriptive vector silhouettes.
    def icon(name):
        d=Drawing(32,32); stroke=CYAN
        def rect(x,y,w,h,r=2): d.add(Rect(x,y,w,h,rx=r,ry=r,fillColor=None,strokeColor=stroke,strokeWidth=1.7))
        if name=='Phones': rect(10,2,13,28,3);d.add(Line(14,26,19,26,strokeColor=stroke))
        elif name=='Tablets': rect(5,2,22,28,3);d.add(Circle(16,5,1,fillColor=stroke))
        elif name in ('Laptops','Desktops'): rect(3,9,26,18);d.add(Line(1,5,31,5,strokeColor=stroke,strokeWidth=2))
        elif name in ('External drives','Thumb drives'): rect(3,9,26,16,3);d.add(Circle(24,14,1.5,fillColor=stroke))
        elif name in ('Media cards','SIM cards'): d.add(Polygon([5,2,27,2,27,23,20,30,5,30],fillColor=None,strokeColor=stroke,strokeWidth=1.7));rect(10,9,12,10,1)
        elif name=='Video exams': rect(2,5,28,22);d.add(Polygon([13,10,13,22,23,16],fillColor=stroke,strokeColor=stroke))
        elif name=='Cloud data': d.add(Circle(15,18,9,fillColor=None,strokeColor=stroke,strokeWidth=1.7));d.add(Line(4,9,28,9,strokeColor=stroke,strokeWidth=2))
        elif name=='IoT devices': d.add(Circle(16,16,10,fillColor=None,strokeColor=stroke,strokeWidth=1.7));d.add(Circle(16,16,3,fillColor=stroke))
        elif name=='Social media': rect(3,8,26,19);d.add(Circle(10,17,1,fillColor=stroke));d.add(Circle(16,17,1,fillColor=stroke));d.add(Circle(22,17,1,fillColor=stroke))
        else: rect(7,3,18,26);d.add(Line(11,22,21,22,strokeColor=stroke));d.add(Line(11,17,21,17,strokeColor=stroke))
        return d
    tiles=[]
    for name,value in data['mix']:
        tile=Table([[icon(name),Paragraph(f'<b>{value}</b><br/>{escape(name)}',styles['ReportCell'])]],colWidths=[38,125])
        tile.setStyle(TableStyle([('VALIGN',(0,0),(-1,-1),'MIDDLE'),('LEFTPADDING',(0,0),(-1,-1),2),('RIGHTPADDING',(0,0),(-1,-1),2)]))
        tiles.append(tile)
    rows=[tiles[i:i+3]+['']*(3-len(tiles[i:i+3])) for i in range(0,len(tiles),3)]
    if not rows:
        rows=[[Paragraph('No device categories recorded for this period.',styles['ReportSmall']),'','']]
    grid=Table(rows,colWidths=[176]*3,rowHeights=42)
    grid.setStyle(TableStyle([('BOX',(0,0),(-1,-1),.4,LINE),('INNERGRID',(0,0),(-1,-1),.4,LINE),
                             ('BACKGROUND',(0,0),(-1,-1),colors.HexColor('#f5f9fb')),
                             ('VALIGN',(0,0),(-1,-1),'MIDDLE'),('LEFTPADDING',(0,0),(-1,-1),10)]))
    story.append(KeepTogether([Paragraph('Device categories',styles['ReportSection']),grid]))
    for title,key in [('Partner agencies','agency_rows'),('Extraction tools','tool_rows'),('Legal process','legal_rows'),
                      ('Examiner workload (open items, all years)','examiner_rows'),('Current workflow status of items received in period','status_rows')]:
        section(title,data[key] or [('No records',0)])
    def footer(canvas,doc):
        canvas.setStrokeColor(LINE);canvas.line(42,35,570,35)
        canvas.setFont('Helvetica',8);canvas.setFillColor(MUTED)
        canvas.drawString(42,24,SITE['name']+' - Statistics')
        canvas.drawRightString(570,24,f'Page {doc.page}')
    doc.build(story,onFirstPage=footer,onLaterPages=footer)
    return output.getvalue()
