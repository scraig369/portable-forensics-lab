from app.site_config import SITE, LOGO
"""Generate an unsigned FER Word export from recorded facts and in-app authoring."""
from io import BytesIO
from pathlib import Path
from docx import Document
from docx.shared import Pt, Inches
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.style import WD_STYLE_TYPE

SECTIONS=(('summary','CASE SUMMARY'),('methods','FORENSIC LAB EXAMINATION PROCESS'),('findings','EXAMINATION NOTES'),('conclusions','CONCLUSIONS'),('references','ATTACHMENTS AND REFERENCES'))

def make_starter(data):
    doc=Document()
    doc.core_properties.author=SITE['name']
    doc.core_properties.title='Forensic Examination Report'
    doc.add_picture(str(LOGO.with_suffix('.png')), width=Inches(.9))
    doc.add_heading(SITE['name'],0)
    doc.add_heading('Forensic Examination Report',1)
    if 'Heading 2' not in doc.styles:
        style=doc.styles.add_style('Heading 2',WD_STYLE_TYPE.PARAGRAPH)
        style.base_style=doc.styles['Heading 1']
        style.font.name='Arial';style.font.size=Pt(12)
    for style in doc.styles:
        if style.type in (1,2,3):
            style.font.name='Arial'
            style.font.size=Pt(10) if style.name=='Normal' else style.font.size
    section=doc.sections[0]
    section.header_distance=Inches(.35)
    section.footer_distance=Inches(.35)
    p=doc.add_paragraph('DRAFT · Unsigned examiner working copy');p.alignment=WD_ALIGN_PARAGRAPH.CENTER
    doc.add_heading('Administrative information',level=1)
    table=doc.add_table(rows=0,cols=2);table.style='Table Grid'
    for label,value in [('Report title',data['title']),('Agency case number',data['incident']),('Case',data['case_name']),
                        ('Requesting agency',data['agency']),('Agency reference',data['aoj']),('FPR',data['fpr']),
                        ('Case investigator',data['investigator']),('Examiner',data['examiner']),
                        ('Date received',data['received']),('Search authority',data['authority'])]:
        cells=table.add_row().cells;cells[0].text=label;cells[1].text=str(value or 'Not recorded')
    doc.add_heading('EVIDENCE SUBMITTED',level=1)
    inventory=doc.add_table(rows=1,cols=3);inventory.style='Table Grid'
    for cell,label in zip(inventory.rows[0].cells,('Item #','Evidence type','Recorded description')):cell.text=label
    for item in data['items']:
        cells=inventory.add_row().cells
        cells[0].text=str(item['number']);cells[1].text=str(item['type']);cells[2].text=str(item['description'])
    for key,heading in SECTIONS[:1]:
        doc.add_heading(heading,level=1);doc.add_paragraph(data.get('sections',{}).get(key) or '[Examiner has not entered this section.]')
    doc.add_heading(SECTIONS[1][1],level=1)
    doc.add_paragraph(data.get('sections',{}).get('methods') or '[Examiner has not entered this section.]')
    doc.add_heading('EVIDENCE INVENTORY, INSPECTION, AND ANALYSIS',level=1)
    doc.add_paragraph('Confirm these application records against source material before describing a method or result.')
    for item in data['items']:
        doc.add_heading(f"Item #{item['number']} · {item['description']}",level=2)
        for label,value in [('Received',item['received']),('Intake condition',item['condition']),('Legal process',item['legal']),('Requested service',item['service'])]:
            doc.add_paragraph(f'{label}: {value or "Not recorded"}')
        doc.add_heading('DEVICE ACQUISITION',level=2)
        for attempt in item['acquisitions']:
            doc.add_paragraph(f"Acquisition: {attempt['tool']} {attempt['version']} · {attempt['type']} · {attempt['result']} · Started {attempt['started']} · Completed {attempt['completed']}")
        for exam in item['examinations']:
            doc.add_paragraph(f"Examination: {exam['tool']} {exam['version']} · {exam['outcome']} · Started {exam['started']} · Completed {exam['completed']}")
    for key,heading in SECTIONS[2:]:
        if key=='findings':doc.add_heading('ANALYSIS OVERVIEW',level=1)
        doc.add_heading(heading,level=1)
        doc.add_paragraph(data.get('sections',{}).get(key) or '[Examiner has not entered this section.]')
        if key=='findings':
            for index,finding in enumerate(data.get('findings',[]),1):
                doc.add_heading(f"Finding {index} · Item #{finding['number']}",level=2)
                doc.add_paragraph(f"Selected bench note · source revision {finding['revision']}")
                doc.add_paragraph(finding['text'])
                pictures=finding['images']
                for start in range(0,len(pictures),2):
                    grid=doc.add_table(rows=1,cols=2)
                    for cell,picture in zip(grid.rows[0].cells,pictures[start:start+2]):
                        cell.paragraphs[0].add_run().add_picture(BytesIO(picture['content']),width=Inches(2.7))
                        cell.add_paragraph(picture['filename'])
                if finding['explanation']:
                    doc.add_paragraph('FER analysis and verification: '+finding['explanation'])
            for picture in data.get('images',[]):
                doc.add_paragraph(f"Item #{picture['number']} · {picture['caption']}")
                doc.add_picture(BytesIO(picture['content']),width=Inches(4.7))
    doc.add_paragraph('Unsigned draft. QA, signature, finalization, delivery and physical evidence release are separate actions.')
    # Apply Arial to every run, including automatically created table text.
    for part in (doc,section.header,section.footer):
        for p in part.paragraphs:
            for run in p.runs:run.font.name='Arial'
        for table in part.tables:
            for row in table.rows:
                for cell in row.cells:
                    for p in cell.paragraphs:
                        for run in p.runs:run.font.name='Arial'
    doc.core_properties.title='Forensic Examination Report — '+data['incident']
    doc.core_properties.author=data['examiner']
    output=BytesIO();doc.save(output);return output.getvalue()

def section_header_paragraphs(doc):
    for section in doc.sections:
        yield from section.header.paragraphs
