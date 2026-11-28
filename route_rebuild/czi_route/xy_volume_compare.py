"""Combine frozen modes/methods without re-segmentation or independent BASE copies."""
from pathlib import Path
import shutil
from .core import file_hash,atomic_json
from .remote_contracts import read_json,require,digest
from . import xy_volume_workflow as W,xy_volume_runtime as R,xy_volume_input as I

def combine(roots,destination):
    roots=[Path(p) for p in roots];reports=[W.read_report(p/'report.json') for p in roots];first=reports[0]
    require(len(roots)>=2 and all(all(r[k]==first[k] for k in ('project_id','environment_kind','scope')) for r in reports),'XV_COMPARISON_SCOPE','Нужны результаты одного проекта/типа/области.')
    entries={};sources={};aliases=[]
    for root,report in zip(roots,reports):
        original=W.plan(root)
        for row in report['rows']:
            key=row['key'];p=next(p for p in original['units'] if p['key']==key);entry={k:row[k] for k in ('scene_id','target','mode','method')};entry['blockers']=p['blockers']
            if row['unit']:
                u=root/row['unit'];unit=R.read(u);entry.update(input=str(u.parent/'input/input.json'),profile=read_json(u.parent/'profile.json'))
                if row.get('evaluation'):entry['GT']=str((root/row['evaluation']).parent/'reference/reference.json')
            if key in entries:
                prior_root,prior=sources[key]
                same=row.get('unit') and prior.get('unit') and row.get('profile_sha256')==prior.get('profile_sha256')
                identity=I.content_identity(u.parent/'input/input.json') if same else None
                require(row['mode']=='BASE' and same and identity==I.content_identity((prior_root/prior['unit']).parent/'input/input.json'),'XV_BASE_CONTROL_CONFLICT','Контроли BASE имеют разные XY/profile generations; они не объединены.')
                require(row.get('GT_identity')==prior.get('GT_identity'),'XV_BASE_CONTROL_CONFLICT','BASE оценён по разным GT; сначала выберите одну frozen reference generation.')
                aliases.append(dict(source_report_sha256=file_hash(root/'report.json'),key=key,source_input_sha256=row['input_sha256'],canonical_input_sha256=prior['input_sha256'],content_sha256=identity,reason='EXACT_BASE_CONTROL_REUSED'));continue
            entries[key]=entry;sources[key]=(root,row)
    dest=W.create(destination,list(entries.values()),project_id=first['project_id'],environment=first['environment_kind'],scope=first['scope'])
    evidence={}
    for root,report in zip(roots,reports):
        origin=report.get('model_origin')
        if not origin:continue
        for n,h in origin['files'].items():
            name='model-evidence/'+file_hash(root/'report.json')+'/'+n;path=dest/name;path.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(root/n,path);evidence[name]=h
    if evidence:W.attach_model_origin(dest,dict(schema='compass.xy-volume-model-origin/1',files=evidence,BASE_weights_sha256=__import__('czi_route.core',fromlist=['MODEL_SHA256']).MODEL_SHA256,large_weights_copied=False))
    for key,(root,row) in sources.items():
        if not row['unit']:continue
        u=root/row['unit'];folder=dest/'units'/key;unit=R.read(u);folder.mkdir(parents=True,exist_ok=True)
        for n in (*unit['files'],'unit.json','commit.json'):
            p=folder/n;p.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(u.parent/n,p)
        R.read(folder/'unit.json')
        if row.get('evaluation'):
            ep=root/row['evaluation'];ev=folder/'evaluations'/row['evaluation_sha256'];shutil.copytree(ep.parent,ev)
            atomic_json(folder/'evaluation-pointer.json',dict(file=str((ev/'evaluation.json').relative_to(dest)),sha256=file_hash(ev/'evaluation.json')))
    atomic_json(dest/'comparison-origin.json',dict(reports=[file_hash(root/'report.json') for root in roots],base_aliases=aliases,neural_inference_repeated=False));report=W.publish(dest);W.accept(dest)
    atomic_json(dest/'state.json',dict(state='PARTIAL' if report['completed_units']!=report['expected_units'] else 'COMPLETE' if report['evaluated_units']==report['expected_units'] else 'MASKS_READY',completed=report['completed_units'],expected=report['expected_units'],evaluated=report['evaluated_units']));return dest
