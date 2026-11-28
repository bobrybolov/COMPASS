"""Readable projections of saved rows; queries and exported records stay exact."""
import json,math


def project_rows(rows):
    out=[]
    for r in rows:
        c=r.get('context') or {};f=r.get('fluorescence') or {};raw=f.get('context') or {};net=(f.get('net') or {}).get('context') or {};bg=f.get('background') or {}
        out.append({'Сцена':r['scene_id'],'Канал':r['target'],'ID':r['id'],
            'Полный объект':r.get('observed_complete'),'Якорь в core':r.get('anchor_in_core'),
            'Guard':(r.get('guard') or {}).get('category'),
            'V context, мкм³':c.get('volume_um3'),'V core, мкм³':(r.get('core') or {}).get('volume_um3'),
            'Сферичность':(r.get('surface') or {}).get('sphericity'),'L1/L2':c.get('axis_ratio_L1_L2'),
            'RAW mean, ADU':raw.get('mean'),'J RAW, ADU·мкм³':raw.get('J_raw'),
            'Фон, ADU':bg.get('median'),'Net mean, ADU':net.get('q_net'),'J net, ADU·мкм³':net.get('J_net'),
            'QC':(r.get('QC') or {}).get('state')})
    return out


def cell(value):
    if value is None:return '—'
    if type(value) is bool:return 'Да' if value else 'Нет'
    if isinstance(value,(dict,list)):return json.dumps(value,ensure_ascii=False,sort_keys=True)
    if type(value) is float and math.isfinite(value):return format(value,'.7g')
    return str(value)
