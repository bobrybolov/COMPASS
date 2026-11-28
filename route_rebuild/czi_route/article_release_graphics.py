"""Vector drawing from the exact plotted F08 rows, shared by the browser and PDF."""
from html import escape
from urllib.parse import urlencode

from .article_release_panels import LABELS, TARGETS


def special_chart(key, rows):
    data=[r for r in rows if r['value']!='']
    if len(data)<2:
        return ''
    if key=='depth':
        return paired(data)
    return ''


TRANSFER_METRICS = {
    '3D_AP50': ('3D AP50', '3D AP50'),
    'P10_DELTA': ('Ошибка счёта · объекты', 'Count error · objects'),
    'P10_DENSITY': ('Ошибка плотности · объекты/мм³', 'Density error · objects/mm³'),
}


def transfer_matrices(rows, lang, animals):
    """F06 orientation: rows are training donors, columns are CHECK recipients."""
    en = lang == 'en'
    donors = [a for a in ['BASE', *animals] if any(r['series'] == a for r in rows)]
    recipients = [a for a in animals if any(r['animal'] == a for r in rows)]
    for target in TARGETS:
        for metric, titles in TRANSFER_METRICS.items():
            cells = {(r['series'], r['animal']): r for r in rows
                     if r['target'] == target and r['metric'] == metric}
            if not cells:
                continue
            title = LABELS[target] + ' · ' + titles[en]
            extent = 1.0 if metric=='3D_AP50' else max((abs(float(r['value'])) for r in cells.values()
                                                        if r['value'] not in ('',None)),default=0.)
            axis = 'Donor ↓ / recipient →' if en else 'Донор ↓ / получатель →'
            out = ['<title>' + escape(title + ' · ' + axis) + '</title>',
                   '<text x="4" y="17">' + axis + '</text>']
            for col, recipient in enumerate(recipients):
                out.append(f'<text x="{112+99*col}" y="39">{escape(recipient)}</text>')
            for idx, donor in enumerate(donors):
                y = 46 + idx*32
                out.append(f'<text x="4" y="{y+20}">{escape(donor)}</text>')
                for col, recipient in enumerate(recipients):
                    r = cells.get((donor, recipient))
                    if r is None:
                        continue
                    x = 104 + col*99
                    value = float(r['value']) if r['value'] not in ('', None) else None
                    shown = '—' if value is None else f'{value:.4g}'
                    fill = '#e1e4e3'
                    if value is not None:
                        strength=min(1.,abs(value)/extent) if extent else 0.
                        color=(206,146,108) if metric!='3D_AP50' and value<0 else (99,171,172)
                        fill='#%02x%02x%02x' % tuple(round(246+(c-246)*strength) for c in color)
                    stroke='#245a63' if donor==recipient else 'none'
                    desc = f"{donor} → {recipient} · {shown} {r['unit']} · {r['status']}"
                    out.append(f'<g data-row-id="{r["row_id"]}" data-donor="{escape(donor)}" '
                               f'data-recipient="{escape(recipient)}"><title>{escape(desc)}</title>'
                               f'<rect x="{x}" y="{y}" width="94" height="28" fill="{fill}" stroke="{stroke}"/>'
                               f'<text x="{x+6}" y="{y+20}">{shown}</text></g>')
            bottom=53+32*len(donors)
            scale=f'0 … {extent:.4g}' if metric=='3D_AP50' or not extent else f'−{extent:.4g} … +{extent:.4g}'
            out.append(f'<text x="4" y="{bottom+12}">'+('Scale ' if en else 'Шкала ')+scale+
                       (' · own donor outlined' if en else ' · рамка — свой донор')+'</text>')
            yield title, svg(max(365,109+99*len(recipients)), bottom+21, out)


def paired(data):
    groups={}
    for r in data:
        groups.setdefault((r['animal'],r['target']),{})[r['metric']]=r
    pairs=[(k,d['N'],d['N40']) for k,d in groups.items() if 'N' in d and 'N40' in d]
    if not pairs:
        return ''
    hi=max(float(r['value']) for k,x,y in pairs for r in (x,y))
    if not hi:
        return ''
    out=['<text x="170" y="17">● N</text><text x="240" y="17" fill="#bd642a">◆ N40</text>']
    for i,(k,observed,model) in enumerate(pairs):
        y=40+24*i
        x1=180+360*float(observed['value'])/hi
        x2=180+360*float(model['value'])/hi
        out.append(f'<text x="4" y="{y+4}">{escape(k[0]+" / "+k[1])}</text>'+
            f'<line x1="{x1:.3f}" y1="{y}" x2="{x2:.3f}" y2="{y}" stroke="#6b7d80"/>'+
            f'<circle data-row-id="{observed["row_id"]}" cx="{x1:.3f}" cy="{y}" r="4" fill="#147880"/>'+
            f'<rect data-row-id="{model["row_id"]}" x="{x2-4:.3f}" y="{y-4}" width="8" height="8" transform="rotate(45 {x2:.3f} {y})" fill="#bd642a"/>')
    out.append(f'<text x="180" y="{54+24*len(pairs)}">0</text><text x="520" y="{54+24*len(pairs)}">{hi:.4g}</text>')
    return svg(600,65+24*len(pairs),out)


def svg(width,height,items):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
            'style="max-width:100%;height:auto" role="img"><g font-family="sans-serif" font-size="12" fill="#254851">'+
            ''.join(items)+'</g></svg>')


def atlas_link(row, lang):
    key = 'czi' if row['metric'] == 'CZI_DENSITY' else 'scene'
    return '../atlas/index-' + lang + '.html?' + urlencode({
        'animal': row['animal'], 'target': row['target'], key: row['address']})


def field_variation(rows, lang=None):
    """Plot every measured field and pooled CZI on the same physical density axis."""
    groups={}
    for r in rows:
        if r['value']!='':
            groups.setdefault((r['animal'],r['target']),[]).append(r)
    if not groups:
        return ''
    span=max(float(r['value']) for group in groups.values() for r in group)
    if span<=0 or sum(map(len,groups.values()))<2:
        return ''
    out=[]
    for i,((animal,target),group) in enumerate(groups.items()):
        y=27+30*i
        out.append(f'<text x="2" y="{y+4}">{escape(animal+" / "+target)}</text>')
        out.append(f'<line x1="175" y1="{y}" x2="620" y2="{y}" stroke="#d0dadc"/>')
        for r in sorted(group,key=lambda v:v['metric']=='CZI_DENSITY'):
            x=175+445*float(r['value'])/span
            pooled=r['metric']=='CZI_DENSITY'
            dot=(f'<circle data-row-id="{r["row_id"]}" cx="{x:.2f}" cy="{y+(-3 if pooled else 3)}" '
                       f'r="{3 if pooled else 1.6}" fill="{"white" if pooled else "#197777"}" '
                       f'stroke="{"#ac571c" if pooled else "none"}"><title>{escape(r["address"])} · {float(r["value"]):.6g}</title></circle>')
            out.append(f'<a href="{escape(atlas_link(r,lang))}">{dot}</a>' if lang else dot)
    bottom=30+30*len(groups)
    out.extend([f'<text x="175" y="{bottom}">0</text>',
                f'<text x="480" y="{bottom}">{span:.4g} objects/mm³</text>'])
    return svg(650,bottom+15,out)
