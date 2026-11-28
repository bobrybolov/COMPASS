"""Read-only capability matrix; no arrays, writer acquisition or remote polling."""
from __future__ import annotations
import json
import math
from pathlib import Path
import sqlite3
from .ui_text import ui
from .analysis_contracts import sealed
from .core import TARGETS
from .project import now
from .remote_contracts import digest,require,RemoteError

SCHEMA='compass.project-readiness/1'
STAGES=('CZI','Q_H','Z','W','TRAIN','CHECK','MODELS','APPLICATION','QC','NUMERIC','PUBLICATION','BINDING')
LABELS=dict(CZI='CZI',Q_H='Пригодность Q/H',Z='Окно Z',W='Рабочие W',TRAIN='TRAIN',CHECK='CHECK',MODELS='Модели',APPLICATION='Применение',QC='QC сцен',NUMERIC='Численные результаты',PUBLICATION='Публикация',BINDING='Привязка')
KINDS=('scene','rating','window','prepared','sample','annotation_task','reference','project_application','analysis_run','analysis_cohort','analysis_report','project_report','remote_result','remote_model')


def stamp(directory):
    root=Path(directory)
    def stat(p):
        try:s=p.stat();return (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns)
        except OSError:return None
    return tuple(stat(root/name) for name in ('project.sqlite3','project.sqlite3-wal'))


def snapshot(directory):
    p=Path(directory).resolve()/'project.sqlite3'
    with sqlite3.connect(p.as_uri()+'?mode=ro',uri=True,timeout=1) as db:
        db.execute('PRAGMA query_only=ON');db.execute('BEGIN')
        metadata={k:json.loads(v) for k,v in db.execute("SELECT key,value FROM metadata WHERE key IN ('id','revision','schema','biological_n','title')")}
        require(metadata.get('schema')=='czi-route.project/1' and type(metadata.get('biological_n')) is int and metadata['biological_n']==1,'READINESS_PROJECT_SCHEMA','Неподдерживаемая схема проекта или biological n.')
        records={k:{} for k in KINDS}
        for kind,key,value in db.execute('SELECT kind,id,value FROM records WHERE kind IN ('+','.join('?' for k in KINDS)+')',KINDS):
            item=json.loads(value)
            if not isinstance(item,dict):raise ValueError('INVALID_RECORD: '+kind+'/'+key)
            records[kind][key]=item
    return metadata,records


def capability(name,expected,received=0,*,verified=None,numeric=None,state=None,reasons=None,evidence=None,compute=None,freshness='UNKNOWN',action=None):
    if state is None:state='WAIT_INPUT' if not expected or not received else 'PARTIAL'
    return dict(capability=name,state=state,reasons=reasons or [],evidence=evidence or [],expected=expected,
                compute=compute,received=received,verified=verified,numeric=numeric,freshness=freshness,action=action)


def inspect_project(project,manager,comparison=None,*,experiment_root=None):
    """A coherent manifest index. Numerical acceptance is never inferred from N files."""
    from . import experiment_manager as E
    pid=project['project_id'];root=Path(project['directory']);rows=[]
    bindings=list((comparison or {}).get('bindings',{}).get(pid,[]));closed=None;binding_error=None
    if bindings and experiment_root:
        from .experiment_analysis_binding import open_binding
        try:
            _,closed=open_binding(experiment_root,bindings[-1])
            if E.canonical(manager,closed['project_id'])!=pid:raise ValueError('FOREIGN_BINDING')
        except Exception as error:binding_error=str(error)
    def result(meta,records,targets=None,capabilities=None):
        targets=targets or {t:[dict(c) for c in capabilities or []] for t in TARGETS}
        from .project_analysis_index import capabilities as analysis_capabilities
        additions=analysis_capabilities(experiment_root,pid,comparison) if not closed else {}
        for t,caps in targets.items():
            for c in caps:
                if c['capability'] in additions:c.update(additions[c['capability']])
            if closed:
                n=len(closed['scenes']);known={c['capability']:c for c in caps}
                for name in ('APPLICATION','QC','NUMERIC','PUBLICATION','BINDING'):
                    c=known[name]
                    if name=='BINDING':c.update(state='COMPLETE_VERIFIED',expected=1,received=1,verified=1,freshness='FROZEN_COMMIT_VERIFIED',reasons=[],evidence=[dict(binding_id=closed['id'],generation=closed['generation'],source_project_id=closed['source_project_id'])])
                    elif name=='QC':c.update(state='COMPLETE_VERIFIED' if closed.get('owner_acceptance') else 'PARTIAL',expected=n,received=n,verified=n if closed.get('owner_acceptance') else None,reasons=[] if closed.get('owner_acceptance') else ['QC_REVIEW_REQUIRED'],evidence=[dict(cohort_id=closed['cohort_id'],owner_acceptance=closed.get('owner_acceptance'))],freshness='FROZEN_COHORT')
                    elif name=='NUMERIC':c.update(state='PARTIAL',expected=n,received=n,verified=n,reasons=['SEE_PER_FAMILY_NUMERIC_STATES'],evidence=[dict(binding_id=closed['id'],summary=closed['summary'],readiness=closed['readiness'],families=closed['families'].get(t,[]))],freshness='FROZEN_NUMERIC_SUMMARY')
                    elif name=='PUBLICATION':
                        refs=bindings[-1].get('presentations',[])
                        if refs:c.update(state='PARTIAL',expected=1,received=None,reasons=['REGISTERED_PRESENTATION_LOCAL_FILES_NOT_VERIFIED'],evidence=refs,freshness='PINNED_PRESENTATION_REFERENCE')
            elif bindings:
                for c in caps:
                    if c['capability']=='BINDING':c.update(state='PARTIAL',received=len(bindings),verified=None,reasons=['BINDING_VERIFICATION_REQUIRED'],evidence=[dict(id=b['id'],error=binding_error) for b in bindings])
        return sealed(dict(schema=SCHEMA,project_id=pid,origin_project_id=meta.get('id'),source_revision=meta.get('revision'),at=now(),input_fingerprint=digest(dict(project_id=pid,records=records)),targets=targets,capabilities=[]))
    try:meta,r=snapshot(root)
    except (OSError,sqlite3.Error,ValueError,RemoteError) as error:
        return result({},None,capabilities=[capability(k,None,state='WAIT_INPUT',reasons=['ORIGIN_UNAVAILABLE'],evidence=[str(error)],action='OPEN_CLOSED_RESULT') for k in STAGES])
    if E.canonical(manager,meta.get('id'))!=pid:
        return sealed(dict(schema=SCHEMA,project_id=pid,at=now(),source_revision=meta.get('revision'),input_fingerprint=None,
            capabilities=[capability(k,None,state='WAIT_INPUT',reasons=['FOREIGN_PROJECT_DIRECTORY'],action='RECONCILE_IDENTITY') for k in STAGES]))
    scenes=r['scene'];n=len(scenes);targets={t:[] for t in TARGETS}
    from . import learning_af488 as AF
    reference_records={(k,sid):row for k in ('scene','window','prepared','sample','annotation_task') for sid,row in r[k].items()}
    for t in TARGETS:
        sources=[s for s in E.latest_sources(manager) if E.canonical(manager,s['project_id'])==pid and s['target']==t]
        rows=targets[t]
        mapped=sum(t in s.get('channel_map',{}) and s['channel_map'][t] is not None for s in scenes.values())
        rows.append(capability('CZI',n,mapped,verified=mapped if mapped else None,state='READY' if n and mapped==n else 'WAIT_INPUT' if not n else 'PARTIAL',reasons=[] if n and mapped==n else ['CZI_OR_CHANNEL_MAPPING_REQUIRED'],evidence=['project.sqlite3:scene'],freshness='CURRENT_METADATA',action='OPEN_CZI'))
        rating=r['rating'].get('current',{});qrows=[x for x in rating.get('rows',[]) if x.get('target')==t]
        def finite(x):return isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x)
        numeric=len({x.get('scene_key') for x in qrows if x.get('scene_key') in scenes and all(finite(x.get(k)) for k in ('Q3','H3')) and not x.get('stale',False)}) if not rating.get('stale') else 0
        rows.append(capability('Q_H',n,len(qrows),numeric=numeric,state='READY' if n and numeric>=n else 'PARTIAL' if qrows else 'WAIT_INPUT',reasons=[] if n and numeric>=n else ['COMPATIBLE_NUMERIC_Q_H_REQUIRED'],evidence=['project.sqlite3:rating/current'],freshness='STALE' if rating.get('stale') else 'CURRENT_METADATA',action='OPEN_RATING'))
        windows=[(sid,w) for sid,w in r['window'].items() if sid in scenes and not w.get('stale') and isinstance(w.get('source_z'),list) and bool(w['source_z']) and all(type(z) is int for z in w['source_z']) and w['source_z']==sorted(set(w['source_z']))]
        rows.append(capability('Z',n,len(windows),verified=len(windows) if windows else None,state='READY' if n and len(windows)==n else 'PARTIAL' if windows else 'WAIT_INPUT',reasons=[] if n and len(windows)==n else ['Z_WINDOW_REQUIRED'],evidence=['project.sqlite3:window'],freshness='CURRENT_METADATA',action='OPEN_Z'))
        prepared=[(sid,p) for sid,p in r['prepared'].items() if sid in scenes and not p.get('stale')]
        available=0
        for sid,p in prepared:
            a=p.get('artifact',{});rel=a.get('path')
            if rel:
                file=(root/rel).resolve()
                if file.is_relative_to(root) and file.is_file():available+=1
        missing_cache=sum(not w.get('native_cache') or not (root/w['native_cache'].get('path','__missing__')).is_file() for _,w in windows)
        rows.append(capability('W',n,available,state='PARTIAL' if available else 'WAIT_INPUT',reasons=(['NATIVE_CACHE_REQUIRED'] if missing_cache else [])+(['W_ARTIFACT_VERIFICATION_REQUIRED'] if prepared else ['PREPARED_W_REQUIRED']),evidence=['project.sqlite3:prepared',dict(imported_windows=len(windows),native_cache_missing=missing_cache)],freshness='CURRENT_METADATA',action='LOAD_SELECTED_RAW'))
        for role in ('TRAIN','CHECK'):
            refs=[s for s in sources if s['role']==role]
            evidence=[dict(source_id=s['id'],scene_key=E.scene_key(manager,s['project_id'],s['scene_id'])) for s in refs]
            count=len({tuple(row['scene_key']) for row in evidence})
            expected=2 if role=='TRAIN' else 4
            if t==AF.TARGET and project['environment']=='REAL' and r['window'] and refs:
                evidence=AF.reference_rows(manager,reference_records,refs)
                checked=len({row['scene_id'] for row in evidence if 'reason' not in row})
                reasons=sorted({row['reason'] for row in evidence if 'reason' in row})
                if count<expected:reasons.append('REGISTERED_'+role+'_REQUIRED')
                rows.append(capability(role,expected,count,verified=checked,
                    state='READY' if checked==expected and not reasons else 'PARTIAL',reasons=reasons,
                    evidence=evidence,freshness='CURRENT_Z_BINDING',action='OPEN_REFERENCES'))
            else:
                rows.append(capability(role,expected,count,verified=count if refs else None,state='READY' if count>=expected else 'PARTIAL' if refs else 'WAIT_INPUT',reasons=[] if count>=expected else ['REGISTERED_'+role+'_REQUIRED'],evidence=evidence,freshness='REGISTERED_REVISION',action='OPEN_REFERENCES'))
        models=[m for m in manager['models'].values() if project['biological_unit_id'] in m.get('trained_biological_units',[]) and m.get('target')==t]
        rows.append(capability('MODELS',None,len(models),reasons=['SELECT_FROZEN_MODEL_SET'] if models else ['REGISTERED_MODEL_CANDIDATE_REQUIRED'],evidence=[m['id'] for m in models],action='OPEN_MODELS'))
        apps=list(r['project_application'].values());a=apps[-1] if apps else {};counts=a.get('result',{}).get('completeness',{}) or a.get('durable_counts') or {}
        rows.append(capability('APPLICATION',n,None,compute=counts.get('DONE'),state=a.get('state') if a.get('state') in ('RUNNING','PAUSED','FAILED','OUTCOME_UNKNOWN') else 'PARTIAL' if apps else 'WAIT_INPUT',reasons=['APPLICATION_RECEIVE_AND_VERIFY_COUNTS_NOT_INDEXED'] if apps else ['APPLICATION_REQUIRED'],evidence=[dict(id=x.get('id'),path=x.get('path'),state=x.get('state')) for x in apps],action='OPEN_APPLICATION'))
        cohorts=list(r['analysis_cohort'].values())
        rows.append(capability('QC',n,None,state='PARTIAL' if cohorts else 'WAIT_INPUT',reasons=['OPEN_CONFIRMED_COHORT_RECEIPT'] if cohorts else ['QC_REVIEW_REQUIRED'],evidence=cohorts,action='OPEN_QC'))
        analysis=list(r['analysis_run'].values())
        rows.append(capability('NUMERIC',n,None,state='PARTIAL' if analysis else 'WAIT_INPUT',reasons=['OPEN_NUMERIC_COMPLETENESS_RECEIPT'] if analysis else ['ANALYSIS_REQUIRED'],evidence=[dict(id=x.get('id'),path=x.get('path'),state=x.get('state')) for x in analysis],action='OPEN_ANALYSIS'))
        reports=list(r['analysis_report'].values())+list(r['project_report'].values())
        rows.append(capability('PUBLICATION',None,len(reports),state='PARTIAL' if reports else 'WAIT_INPUT',reasons=['PRESENTATION_IS_NOT_NUMERIC_ACCEPTANCE'] if reports else ['REPORT_REQUIRED'],evidence=reports,action='OPEN_REPORT'))
        binding_refs=bindings
        rows.append(capability('BINDING',None,len(binding_refs),state='PARTIAL' if binding_refs else 'WAIT_INPUT',reasons=['OPEN_PINNED_BINDING'] if binding_refs else ['BINDING_NOT_REGISTERED'],evidence=[x.get('id') for x in binding_refs],action='OPEN_BINDING'))
    return result(meta,r,targets=targets)


class Index:
    """Background caller-owned metadata cache; no array reads on refresh."""
    def __init__(self):self.cache={}
    def read(self,project,manager,comparison=None,*,experiment_root=None):
        from .project_analysis_index import stamps
        pid=project['project_id'];key=digest(dict(project=project,stamp=stamp(project['directory']),sources=manager['sources'],models=manager['models'],identities=manager.get('_identities'),comparison=comparison,analysis=stamps(comparison,experiment_root)))
        if pid not in self.cache or self.cache[pid][0]!=key:self.cache[pid]=(key,inspect_project(project,manager,comparison,experiment_root=experiment_root))
        return self.cache[pid][1]

UI_STATES={'WAIT_INPUT':'Нужны входы','READY':'Входы доступны','PARTIAL':'Частично','COMPLETE_VERIFIED':'Подтверждено','RUNNING':'Выполняется','PAUSED':'Пауза','FAILED':'Ошибка','OUTCOME_UNKNOWN':'Исход не подтверждён','STALE':'Устаревший снимок','ARCHIVED':'Архив'}
UI_REASONS={'ORIGIN_UNAVAILABLE':'Каталог исходников недоступен; сохранённые результаты проверяются отдельно','CZI_OR_CHANNEL_MAPPING_REQUIRED':'Подключите CZI и подтвердите каналы','COMPATIBLE_NUMERIC_Q_H_REQUIRED':'Нет полного совместимого набора Q/H','Z_WINDOW_REQUIRED':'Нужно исходное Z-окно','NATIVE_CACHE_REQUIRED':'Загрузите RAW выбранной сцены','W_ARTIFACT_VERIFICATION_REQUIRED':'Нужна проверка сохранённых W','PREPARED_W_REQUIRED':'Нужна подготовка W','REGISTERED_TRAIN_REQUIRED':'Подключите готовые TRAIN в реестр','REGISTERED_CHECK_REQUIRED':'Подключите готовые CHECK в реестр','REGISTERED_MODEL_CANDIDATE_REQUIRED':'Модели ещё не подключены к этому реестру','SELECT_FROZEN_MODEL_SET':'Выберите закреплённый комплект моделей','APPLICATION_REQUIRED':'Применение не зарегистрировано','APPLICATION_RECEIVE_AND_VERIFY_COUNTS_NOT_INDEXED':'Откройте ведомость получения и проверки масок','QC_REVIEW_REQUIRED':'Нужно подтверждение состава QC','OPEN_CONFIRMED_COHORT_RECEIPT':'Откройте сохранённое решение QC','ANALYSIS_REQUIRED':'Расчёт Analysis не зарегистрирован','OPEN_NUMERIC_COMPLETENESS_RECEIPT':'Откройте полноту численных результатов','SEE_PER_FAMILY_NUMERIC_STATES':'Доступность отдельных измерений указана в сводке','REPORT_REQUIRED':'Публикация не зарегистрирована','PRESENTATION_IS_NOT_NUMERIC_ACCEPTANCE':'Публикация и численная готовность проверяются отдельно','REGISTERED_PRESENTATION_LOCAL_FILES_NOT_VERIFIED':'Публикация привязана; местные файлы ещё не проверены','BINDING_NOT_REGISTERED':'Нет привязки сводки','BINDING_VERIFICATION_REQUIRED':'Нужна проверка привязки','OPEN_PINNED_BINDING':'Откройте закреплённую сводку'}
UI_REASONS.update(ANALYSIS_RECORD_UNAVAILABLE=ui('В этой копии отсутствует закреплённый файл предыдущего анализа'),
                  REFERENCE_Z_WINDOW_CHANGED='Z разметки отличается от текущего окна, откройте основания',
                  WINDOW_REQUIRED='Требуется актуальное Z-окно разметки',
                  AF488_REFERENCE_W='Требуется актуальная подготовка W сцены разметки',
                  AF488_REFERENCE_GT_CHANGED='Изменилась зарегистрированная редакция GT',
                  AF488_REFERENCE_SAMPLE='Требуется сверка состава TRAIN/CHECK')
