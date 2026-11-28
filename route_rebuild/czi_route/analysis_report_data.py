"""Complete, bounded numerical tables for renderer3 and offline queries."""
from pathlib import Path
from .analysis_contracts import *


def training_curves(items):
    rows=[]
    def walk(value,source,context):
        if isinstance(value,list):
            for v in value:walk(v,source,context)
        elif isinstance(value,dict):
            context={**context,**{k:value[k] for k in ('target','fold','phase') if k in value}}
            step=next((value[k] for k in ('update','epoch','step') if type(value.get(k)) in (float,int)),None)
            if step is not None:
                for endpoint in ('loss','train_loss','learning_rate','lr'):
                    v=value.get(endpoint)
                    if type(v) in (int,float) and __import__('math').isfinite(v):rows.append(dict(context,source=source,step=step,endpoint=endpoint,value=v))
            for k,v in value.items():
                if isinstance(v,(dict,list)):walk(v,source,context)
    for item in items:walk(item.get('value',item),dict(file=item.get('file'),sha256=item.get('sha256')), {})
    return list({identity(r):r for r in rows}.values())


def numerical_tables(root,plan,results,cohort,staging,payload,boundary):
    from .analysis_fields import inventory
    selected=set(cohort['included_scenes']);pairs=[(u,results[u['key']]) for u in plan['units'] if u['key'] in results and u['scene_id'] in selected];tables={};limit=int(payload['profile']['file_MiB']*1024**2)
    def save(name,rows):
        def checked():
            for i,r in enumerate(rows):
                if i%250==0:boundary()
                yield dict(r,project_id=plan['project_id'],biological_n=1)
        tables[name]=write_rows(staging/'tables',name.lower().replace('_','-'),checked(),max_bytes=limit)
    def metadata(u):return {k:u[k] for k in ('scene_id','target','analysis_group','source_file_id')}|dict(source_unit_key=u['key'])
    save('DOMAINS',(dict(d,**metadata(u)) for u,r in pairs for d in r['domains'].values()))
    save('DOMAIN_SIGNALS',(dict(signal,domain=name,**metadata(u)) for u,r in pairs for name,signal in r.get('domain_signals',{}).items()))
    save('QC_SUMMARY',(dict(r['QC'],**metadata(u)) for u,r in pairs))
    save('UNIT_METRICS',(dict(m,**{k:v for k,v in metadata(u).items() if k not in m}) for u,r in pairs for m in r['metrics']))
    save('SPATIAL',(dict(s,**metadata(u)) for u,r in pairs for s in r.get('spatial',[])))
    save('DEPTH',(dict(s,**metadata(u)) for u,r in pairs for s in r.get('depth_profile',[])))
    save('SOURCE_METRICS',(dict(m,source_file_id=s['source_file_id'],biological_level=s['level']) for s in payload['summary']['source_groups'] for c in s['channels'] for m in c['metrics']))
    save('ANATOMICAL_METRICS',(dict(m,anatomical_ROI=s['anatomical_ROI'],side=s['side'],section_level_um=s['section_level_um']) for s in payload['summary']['anatomical_groups'] for c in s['channels'] for m in c['metrics']))
    save('SCENE_POPULATIONS',(row for c in payload['summary']['channels'] for row in c.get('scene_population',[])))
    save('SELECTION_ACCOUNTING',payload['summary']['selection_accounting'])
    fields=inventory(plan,cohort,boundary);payload['field_geometry']=fields
    save('FIELD_GEOMETRY',fields['rows']);save('FIELD_OVERLAP',fields['pairs'])
    for key in ('links','chains','overlaps','uncertainties'):
        save('ASSEMBLY_'+key.upper(),(r for u,result in pairs if key in result.get('assembly',{}).get('tables',{}) for r in iter_rows(Path(root)/'units'/u['key']/'assembly',result['assembly']['tables'][key])))
    save('ASSEMBLY_SUMMARY',(dict(r['assembly'],**metadata(u)) for u,r in pairs if r.get('assembly')))
    save('WINDOW_PLANES',(dict(row,target=w['target'],Q_profile=w['Q_profile']) for w in payload['upstream']['window_contrasts'] for s in w.get('sources',[]) for row in s.get('planes',[])))
    save('WINDOW_PAIRED',(dict(row,target=w['target'],Q_profile=w['Q_profile']) for w in payload['upstream']['window_contrasts'] for row in w['rows']))
    save('WINDOW_THRESHOLDS',(dict(row,target=w['target'],Q_profile=w['Q_profile']) for w in payload['upstream']['window_contrasts'] for row in w['curves']))
    save('TRAIN_CURVES',payload['training_curves']);save('TRAIN_METADATA',payload['upstream']['training']);save('CHECK_RESULTS',payload['upstream']['CHECK']);save('PAIRED_CONTRASTS',payload['upstream']['factorial']['rows'])
    for name,table in tables.items():
        table['state']='OBSERVED' if table['rows'] else 'VALID_EMPTY'
        table['reason']=None if table['rows'] else 'NO_ROWS_IN_SELECTED_COHORT'
        if not table['rows'] and name.startswith(('ASSEMBLY_','WINDOW_','TRAIN_','CHECK_','PAIRED_','ANATOMICAL_')):
            table['state']='MISSING';table['reason']='REQUIRED_UPSTREAM_DIAGNOSTICS_OR_REGISTERED_PROFILE_NOT_SAVED'
    return tables


def export_boundary(root,profile=None):
    """A manual export gets its own declared budget, independent of old run expiry."""
    import time,shutil
    p=verify_sealed(read(root/'plan.json'),SCHEMAS['plan']);resources=p['resources'];seconds=(profile or {}).get('wall_seconds',min(resources['wall_seconds'],7200));require(type(seconds) in (int,float) and __import__('math').isfinite(seconds) and seconds>0,'ANALYSIS_EXPORT_BUDGET','Нужен положительный бюджет времени отчёта.');deadline=time.monotonic()+seconds
    def boundary():
        require(time.monotonic()<deadline,'ANALYSIS_REPORT_TIME','Исчерпан бюджет отчёта; неполный пакет не опубликован.')
        require(shutil.disk_usage(root).free>=64*1024**2,'ANALYSIS_REPORT_DISK','Исчерпан свободный диск.')
        status=Path('/proc/self/status')
        if status.exists():
            fields={line.split(':',1)[0]:int(line.split()[1])*1024 for line in status.read_text().splitlines() if line.startswith(('VmRSS:','VmSwap:'))};require(fields.get('VmRSS',0)<=resources['RAM_MiB']*1024**2 and fields.get('VmSwap',0)<=resources.get('swap_MiB',0)*1024**2,'ANALYSIS_REPORT_MEMORY','Исчерпан бюджет RAM/swap.')
    return boundary
