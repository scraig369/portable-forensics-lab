"""Fact-bound draft Digital Evidence Processing Report for examiner review."""
from io import BytesIO
from xml.sax.saxutils import escape

from PIL import Image as PILImage, ImageOps
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image


def build(data):
    output=BytesIO()
    styles=getSampleStyleSheet()
    styles.add(ParagraphStyle(name='DFLTitle',parent=styles['Heading1'],fontSize=16,leading=20,textColor=colors.HexColor('#152b43')))
    styles.add(ParagraphStyle(name='DFLHead',parent=styles['Heading2'],fontSize=11,leading=14,spaceBefore=12,textColor=colors.HexColor('#152b43')))
    styles.add(ParagraphStyle(name='DFLBody',parent=styles['BodyText'],fontSize=9,leading=12))
    styles.add(ParagraphStyle(name='DFLNote',parent=styles['BodyText'],fontSize=8,leading=11,textColor=colors.HexColor('#555e69')))
    p=lambda value:Paragraph(escape(str(value or 'Not recorded')).replace('\n','<br/>'),styles['DFLBody'])
    story=[Paragraph('DRAFT · Digital Evidence Processing Report',styles['DFLTitle']),
           Paragraph('Examiner preview. This document is not finalized, signed, or released.',styles['DFLNote']),Spacer(1,9)]
    def table(rows):
        result=Table([[p(a),p(b)] for a,b in rows],colWidths=[150,370],hAlign='LEFT')
        result.setStyle(TableStyle([('VALIGN',(0,0),(-1,-1),'TOP'),('LINEBELOW',(0,0),(-1,-2),.3,colors.HexColor('#d4dee6')),
                                    ('LEFTPADDING',(0,0),(-1,-1),6),('TOPPADDING',(0,0),(-1,-1),5),('BOTTOMPADDING',(0,0),(-1,-1),5)]))
        story.append(result)
    table([('Case',data['case_name']),('Agency',data['agency']),('Agency case number',data['incident']),
           ('Agency reference',data['aoj']),('FPR',data['fpr']),('Case investigator',data['investigator']),
           ('Preview generated',data['generated']),('Prepared by',data['examiner'])])
    for item in data['items']:
        story.append(Paragraph('Item #'+escape(item['number'])+' · '+escape(item['description']),styles['DFLHead']))
        table([('Received in lab',item['received']),('Evidence type',item['type']),
               ('Requested service',item['service']),('Legal process',item['legal']),
               ('Intake condition',item['condition']),('Workflow status',item['status'])])
        story.append(Paragraph('Documented acquisition attempts',styles['DFLHead']))
        if item['acquisitions']:
            for a in item['acquisitions']:
                table([('Tool / version',a['tool']+' · '+a['version']),('Acquisition type',a['type']),
                       ('Started',a['started']),('Completed',a['completed']),('Recorded outcome',a['result']),
                       ('Notes',a['notes'])])
        else:story.append(Paragraph('No acquisition attempt has been recorded for this item.',styles['DFLNote']))
        story.append(Paragraph('Intake photographs',styles['DFLHead']))
        if not item['photos']:
            story.append(Paragraph('No intake photographs are attached to this item.',styles['DFLNote']))
        else:
            tiles=[]
            for image_data,caption in item['photos']:
                with PILImage.open(BytesIO(image_data)) as original:
                    original=ImageOps.exif_transpose(original)
                    original.thumbnail((1000,750))
                    im=original.convert('RGB')
                    buf=BytesIO();im.save(buf,format='JPEG',quality=85);buf.seek(0)
                    w,h=im.size
                scale=min(1,236/w,160/h)
                photo=Image(buf,width=w*scale,height=h*scale)
                tile=Table([[photo],[Paragraph(escape(caption or 'Unlabeled intake photograph'),styles['DFLNote'])]],
                           colWidths=[242],hAlign='LEFT')
                tile.setStyle(TableStyle([('ALIGN',(0,0),(-1,0),'CENTER'),
                                          ('VALIGN',(0,0),(-1,-1),'BOTTOM'),
                                          ('LEFTPADDING',(0,0),(-1,-1),3),('RIGHTPADDING',(0,0),(-1,-1),3),
                                          ('TOPPADDING',(0,0),(-1,0),3),('BOTTOMPADDING',(0,0),(-1,0),4),
                                          ('TOPPADDING',(0,1),(-1,1),0),('BOTTOMPADDING',(0,1),(-1,1),3)]))
                tiles.append(tile)
            rows=[tiles[i:i+2]+([Spacer(1,1)] if i+1==len(tiles) else []) for i in range(0,len(tiles),2)]
            gallery=Table(rows,colWidths=[260,260],hAlign='LEFT')
            gallery.setStyle(TableStyle([('VALIGN',(0,0),(-1,-1),'TOP'),
                                         ('LEFTPADDING',(0,0),(-1,-1),2),('RIGHTPADDING',(0,0),(-1,-1),2),
                                         ('TOPPADDING',(0,0),(-1,-1),6),('BOTTOMPADDING',(0,0),(-1,-1),10)]))
            story.append(gallery)
    story.append(Spacer(1,12))
    story.append(Paragraph('Release and final verification are pending. The examiner must review this preview and document any additional processing, verification, report delivery, and physical return before finalization.',styles['DFLNote']))
    def footer(canvas,doc):
        canvas.setFillColor(colors.HexColor('#697885'));canvas.setFont('Helvetica',8)
        canvas.drawString(46,27,'DRAFT · not an authorized release copy')
        canvas.drawRightString(566,27,f'Page {doc.page}')
    document=SimpleDocTemplate(output,pagesize=letter,leftMargin=46,rightMargin=46,topMargin=46,bottomMargin=46,
                               title='Draft Digital Evidence Processing Report')
    document.build(story,onFirstPage=footer,onLaterPages=footer)
    return output.getvalue()
