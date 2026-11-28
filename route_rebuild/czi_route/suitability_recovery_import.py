"""Adopt a verified C-only revision into an existing local working project.

The remote parent, source records, baseline masks, TRAIN/CHECK policy and
qualification remain unchanged. Old ratings and components are versioned.
"""
from pathlib import Path
import argparse,sqlite3,time
from .core import atomic_json,file_hash,identity,RouteError
from .remote_contracts import read_json,require
from .project import Project
from .rating import calculate_component_package
from .scoring_requirements import numeric_completeness
from .suitability_recovery_return import verify_manifest


def adopt(project_directory,return_directory,expected_project_id):
    root=Path(return_directory).resolve();ack=read_json(root/'RETURN_VERIFIED.json')
    require(ack['state']=='FULL_MAC_RETURN_VERIFIED' and ack['manifest_sha256']==file_hash(root/'RESULT_MANIFEST.json'))
    manifest=read_json(root/'RESULT_MANIFEST.json');verify_manifest(root,manifest)
    require(ack['plan_sha256']==manifest['plan_sha256'] and ack['completed_units']==manifest['completed_units']==manifest['expected_units'])
    report=read_json(root/'report.json');package=read_json(root/'components.json');rating=read_json(root/'rating.json')
    windows=read_json(root/'windows.json')['windows'];plan=read_json(root/'plan.json')
    require(report['plan_sha256']==identity(plan)==manifest['plan_sha256'] and report['SBD_unchanged'] is True and report['candidate_hashes_unchanged'] is True)
    require(report['scientific_qualification'] is False and report['GT_arrays_read']==report['CHECK_arrays_read']==0)
    require(calculate_component_package(package)==rating,'RECOVERY_LOCAL_RATING','Локальный RANK3 не совпал с возвращённым отчётом.')
    with Project(Path(project_directory)) as p:
        require(p.meta('id')==expected_project_id and p.meta('biological_n')==1,'RECOVERY_LOCAL_PROJECT','Выбран другой локальный проект.')
        prior=p.get('suitability_recovery',manifest['plan_sha256'])
        if prior is not None:return prior
        scenes={s['id']:s for s in p.list('scene')};old_package=p.get('component_package','current')
        old={(s['scene_key'],s['target']):s for s in old_package['scenes']} if old_package else {}
        new={(s['scene_key'],s['target']):s for s in package['scenes']}
        from .core import TARGETS
        expected={(s,t) for s in scenes for t in TARGETS}
        require(set(new)==set(old)==expected and len(package['scenes'])==len(expected),'RECOVERY_LOCAL_ROSTER','Не совпал полный roster проекта.')
        for key,s in new.items():
            previous=old[key];scene=scenes[key[0]]
            require(s['source_sha256']==scene['source_sha256']==previous['source_sha256'] and s['expected_z']==scene['source_z'])
            require(s['candidate_hash']==previous['candidate_hash'] and s['model_sha256']==previous['model_sha256'])
            require(len(s['planes'])==len(previous['planes']))
            for before,after in zip(previous['planes'],s['planes']):
                require(before['source_z']==after['source_z'] and len(before['objects'])==len(after['objects']))
                require(all(all(a.get(k)==b.get(k) for k in ['id','S','B','D','stability']) for a,b in zip(before['objects'],after['objects'])),
                        'RECOVERY_LOCAL_SBD_CHANGED','Импорт изменил исходные S/B/D.')
        require({w['scene_key'] for w in windows}==set(scenes) and len(windows)==len(scenes))
        for w in windows:
            scene=scenes[w['scene_key']]
            require(w['source_sha256']==scene['source_sha256'] and set(w['source_z'])<=set(scene['source_z']) and w['selection_inputs']=='RAW_ONLY_NO_OBJECT_SCORES_NO_GT_NO_CHECK')
        # p.put_many changes only scientific records listed below, with one
        # SQLite transaction; a consistent database backup precedes the import.
        backup=p.directory/'recovery-backups'/manifest['plan_sha256']/'project-before-import.sqlite3'
        backup.parent.mkdir(parents=True,exist_ok=True)
        with sqlite3.connect(backup) as target:
            p.db.backup(target);require(target.execute('PRAGMA quick_check').fetchone()[0]=='ok')
        prelabels=p.list('prelabels');source_records=p.list('file');revision=p.revision
        job=p.begin_job('IMPORT_SCALAR_MEASUREMENTS',dict(source='VERIFIED_C_ONLY_RECOVERY',manifest_sha256=ack['manifest_sha256'],plan_sha256=ack['plan_sha256']))
        try:
            records=[('component_package_version',identity(old_package),old_package),('component_package','current',package)]
            previous=p.get('rating','current')
            if previous:records.append(('rating_version',identity(previous),previous))
            records.append(('rating','current',rating))
            for w in windows:
                previous=p.get('window',w['scene_key'])
                if previous:records.append(('window_version',w['scene_key']+'-'+identity(previous),previous))
                records.append(('window',w['scene_key'],dict(w,native_cache_state='NOT_MATERIALIZED_SOURCE_CZI_REQUIRED_FOR_PREPARATION')))
            sample=p.get('sample','current')
            if sample:
                records.extend([('sample_version',identity(sample),sample),('sample','current',dict(sample,frozen=False,stale=True,stale_reason='SUITABILITY_RECOVERY_GENERATION_CHANGED'))])
            value=dict(schema='czi-route.local-suitability-recovery/1',project_id=p.meta('id'),plan_sha256=ack['plan_sha256'],
                manifest_sha256=ack['manifest_sha256'],parent_batch_id=report['parent_batch_id'],directory=str(root),
                backup=str(backup),backup_sha256=file_hash(backup),rating_rows=len(rating['rows']),windows=len(windows),
                rating_completeness=numeric_completeness(rating['rows'],len(expected)),biological_n=1,
                baseline_masks_unchanged=True,SBD_unchanged=True,qualification_changed=False,TRAIN_CHECK_policy_changed=False,
                scientific_qualification=False,source_revision=revision,at=time.time())
            records.append(('suitability_recovery',ack['plan_sha256'],value));p.put_many(records)
            require(p.list('prelabels')==prelabels and p.list('file')==source_records,'RECOVERY_LOCAL_SOURCE_CHANGED','Изменились исходники или baseline masks.')
            p.finish_job(job,'COMPLETE',value)
        except Exception as error:
            p.finish_job(job,'FAILED',dict(code=getattr(error,'code',type(error).__name__),message=str(error)));raise
        atomic_json(p.directory/'SUITABILITY_RECOVERY_IMPORTED.json',value);return value


def main():
    a=argparse.ArgumentParser();a.add_argument('--project',type=Path,required=True);a.add_argument('--return-directory',type=Path,required=True);a.add_argument('--project-id',required=True)
    args=a.parse_args();adopt(args.project,args.return_directory,args.project_id)


if __name__=='__main__':main()
