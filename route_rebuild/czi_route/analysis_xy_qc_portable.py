"""Close diagnostics and engineering receipts in the immutable report archive."""
import shutil
from pathlib import Path
from .analysis_contracts import *
from .analysis_xy_qc_contracts import XY_PROFILES,PRIORITY_TARGET,profile_for


def diagnostic_inputs(units,profiles):
    """Validate the concrete fields before allocating an Analysis directory."""
    from .analysis_xy_qc_contracts import diagnostics
    refs={u['key']:u['qc_diagnostics'] for u in units if u.get('qc_diagnostics')}
    refs.update(profiles.get('xy_qc_diagnostics',{}));index={u['key']:u for u in units};result={};total=0
    require(set(refs)<=set(index),'QC_DIAGNOSTICS_BINDING','Диагностика чужой unit.')
    for key,ref in refs.items():
        u=index[key];require(u['target'] in TARGETS and u.get('logit_basis')=='YX_SINGLE','QC_DIAGNOSTICS_BINDING','Диагностика другого маршрута.')
        value=diagnostics({**u,'qc_diagnostics':ref},arrays=False);root=Path(ref['path']).parent
        files={n:file_binding(root/n) for n in ('manifest.json','commit.json',*value['files'])}
        total+=sum(b['bytes'] for b in files.values());result[key]=files
    return result,total


def close_plan(root,inputs):
    refs={}
    for key,files in inputs.items():
        dest=Path(root)/'qc_diagnostics'/key;dest.mkdir(parents=True,exist_ok=False)
        for n,b in files.items():
            source=check_binding(b);shutil.copyfile(source,dest/n)
            require(file_hash(dest/n)==b['sha256'],'QC_DIAGNOSTICS_CHANGED','Ошибка копирования диагностического замыкания.')
        refs[key]=file_binding(dest/'manifest.json')
    return refs


def close_report(plan,staging,*,target=PRIORITY_TARGET,field_budget=None,boundary=lambda:None):
    from .analysis_xy_qc_contracts import diagnostics,validate_profile
    staging=Path(staging);items=[];external=False
    profile=profile_for(plan['profiles'],dict(target=target,logit_basis='YX_SINGLE'))
    directory=Path('qc_diagnostics') if target==PRIORITY_TARGET else Path('qc_diagnostics')/target
    profile_path=None
    if not any(u['target']==target and u.get('logit_basis')=='YX_SINGLE' for u in plan['units']):return None
    if profile and profile.get('schema') in XY_PROFILES:
        profile_path=str(directory/'profile.json')
        validate_profile(profile);atomic_json(staging/profile_path,profile)
        for proof in profile['TRAIN_evidence']:
            boundary();path=check_binding(proof);dest=staging/directory/'TRAIN-evidence'/(proof['sha256']+'.json')
            dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(path,dest)
    refs=plan['profiles'].get('xy_qc_diagnostics',{})
    for u in plan['units']:
        boundary()
        if u['target']!=target or u.get('logit_basis')!='YX_SINGLE':continue
        v={**u,**({'qc_diagnostics':refs[u['key']]} if u['key'] in refs else {})}
        try:
            value=diagnostics(v,arrays=False);source=Path(v['qc_diagnostics']['path']).parent
            dest=staging/'qc_diagnostics'/u['key'];dest.mkdir(parents=True,exist_ok=False)
            size=(source/'cellprob.npy').stat().st_size
            embedded=field_budget is None or size<=min(field_budget['remaining'],field_budget['file'])
            if embedded and field_budget is not None:field_budget['remaining']-=size
            external|=not embedded
            for name in ('manifest.json','commit.json',*value['files']):
                if name=='cellprob.npy' and not embedded:continue
                boundary();shutil.copyfile(source/name,dest/name)
            items.append(dict(unit_key=u['key'],state='READY',manifest=str((dest/'manifest.json').relative_to(staging)),
                              sha256=file_hash(dest/'manifest.json'),origin=value['origin']))
            if not embedded:items[-1]['field_storage']='VERIFIED_EXTERNAL'
        except (OSError,RouteError,KeyError,ValueError) as error:
            if v.get('qc_diagnostics'):raise  # changed supplied evidence holds publication
            items.append(dict(unit_key=u['key'],state='BLOCKED',reason=getattr(error,'code','QC_DIAGNOSTICS_INVALID')))
    return dict(schema='compass.xy-qc-report-closure/2' if external else 'compass.xy-qc-report-closure/1',profile_id=(profile or {}).get('id'),
        profile=profile_path,
        units=items,qualification='ENGINEERING_NOT_ACCURACY',limitation='CELLPROB_SUPPORT_PARTLY_REPEATS_MASK_CONSTRUCTION')


def verify_report(root,payload):
    priority=payload.get('xy_qc_closure')
    if priority:_verify_closure(root,payload,priority,PRIORITY_TARGET)
    for target,closure in payload.get('xy_qc_by_target',{}).items():
        require(target in TARGETS and target!=PRIORITY_TARGET,'QC_REPORT_ROSTER','Неизвестный канал QC.')
        _verify_closure(root,payload,closure,target)


def _verify_closure(root,payload,closure,target):
    from .analysis_xy_qc_contracts import DIAGNOSTICS,validate_profile
    require(closure['schema'] in ('compass.xy-qc-report-closure/1','compass.xy-qc-report-closure/2'),
            'QC_REPORT_CLOSURE','Неизвестная диагностика отчёта.')
    if closure.get('profile'):
        profile=read(inside(root,closure['profile']));validate_profile(profile,verify_evidence=False)
        require(profile==profile_for(payload['source_plan']['profiles'],dict(target=target,logit_basis='YX_SINGLE')),'QC_REPORT_PROFILE','Подменён профиль отчёта.')
        for proof in profile['TRAIN_evidence']:
            p=inside(root,str(Path(closure['profile']).parent/'TRAIN-evidence'/(proof['sha256']+'.json')))
            require(file_hash(p)==proof['sha256'],'QC_REPORT_PROFILE','Изменено TRAIN-основание.')
    units={u['key']:u for u in payload['source_plan']['units']};expected={k for k,u in units.items() if u['target']==target and u.get('logit_basis')=='YX_SINGLE'}
    require({r['unit_key'] for r in closure['units']}==expected and len(closure['units'])==len(expected),'QC_REPORT_ROSTER','Неполный roster QC.')
    from .analysis_xy_qc_contracts import binding
    for row in closure['units']:
        if row['state']!='READY':require(row['state']=='BLOCKED' and row.get('reason'),'QC_REPORT_CLOSURE','Нет причины отсутствия.');continue
        p=inside(root,row['manifest']);value=verify_sealed(read(p),DIAGNOSTICS)
        require(file_hash(p)==row['sha256'] and value['binding']==binding(units[row['unit_key']])
                and read(p.parent/'commit.json')==dict(schema=DIAGNOSTICS,sha256=row['sha256']),
                'QC_REPORT_CLOSURE','Не совпала диагностика отчёта.')
        for n,h in value['files'].items():
            if n=='cellprob.npy' and row.get('field_storage')=='VERIFIED_EXTERNAL':
                require(closure['schema']=='compass.xy-qc-report-closure/2' and not inside(p.parent,n).exists(),
                        'QC_REPORT_CLOSURE','Неверный режим размещения поля logits.')
                continue
            require(file_hash(inside(p.parent,n))==h,'QC_REPORT_CLOSURE','Изменено поле logits.')
