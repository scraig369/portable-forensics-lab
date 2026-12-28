"""Editable report rows. Keep source usage and version history in the original facts."""
from copy import deepcopy
import re

def key(name):
    normalized=' '.join(name.split()).casefold()
    if re.fullmatch(r'gr[ae]y[ -]?key',normalized):
        return 'graykey'
    if normalized in ('tx1','tableau tx1'):
        return 'tableau tx1'
    return normalized

def inventory(facts):
    result={}
    def collect(kind,name,version=''):
        name=(name or '').strip()
        k=key(name)
        if not k:return
        if k=='graykey':name='GrayKey'
        row=result.setdefault(k,dict(kind=kind,name=name,details='',versions=[]))
        if kind=='hardware':row['kind']=kind
        version=(version or '').strip()
        if version and version not in row['versions']:row['versions'].append(version)
    for _,name in facts['hardware']:collect('hardware',name)
    for _,name,version in facts['software']:
        collect('hardware' if key(name) in ('graykey','tableau tx1') else 'software',name,version)
    return result

def equipment(d,fresh=None):
    original=inventory(d['facts'])
    def as_row(x):
        return dict(kind=x['kind'],name=x['name'],details='',version=', '.join(x['versions']))
    rows=deepcopy(d['equipment']) if 'equipment' in d else [as_row(x) for x in original.values()]
    if fresh is not None:
        # Add new recorded usage, preserving deliberate edits, moves and removals.
        by_key={key(x['name']):x for x in rows}
        for k,entry in inventory(fresh).items():
            if k not in by_key:
                if k not in original:rows.append(as_row(entry))
                continue
            row=by_key[k]
            known=set(original.get(k,{}).get('versions',[]))
            known.update(v.strip() for v in row['version'].split(','))
            row['version']=', '.join(filter(None,[row['version']]+[v for v in entry['versions'] if v not in known]))
    return rows
