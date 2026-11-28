"""Addressed Analysis dependencies; no invalidation of unrelated weights or W."""
from pathlib import Path
from .analysis_contracts import *
from .dependency_graph import file_receipt


def capture(directory,records,add,registry,budget,cancel=None):
    directory=Path(directory);known={};source_nodes=set()
    for rid,row in records.get('analysis_run',{}).items():
        root=inside(directory,row['path']);p=verify_sealed(read(root/'plan.json'),SCHEMAS['plan']);profile_nodes=[];measuring_nodes=[];cohort_nodes=[];unit_nodes=[]
        from .analysis_reuse import POSTPROCESSING_PROFILES
        for name,profile in p['profiles'].items():
            key='analysis/'+rid+'/profile/'+name;add(key,'REPORT_ASSETS',dict(kind=name,value=profile),[registry],label='Анализ · профиль '+name,step=9);profile_nodes.append(key)
            if name not in POSTPROCESSING_PROFILES:measuring_nodes.append(key)
        for path in sorted((root/'cohorts').glob('*.json')):
            c=verify_sealed(read(path),SCHEMAS['cohort']);key='analysis/'+rid+'/cohort/'+c['id'];add(key,'REPORT_ASSETS',dict(value=c),[registry],payloads=[dict(file_receipt(path,file_hash(path),budget=budget,cancel=cancel),role='ANALYSIS_COHORT')],label='Анализ · выборка '+c['id'][:8],step=9);cohort_nodes.append(key)
        for unit in p['units']:
            parents=[]
            for kind in ('labels','support','native'):
                binding=(unit.get('native') or {}).get('file') if kind=='native' else unit.get(kind)
                if binding:
                    key='analysis/source/'+identity(dict(role=kind,binding=binding))
                    if key not in source_nodes:
                        source_nodes.add(key);add(key,'RAW' if kind=='native' else 'REPORT_ASSETS',dict(source_hash=binding['sha256'],role=kind),[registry],payloads=[dict(file_receipt(binding['path'],binding['sha256'],budget=budget,cancel=cancel),role='ANALYSIS_SOURCE_'+kind)],label='Анализ · неизменяемая '+kind,step=9)
                    parents.append(key)
            key='analysis/'+rid+'/unit/'+unit['key'];folder=root/'units'/unit['key'];proof=folder/'commit.json';receipts=[];available=proof.is_file()
            if available:
                commit_value=verify_sealed(read(proof),'compass.analysis-commit/1')
                for name,h in commit_value['files'].items():receipts.append(dict(file_receipt(inside(folder,name),h,budget=budget,cancel=cancel),role='ANALYSIS_'+name))
            add(key,'MEASUREMENT',dict(plan_id=p['id'],unit_key=unit['key'],code=p['code'],runtime=p['runtime']),parents+measuring_nodes,payloads=receipts,available=available,reasons=[] if available else ['ANALYSIS_UNIT_NOT_COMMITTED'],label='Анализ · '+unit['scene_id']+' · '+unit['target'],step=9);unit_nodes.append(key)
        known[rid]=unit_nodes+profile_nodes+cohort_nodes
    for row in records.get('analysis_report',{}).values():
        path=inside(directory,row['path']);root=path.parent;v=verify_sealed(read(path),SCHEMAS['report']);commit_value=verify_sealed(read(root/'commit.json'),'compass.analysis-commit/1');receipts=[dict(file_receipt(inside(root,n),h,budget=budget,cancel=cancel),role='ANALYSIS_REPORT_'+n) for n,h in commit_value['files'].items()]
        add('analysis-report/'+row['id'],'PROJECT_REPORT',dict(snapshot_id=v['id'],plan_id=v['plan_id'],cohort_id=v['cohort']['id'],source_project=v['project_id']),known.get(v['run_id'],[registry]),payloads=receipts,label='Отчёт Анализа · '+v['id'][:8],step=10)
