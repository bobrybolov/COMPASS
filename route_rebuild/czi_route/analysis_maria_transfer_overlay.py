"""Portable anatomical QC documents and typed, path-free source references.

Local AQ artifacts are validated before projection. Removing a machine-specific
file path changes a sealed identity, so the transfer explicitly preserves both
the original source ID / SHA and a separately sealed portable value. The
portable reader recalculates queue semantics, decisions and conservation; it
never interprets a local path or calls a raw-image/model reader.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from .analysis_contracts import canonical, check_binding, file_binding, identity, require, sealed, verify_sealed
from .analysis_anatomical_qc_contracts import (PROFILE, SCOPE, EVIDENCE, QUEUE, TRAIN, sha,
    validate_profile, validate_scope, ordered_bindings)
from .analysis_anatomical_qc import build_queue, validate_evidence
from .analysis_anatomical_qc_inputs import _get
from . import analysis_anatomical_review as R
from .analysis_anatomical_review_sources import ACCOUNTING, INSPECTION, validate_accounting, scene_record
from .analysis_maria_transfer_archive import FULL, DELTA, MAX_JSON, media_type
from .analysis_maria_transfer_base import CROSSWALK, ref, require_ref, json_source_binding

DOCUMENT='compass.maria-anatomical-document/1'
BINDINGS='compass.maria-anatomical-bindings/1'
OVERLAY='compass.maria-anatomical-overlay/1'
PROJECTION='PATH_FREE_SOURCE_ID_AND_SHA_PINNED; PORTABLE_DOCUMENT_RESEALED_V1'
BASELINE_REPORT='compass.maria-anatomical-baseline-report/1'
TOKEN='binding/'
SCHEMAS={'scope':SCOPE,'profile':PROFILE,'queue':QUEUE,'accounting':ACCOUNTING,
         'baseline':R.BASELINE,'selection':R.SELECTION,'summary':R.SUMMARY,'crosswalk':CROSSWALK}
CARRY_JSON={'ANALYSIS_COMMITTED_UNIT','AF488_QC_SAVED_RESULT','AF488_REVIEW_INPUT',
            'AF488_SEGMENTATION_INPUT','AF488_REVIEW_EVIDENCE'}
# TRAIN data, original images, logits and cached arrays that were not part of
# the already accepted data closure are never packaged through evidence refs.


def _binding(value):
    return isinstance(value,dict) and {'path','sha256','bytes'}<=set(value)


def _metadata(b,role):
    require(sha(b.get('sha256')) and type(b.get('bytes')) is int and b['bytes']>=0
            and isinstance(b.get('path'),str) and b['path'] and isinstance(role,str) and role,
            'AQ03_BINDINGS','Неполная типизированная привязка комплекта.')
    media=b.get('media_type') or media_type(b['path'])
    require(isinstance(media,str) and bool(media),'AQ03_MEDIA','Неверный тип файла комплекта.')
    return dict(role=b.get('role') or role,sha256=b['sha256'],bytes=b['bytes'],media_type=media)


def _path_free_payload(value):
    if isinstance(value,dict):return all(_path_free_payload(v) for v in value.values())
    if isinstance(value,list):return all(_path_free_payload(v) for v in value)
    if isinstance(value,str):return not (value.startswith('/') or value.startswith('\\') or len(value)>2 and value[1:3] in (':/',':\\'))
    return True


def _project(value,resolve,role='AQ03_SOURCE'):
    """Replace only actual file bindings; preserve the scientific data."""
    if _binding(value):
        return resolve(value,role)
    if isinstance(value,list):
        return [_project(x,resolve,role) for x in value]
    if isinstance(value,dict):
        result={}
        roles={'cohort_binding':'AQ03_BASELINE_COHORT','source_binding':'ANALYSIS_SOURCE_PLAN',
               'commit':'AQ03_BASELINE_COMMIT','binding':'AQ03_BASELINE_REPORT'}
        for k,v in value.items():
            use=(value.get('role') if k=='binding' else None) or roles.get(k,role)
            result[k]=_project(v,resolve,use)
            if k in ('bindings','labels_bindings') and isinstance(result[k],list):
                result[k]=ordered_bindings(result[k])
        return result
    return deepcopy(value)


class RegistryBuilder:
    def __init__(self,entries,base_files,report,mode):
        self.entries=entries;self.base_files=base_files;self.report=report;self.mode=mode;self.rows={}
        self.matches={}
        for n,v in base_files.items():
            k=(v['sha256'],v['bytes'],v.get('media_type') or media_type(n))
            self.matches.setdefault(k,[]).append(n)
        self.embedded={k:json_source_binding(report[k]) for k in ('source_plan','cohort')}

    def _member(self,meta,b):
        role=meta['role'];media=meta['media_type']
        # Never turn a GT, training witness array, W, or model into an included
        # file via the evidence writer. Only an explicit original-CZI file in
        # the primary data closure may supply a RAW reference.
        if role.startswith('TRAIN_'):return None,None
        matches=self.matches.get((meta['sha256'],meta['bytes'],media),[])
        allowed=[x for x in matches if x.startswith(('analysis/','baseline-analysis/','masks/','preparation/','raw/','anatomical/evidence-files/'))]
        if media=='application/x-zeiss-czi':allowed=[x for x in allowed if x.startswith('raw/')]
        if allowed:
            basename=Path(b['path']).name
            # Deduplicate role+content, not scene membership. Exact per-unit
            # addresses are independently bound in the crosswalk.
            n=min(allowed,key=lambda x:(not x.startswith('masks/') if role.startswith('MASK_') else not x.startswith('analysis/'),
                                        Path(x).name!=basename,x))
            return n,None
        for k,signature in self.embedded.items():
            if media=='application/json' and signature=={j:meta[j] for j in ('sha256','bytes')}:
                return 'analysis/report.json',k
        return None,None

    def token(self,b,role):
        meta=_metadata(b,role);key=identity(meta)
        if key not in self.rows:
            n,embedded=self._member(meta,b);state='BASE_PACKAGE_REFERENCE' if n and self.mode==DELTA else 'PACKAGE_MEMBER' if n else 'EXTERNAL_REFERENCE'
            if not n and meta['role'] in CARRY_JSON and meta['media_type']=='application/json' and Path(b['path']).is_file():
                # Only explicitly typed small numeric/diagnostic JSON (not
                # CZI/TIFF disguised as JSON) can add a new evidence member.
                # Never carry JSON from a TRAIN/GT or weight/input directory.
                p=Path(b['path'])
                if p.suffix.lower()=='.json' and not any(part.lower() in ('train','gt','weights','raw','check') for part in p.parts):
                    name='anatomical/evidence-files/'+meta['sha256']+'.json'
                    require(meta['bytes']<=MAX_JSON,'AQ03_JSON','Слишком большой JSON комплекта.')
                    check_binding(b);from .analysis_maria_transfer_archive import parse
                    value=parse(p.read_bytes())
                    if _path_free_payload(value):
                        self.entries.add(name,p,'TYPED_QC_EVIDENCE',meta['sha256']);n=name;state='PACKAGE_MEMBER'
                        self.matches.setdefault((meta['sha256'],meta['bytes'],meta['media_type']),[]).append(n)
            # Newly added metadata may be referenced by multiple roles.
            if n in self.entries.entries:state='PACKAGE_MEMBER'
            self.rows[key]=dict(id=key,**meta,state=state,file=n,embedded_key=embedded,
                 recheck='NOT_AVAILABLE' if state=='EXTERNAL_REFERENCE' else 'EXACT_BYTES_OR_EMBEDDED_JSON')
        return dict(deepcopy(b),path=TOKEN+key)

    def project(self,v,role='AQ03_SOURCE'):return _project(v,self.token,role)
    def value(self):return sealed(dict(schema=BINDINGS,rows=[self.rows[k] for k in sorted(self.rows)],
                                       external_scope='SHA_SIZE_ROLE_ONLY; NO_LOCAL_PATHS'))


class RegistryReader:
    def __init__(self,value,store,base,*,allow_deferred=False):
        self.value=verify_sealed(value,BINDINGS);self.rows={};self.used=set()
        require(value.get('external_scope')=='SHA_SIZE_ROLE_ONLY; NO_LOCAL_PATHS'
                and isinstance(value.get('rows'),list),'AQ03_BINDINGS','Неполная типизированная привязка комплекта.')
        for r in value['rows']:
            meta={k:r[k] for k in ('role','sha256','bytes','media_type')}
            require(set(r)==set(meta)|{'id','state','file','embedded_key','recheck'}
                    and r['id']==identity(meta) and sha(r['sha256']) and type(r['bytes']) is int and r['bytes']>=0
                    and isinstance(r['role'],str) and r['role'] and isinstance(r['media_type'],str) and r['media_type']
                    and r['id'] not in self.rows,'AQ03_BINDINGS','Неполная типизированная привязка комплекта.')
            self.rows[r['id']]=r;state=r['state'];name=r['file'];k=r['embedded_key']
            if state=='EXTERNAL_REFERENCE':
                require(name is None and k is None and r['recheck']=='NOT_AVAILABLE',
                        'AQ03_BINDINGS','Внешняя привязка не должна содержать локальный путь.')
                continue
            require(state in ('PACKAGE_MEMBER','BASE_PACKAGE_REFERENCE') and isinstance(name,str)
                    and r['recheck']=='EXACT_BYTES_OR_EMBEDDED_JSON'
                    and k in (None,'source_plan','cohort'),'AQ03_BINDINGS','Неизвестная область привязки.')
            container=store if state=='PACKAGE_MEMBER' else base
            from .analysis_maria_transfer_archive import relative
            relative(name)
            if state=='BASE_PACKAGE_REFERENCE':
                require(allow_deferred or base is not None,'WAIT_BASE_PACKAGE','Нужен точный ранее принятый базовый комплект MARIA.')
            if container is None:continue
            if k:
                require(name=='analysis/report.json' and r['media_type']=='application/json'
                        and json_source_binding(container.json(name)[k])=={j:r[j] for j in ('sha256','bytes')},
                        'AQ03_BINDINGS','Подменена встроенная численная привязка.')
            else:
                require_ref(container.files,name,r['sha256'],r['bytes'])
                require((container.files[name].get('media_type') or media_type(name))==r['media_type'],
                        'AQ03_MEDIA','Неверный тип файла комплекта.')
        require([r['id'] for r in value['rows']]==sorted(self.rows) and len({(r['role'],r['sha256']) for r in value['rows']})==len(self.rows),'AQ03_BINDINGS','Не упорядочен список привязок.')

    def binding(self,b,role='AQ03_SOURCE',*,existing=False):
        if existing:
            meta=_metadata(b,role);key=identity(meta);r=self.rows.get(key)
        else:
            path=b.get('path')
            require(isinstance(path,str) and path.startswith(TOKEN) and sha(path[len(TOKEN):]),
                    'AQ03_BINDINGS','Не замкнута ссылка доказательства.')
            key=path[len(TOKEN):];r=self.rows.get(key)
            meta=_metadata(dict(b,media_type=b.get('media_type') or (r or {}).get('media_type')),role)
        require(r is not None and key==identity(meta) and (existing or b['path']==TOKEN+key),
                'AQ03_BINDINGS','Не замкнута ссылка доказательства.')
        self.used.add(key);return dict(deepcopy(b),path=TOKEN+key)

    def project_source(self,value,role='AQ03_SOURCE'):
        return _project(value,lambda b,r:self.binding(b,r,existing=True),role)

    def validate_tokens(self,value,role='AQ03_SOURCE'):
        projected=_project(value,self.binding,role)
        require(projected==value,'AQ03_BINDINGS','Изменена переносимая привязка.')
        return value

    def record(self,b):
        key=b['path'][len(TOKEN):];return self.rows[key]

    def close(self):
        require(self.used==set(self.rows),'AQ03_BINDINGS','Неиспользованный или незамкнутый источник доказательства.')


def _source_sha(original,path):
    if path is None:return json_source_binding(original)['sha256'],'CANONICAL_VALUE'
    return file_binding(path)['sha256'],'VERIFIED_LOCAL_FILE'


def put_doc(entries,name,source,value,path=None):
    verify_sealed(source);verify_sealed(value)
    h,encoding=_source_sha(source,path)
    doc=sealed(dict(schema=DOCUMENT,projection=PROJECTION,source_schema=source['schema'],
                    source_id=source['id'],source_sha256=h,source_encoding=encoding,
                    portable=value))
    dst='anatomical/'+name+'.json';entries.add_json(dst,doc,'ANATOMICAL_DOCUMENT')
    return dict(file=dst,sha256=entries.entries[dst]['meta']['sha256'],id=doc['id'],source_id=source['id'],
                portable_id=value['id'],source_schema=source['schema'])


def read_doc(store,reference,schema):
    require(set(reference)=={'file','sha256','id','source_id','portable_id','source_schema'}
            and reference['source_schema']==schema,'AQ03_DOCUMENT','Неизвестная версия доказательства.')
    require_ref(store.files,reference['file'],reference['sha256']);doc=verify_sealed(store.json(reference['file']),DOCUMENT)
    v=verify_sealed(doc['portable'],schema)
    require(doc['projection']==PROJECTION and doc['source_schema']==schema and doc['id']==reference['id']
            and doc['source_id']==reference['source_id'] and v['id']==reference['portable_id']
            and sha(doc['source_id']) and sha(doc['source_sha256'])
            and doc['source_encoding'] in ('CANONICAL_VALUE','VERIFIED_LOCAL_FILE'),
            'AQ03_DOCUMENT','Подменена редакция переносимого доказательства.')
    return v


def _project_row(row,registry,q,e):
    row=registry.project(row);row['evidence_id']=e['id']
    if row['view']:
        v=row['view'];i=sealed(dict(v['inspection'],queue_id=q['id'],evidence_id=e['id']))
        row['view']=sealed(dict(v,inspection=i))
    return row


def _comparison(fields,registry):
    """Convert only the new /2 technical comparison. The /1 writer is unchanged."""
    c=fields.get('qc_comparison')
    if c is None:return None
    rows=registry.project(c['decisions'])
    refs=[dict(scene_id=r['scene_id'],binding=registry.token(r['binding'],r['role'])) for r in c['evidence']]
    # The exact profile is already sealed in the unchanged Analysis report.
    p=c.get('profile');inline=c.get('profile_inline')
    if p:profile=dict(file=p['file'],sha256=p['sha256'])
    elif inline:profile=dict(report='analysis/report.json',key='source_plan.profiles.route_qc',value_sha256=inline['sha256'])
    else:profile=None
    return dict(c,schema='compass.analysis-qc-comparison/2',decisions=rows,evidence=refs,
                profile=profile,profile_inline=None)


def build_overlay(root,bundle,entries,base_files,report,walk,mode,baseline_report,fields=None):
    root=Path(root);folder=root/'anatomical_qc';s=bundle['scope'];p=bundle['profile'];q=bundle['queue'];a=bundle['accounting'];v=bundle['selection']
    registry=RegistryBuilder(entries,base_files,report,mode)
    scope=sealed(registry.project(s));validate_scope(scope)
    profile=registry.project(p)
    if profile['train_witness']:profile['train_witness']=sealed(profile['train_witness'])
    profile=sealed(profile);validate_profile(profile)
    docs={}
    docs['scope']=put_doc(entries,'scope',s,scope,folder/'scopes'/(s['id']+'.json'))
    docs['profile']=put_doc(entries,'profile',p,profile,folder/'profiles'/(p['id']+'.json'))
    evidences={};refs={}
    for scene,eid in sorted(q['evidence_ids'].items()):
        original=scene_record(root,q,s,p,scene)
        e=sealed(dict(registry.project(original),scope_id=scope['id'],profile_id=profile['id']))
        validate_evidence(e,scope,profile);evidences[scene]=e
        refs[scene]=put_doc(entries,'evidence/'+eid,original,e,folder/'evidence'/(eid+'.json'))
    queue=build_queue(scope,profile,evidences.values(),manual=q['manual'])
    docs['queue']=put_doc(entries,'queue',q,queue,folder/'queues'/(q['id']+'.json'))
    accounting=registry.project(a);accounting.update(queue_id=queue['id'],scope_id=scope['id'])
    for r in accounting['rows']:
        if r['evidence_id'] is not None:r['evidence_id']=evidences[r['scene_id']]['id']
    accounting=sealed(accounting);validate_accounting(accounting,queue,scope)
    docs['accounting']=put_doc(entries,'accounting',a,accounting,folder/'accounting'/(a['id']+'.json'))
    base=sealed(registry.project(v['baseline']));R.validate_baseline(base,queue,scope)
    docs['baseline']=put_doc(entries,'baseline',v['baseline'],base)
    rows=[_project_row(r,registry,queue,evidences[r['scene_id']]) for r in v['rows']]
    R._validate_rows(None,queue,scope,profile,rows,confirm=True,evidence_for=evidences.__getitem__)
    draft=dict(draft_id=R._draft_key(queue,base,accounting,v['parent_selection_id']),baseline_id=base['id'],
               baseline=base,rows=rows,parent_selection_id=v['parent_selection_id'])
    value=R._selection(queue,scope,profile,draft,accounting,v['actor'],v['confirmed_at'],v['empty_confirmed'])
    require(all(value[k]==v[k] for k in ('effective_included_scenes','effective_excluded_scenes','anatomical_excluded_scenes',
                 'geometry_requested_scenes','approval_state','owner_acceptance','target'))
            and value['summary']['channels']==v['summary']['channels'] and value['summary']['sections']==v['summary']['sections'],
            'AQ03_DOCUMENT','Изменилась численная сводка или состав при переносе.')
    docs['selection']=put_doc(entries,'selection',v,value,folder/'selections'/(v['id']+'.json'))
    docs['summary']=put_doc(entries,'selected-summary',v['summary'],value['summary'])
    docs['crosswalk']=put_doc(entries,'crosswalk',walk,walk)
    comparison=_comparison(fields,registry) if fields else None
    bindings=registry.value();entries.add_json('anatomical/bindings.json',bindings,'TYPED_BINDING_INDEX')
    transfer=sealed(dict(schema=OVERLAY,projection=PROJECTION,source_selection_id=v['id'],
        source_profile_id=v['profile_id'],source_queue_id=v['queue_id'],source_scope_id=v['scope_id'],parent_selection_id=v['parent_selection_id'],
        source_evidence_ids=q['evidence_ids'],project_id=v['project_id'],plan_id=v['plan_id'],generation_id=v['generation_id'],
        roster_id=v['roster_id'],diagnostic_target=v['target'],decision_scope=v['decision_scope'],
        baseline_report=baseline_report,source_baseline_id=v['baseline_id'],documents=docs,evidence=refs,
        bindings=dict(file='anatomical/bindings.json',sha256=entries.entries['anatomical/bindings.json']['meta']['sha256'],id=bindings['id']),
        effective_included_scenes=v['effective_included_scenes'],effective_excluded_scenes=v['effective_excluded_scenes'],
        geometry_requested_scenes=v['geometry_requested_scenes'],approval_state=v['approval_state'],owner_acceptance=v['owner_acceptance'],
        anatomy='ANATOMY_UNVERIFIED',automatic_exclusion=False,scientific_qualification=False))
    return transfer,comparison


def validate_baseline_report(pin,context,scope,selection,registry):
    verify_sealed(pin,BASELINE_REPORT)
    require(all(pin.get(k)==v for k,v in dict(project_id=scope['project_id'],plan_id=scope['plan_id'],
                cohort_id=selection['baseline']['cohort_id'],source_revision=scope['source_revision']).items())
            and pin['attachment'] in ('PINNED_AT_SELECTION','ATTACHED_TO_EXACT_LEDGER')
            and sha(pin.get('report_id')) and sha(pin.get('report_sha256')) and sha(pin.get('report_commit_sha256')),
            'AQ03_BASE_MISMATCH','Не совпал исходный численный отчёт.')
    b=selection['baseline'];r=b['report']
    if r['state']=='COMMITTED':
        require(pin['attachment']=='PINNED_AT_SELECTION' and pin['report_id']==r['report_id']
                and pin['report_sha256']==r['binding']['sha256'] and pin['report_commit_sha256']==r['commit']['sha256'],
                'AQ03_BASE_MISMATCH','Подменена закреплённая редакция отчёта.')
    else:require(pin['attachment']=='ATTACHED_TO_EXACT_LEDGER','AQ03_BASE_MISMATCH','Не совпал способ привязки исходного отчёта.')
    if context:
        p=context['report'];d=context['data']
        require(pin['report_id']==p['id'] and pin['cohort_id']==p['cohort']['id'] and pin['report_sha256']==d['report']['sha256']
                and pin['report_commit_sha256']==d['report_commit']['sha256'] and pin['source_revision']==d['source_revision'],
                'AQ03_BASE_MISMATCH','Не совпал исходный численный отчёт.')
        by={r['scene_id']:r for r in p['cohort']['scene_rows']}
        require(b['rows']==registry.project_source([by[r['scene_id']] for r in scope['roster']])
                and {k:b['cohort_binding'][k] for k in ('sha256','bytes')}==json_source_binding(p['cohort'])
                and {k:scope['source_binding'][k] for k in ('sha256','bytes')}==json_source_binding(p['source_plan']),
                'AQ03_BASE_MISMATCH','Подменена исходная выборка или план.')


def _validate_technical(c,report,store,registry):
    if not report['cohort'].get('baseline_cohort_id'):
        require(c is None,'AQ03_BASE_MISMATCH','Чужое техническое сравнение QC.');return
    require(c and c['schema']=='compass.analysis-qc-comparison/2' and c['priority_target']=='488_soma'
            and c['automatic_exclusion'] is False and c['decision_scope']=='TH_SCENE_SET_APPLIED_TO_ALL_CHANNELS'
            and c['upstream_roster_unchanged'] is True and c['profile_inline'] is None,
            'AQ03_BASE_MISMATCH','Неизвестный контракт технического QC.')
    from .analysis_maria_transfer_base import report_closure
    base,_=report_closure(store,'baseline-analysis',report['project_id'],report['plan_id'])
    for key,prefix,p in (('baseline','baseline-analysis',base),('selected','analysis',report)):
        r=c[key];require(r['report']==prefix+'/report.json' and r['report_id']==p['id'] and r['cohort_id']==p['cohort']['id'],
                         'AQ03_BASE_MISMATCH','Подменён отчёт сравнения.')
        require_ref(store.files,r['report'],r['sha256'])
    require(base['cohort']['id']==report['cohort']['baseline_cohort_id']
            and {r['scene_id'] for r in base['cohort']['scene_rows']}=={r['scene_id'] for r in report['cohort']['scene_rows']}
            and c['decisions']==registry.project_source(report['cohort']['scene_rows']),
            'AQ03_BASE_MISMATCH','Подменены технические решения или полный roster.')
    expected=[]
    for row in report['cohort']['scene_rows']:
        for item in row.get('evidence',[]):
            if item.get('binding'):
                expected.append(dict(scene_id=row['scene_id'],binding=registry.binding(item['binding'],item.get('role','AF488_REVIEW_EVIDENCE'),existing=True)))
    require(c['evidence']==expected,'AQ03_BINDINGS','Не замкнуты технические доказательства QC.')
    profile=report['source_plan']['profiles'].get('route_qc')
    if profile:
        from .analysis_xy_qc_contracts import validate_profile
        validate_profile(profile,verify_evidence=False)
        if profile['schema']=='compass.analysis-qc-profile/2':
            r=c['profile'];require(r['file']=='analysis/qc_diagnostics/profile.json','AQ03_BASE_MISMATCH','Подменён профиль технического QC.')
            require_ref(store.files,r['file'],r['sha256']);require(store.json(r['file'])==profile,'AQ03_BASE_MISMATCH','Подменён профиль технического QC.')
        else:require(c['profile']==dict(report='analysis/report.json',key='source_plan.profiles.route_qc',value_sha256=identity(profile)),
                     'AQ03_BASE_MISMATCH','Подменён профиль технического QC.')
    else:require(c['profile'] is None,'AQ03_BASE_MISMATCH','Подменён профиль технического QC.')


def validate_overlay(store,transfer,context,*,base_store=None,allow_deferred=False,comparison=None,boundary=lambda:None):
    verify_sealed(transfer,OVERLAY);docs=transfer['documents']
    require(set(docs)==set(SCHEMAS) and transfer['projection']==PROJECTION
            and transfer['decision_scope']=='SCENE_SET_APPLIED_TO_ALL_CHANNELS'
            and transfer['anatomy']=='ANATOMY_UNVERIFIED' and transfer['automatic_exclusion'] is False
            and transfer['scientific_qualification'] is False,'AQ03_DOCUMENT','Неизвестная версия анатомической редакции.')
    r=transfer['bindings'];require_ref(store.files,r['file'],r['sha256']);b=store.json(r['file'])
    require(b['id']==r['id'],'AQ03_BINDINGS','Подменён индекс доказательств.')
    registry=RegistryReader(b,store,base_store,allow_deferred=allow_deferred);values={k:read_doc(store,r,SCHEMAS[k]) for k,r in docs.items()}
    s,p,q,a,v,walk=(values[k] for k in ('scope','profile','queue','accounting','selection','crosswalk'))
    for k in ('scope','profile','accounting','selection'):registry.validate_tokens(values[k])
    validate_scope(s);validate_profile(p);evidence={}
    for scene,r in sorted(transfer['evidence'].items()):
        boundary();e=read_doc(store,r,EVIDENCE);registry.validate_tokens(e);validate_evidence(e,s,p)
        require(e['scene_id']==scene and r['source_id']==transfer['source_evidence_ids'][scene],
                'AQ03_DOCUMENT','Подменено доказательство сцены.')
        evidence[scene]=e
    require(set(transfer['source_evidence_ids'])==set(evidence)
            and build_queue(s,p,evidence.values(),manual=q['manual'],boundary=boundary)==q
            and not q['blocked'],'AQ03_DOCUMENT','Изменена очередь или неполный roster.')
    validate_accounting(a,q,s);base=R.validate_baseline(v['baseline'],q,s)
    R._validate_rows(None,q,s,p,v['rows'],confirm=True,evidence_for=evidence.__getitem__,boundary=boundary)
    draft=dict(draft_id=R._draft_key(q,base,a,v['parent_selection_id']),baseline_id=base['id'],
               baseline=base,rows=v['rows'],parent_selection_id=v['parent_selection_id'])
    require(R._selection(q,s,p,draft,a,v['actor'],v['confirmed_at'],v['empty_confirmed'])==v
            and values['summary']==v['summary'] and v['parent_selection_id']==transfer['parent_selection_id']
            and docs['selection']['source_id']==transfer['source_selection_id']
            and docs['profile']['source_id']==transfer['source_profile_id'] and docs['queue']['source_id']==transfer['source_queue_id']
            and docs['scope']['source_id']==transfer['source_scope_id']
            and docs['baseline']['source_id']==transfer['source_baseline_id'] and values['baseline']==base
            and (v['parent_selection_id'] is None or sha(v['parent_selection_id'])) and R._timestamp(v['confirmed_at']) and R.nonempty(v['actor']),
            'AQ03_DOCUMENT','Изменена подтверждённая редакция или численная сводка.')
    require(all(transfer.get(k)==v[k] for k in ('project_id','plan_id','generation_id','roster_id','effective_included_scenes',
            'effective_excluded_scenes','geometry_requested_scenes','approval_state','owner_acceptance'))
            and transfer['diagnostic_target']==v['target'],'AQ03_DOCUMENT','Подменён канал или выбранный состав.')
    validate_baseline_report(transfer['baseline_report'],context,s,v,registry)
    verify_sealed(walk,CROSSWALK)
    require(walk['project_id']==s['project_id'] and walk['plan_id']==s['plan_id'] and walk['generation_id']==s['generation_id']
            and walk['roster_id']==s['roster_id'] and walk['diagnostic_target']==s['target'] and walk['source_revision']==s['source_revision']
            and [r['scene_id'] for r in walk['scenes']]==[r['scene_id'] for r in s['roster']],
            'AQ03_BASE_MISMATCH','Не совпал полный roster поколения.')
    if context:
        from .analysis_maria_transfer_base import crosswalk
        require(walk==crosswalk(context,s),'AQ03_BASE_MISMATCH','Изменены исходные адреса сцен или масок.')
    for scene in walk['scenes']:
        boundary();e=evidence[scene['scene_id']];u=next((u for u in scene['units'] if u['source_unit_key']==scene['selected_unit_key']),None)
        require(u is not None and e['unit_key']==u['source_unit_key'] and e['source']==scene['source']==u['source']
                and e['grid']==u['mask']['grid'] and e['release']==u['release'],
                'AQ03_BASE_MISMATCH','Доказательство относится к другой исходной маске.')
        for row in [r for r in a['rows'] if r['scene_id']==scene['scene_id'] and r['state'] in ('OBSERVED','VALID_EMPTY')]:
            peer=next((u for u in scene['units'] if u['source_unit_key']==row['unit_key']),None)
            require(peer and peer['target']==row['target'] and peer['mask'] is not None,
                    'AQ03_BASE_MISMATCH','Нет исходной маски поканальной сводки.')
            for field,rf in peer['mask']['source_bindings'].items():
                matches=[b for b in row['bindings'] if b.get('role')=='MASK_'+field.upper()
                         and (b['sha256'],b['bytes'])==(rf['sha256'],rf['bytes'])]
                require(matches and all(registry.record(b)['state']!='EXTERNAL_REFERENCE' for b in matches),
                        'AQ03_BINDINGS','Не замкнута точная привязка маски или опоры.')
    if context:
        from .analysis_maria_transfer_geometry import verify_overlay_geometry
        verify_overlay_geometry(context,base_store or store,walk,a,evidence,boundary)
    if comparison is not None or context and store.manifest['schema']==FULL:
        require(context is not None,'AQ03_BASE_MISMATCH','Нет исходного технического отчёта.')
        _validate_technical(comparison,context['report'],store,registry)
    registry.close()
    for name in store.files:
        if name.startswith('anatomical/evidence-files/'):
            require(_path_free_payload(store.json(name)),'AQ03_BINDINGS','Внешняя привязка не должна содержать локальный путь.')
    referenced={r['file'] for r in docs.values()}|{r['file'] for r in transfer['evidence'].values()}|{transfer['bindings']['file']}|{r['file'] for r in registry.rows.values() if r['state']=='PACKAGE_MEMBER' and r['file'].startswith('anatomical/evidence-files/')}
    require({n for n in store.files if n.startswith('anatomical/')}==referenced,
            'AQ03_DOCUMENT','Не замкнут полный состав анатомической редакции.')
    return dict(selection=v,scope=s,profile=p,queue=q,summary=v['summary'],crosswalk=walk,bindings=b)
