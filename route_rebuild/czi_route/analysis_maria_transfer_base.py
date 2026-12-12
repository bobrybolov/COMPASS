"""Read-only exact Analysis/mask data closure used by both /2 and delta.

The legacy report is preserved byte-for-byte. Crosswalks are derived from its
frozen plan and the admitted mask index/unit commits, never from a filename
or a display/atlas coordinate alone.
"""
from __future__ import annotations

from collections import defaultdict
import hashlib
import io
import stat
import zipfile
from pathlib import PurePosixPath
import math

from .analysis_contracts import SCHEMAS, canonical, identity, require, sealed, verify_sealed
from .analysis_anatomical_qc_contracts import TARGETS, sha
from .analysis_anatomical_qc_inputs import _source, _unit_release
from .analysis_maria_transfer_archive import LEGACY, FULL, relative, media_type, cluster_npz_member, MAX_CLUSTER_NPZ

CROSSWALK='compass.maria-scene-crosswalk/1'
BASE_PIN='compass.maria-accepted-base-reference/1'
MASK_MEMBERS=('unit.json','commit.json','profile.json','runtime.json','objects.jsonl',
              'labels_core.ome.tif','observation_support.ome.tif')
SUPPORT_FILES=('input/observation_support.ome.tif',)
SOURCE_FIELDS=('labels','support','upstream','received_core_labels','received_core_support','received_objects')


def ref(files,name):
    require(name in files,'AQ03_BASE_CLOSURE','Не замкнут обязательный файл Analysis или масок.',file=name)
    v=files[name]
    return dict(file=name,sha256=v['sha256'],bytes=v['bytes'])


def require_ref(files,name,sha256,bytes_=None):
    r=ref(files,name)
    require(r['sha256']==sha256 and (bytes_ is None or r['bytes']==bytes_),
            'AQ03_BASE_CLOSURE','Не совпала контрольная сумма Analysis или маски.',file=name)
    return r


def json_source_binding(value):
    data=canonical(value)+b'\n'
    return dict(sha256=hashlib.sha256(data).hexdigest(),bytes=len(data))


def _committed_qc_fields(store,prefix,report,plan,actual):
    # Original optional P16 fields are legitimate parts of the committed
    # report. No other NPY can masquerade as a diagnostic/report attachment.
    from .analysis_xy_qc_contracts import DIAGNOSTICS,binding,execution_identity
    from .xy_volume_input import grid as acquired_grid
    from numpy import dtype,lib
    closures=dict(report.get('xy_qc_by_target',{}))
    if report.get('xy_qc_closure'):closures['488_soma']=report['xy_qc_closure']
    allowed=set();units={u['key']:u for u in plan['units']}
    for target,c in closures.items():
        require(target in TARGETS and c['schema'] in ('compass.xy-qc-report-closure/1','compass.xy-qc-report-closure/2')
                and len(c['units'])==len({r['unit_key'] for r in c['units']})
                and {r['unit_key'] for r in c['units']}=={k for k,u in units.items() if u['target']==target and u.get('logit_basis')=='YX_SINGLE'},
                'AQ03_BASE_CLOSURE','Не замкнут обязательный файл Analysis или масок.')
        for row in c['units']:
            if row['state']!='READY':
                require(row['state']=='BLOCKED' and row.get('reason'),'AQ03_BASE_CLOSURE','Не замкнут обязательный файл Analysis или масок.')
                continue
            key=row['unit_key'];expected='qc_diagnostics/'+key+'/manifest.json';name=prefix+'/'+expected
            require(row['manifest']==expected,'AQ03_BASE_CLOSURE','Не замкнут обязательный файл Analysis или масок.')
            require_ref(store.files,name,row['sha256']);doc=verify_sealed(store.json(name),DIAGNOSTICS);parent=name.rsplit('/',1)[0]+'/'
            require(doc['binding']==binding(units[key]) and doc['axes']=='ZYX' and doc['dtype']=='float32'
                    and type(doc['cellprob_threshold']) in (int,float) and math.isfinite(doc['cellprob_threshold'])
                    and doc['origin']==row['origin'] in ('ORIGINAL_INFERENCE','VERIFIED_LATE_REPLAY')
                    and doc['sigmoid_applied'] is False and set(doc['files'])=={'cellprob.npy','source.json'}
                    and store.json(parent+'commit.json')==dict(schema=DIAGNOSTICS,sha256=row['sha256']),
                    'AQ03_BASE_CLOSURE','Не замкнут обязательный файл Analysis или масок.')
            require_ref(store.files,parent+'source.json',doc['files']['source.json'])
            source=store.json(parent+'source.json');unit=units[key];g=unit['grid'];shape=(len(g['context_source_z']),*g['shape_yx'])
            if source.get('schema')=='compass.xy-qc-source/1':
                verify_sealed(source,'compass.xy-qc-source/1');p=source['provenance'];v=execution_identity(unit)
                require(source['field_sha256']==doc['files']['cellprob.npy'] and source['origin']==doc['origin']
                        and source['threshold']==doc['cellprob_threshold']
                        and all(source[k]==unit[k] for k in ('target','scene_id','project_id'))
                        and all(p[k]==v[k] for k in ('weights_sha256','preparation_sha256','inference_profile_sha256'))
                        and p['model_input_sha256']==unit['prepared_input_sha256'] and p['model_runtime']==unit['runtime']
                        and source['grid']==acquired_grid(list(shape),g['context_source_z'],g['spacing_zyx_um'],
                             [g['context_source_z'].index(z) for z in g['core_source_z']]),
                        'AQ03_BASE_CLOSURE','Не замкнут обязательный файл Analysis или масок.')
            else:
                require(source.get('schema')=='DECLARED_ANALYTICAL_XY_LOGITS_NOT_CELLPOSE'
                        and unit.get('environment_kind')=='SYNTHETIC',
                        'AQ03_BASE_CLOSURE','Не замкнут обязательный файл Analysis или масок.')
            field=parent+'cellprob.npy'
            if row.get('field_storage')=='VERIFIED_EXTERNAL':
                require(c['schema']=='compass.xy-qc-report-closure/2' and field not in actual,
                        'AQ03_BASE_CLOSURE','Не замкнут обязательный файл Analysis или масок.')
            else:
                r=require_ref(store.files,field,doc['files']['cellprob.npy'])
                # Read only the bounded NPY header, never a prediction array.
                with store.open(field) as stream:
                    version=lib.format.read_magic(stream)
                    require(version in ((1,0),(2,0)),'AQ03_MEDIA','Неверный тип файла комплекта.')
                    header=lib.format.read_array_header_1_0 if version==(1,0) else lib.format.read_array_header_2_0
                    stored_shape,_,stored_dtype=header(stream)
                    require(stored_shape==shape and stored_dtype==dtype('float32')
                            and stream.tell()+math.prod(shape)*4==r['bytes'],'AQ03_MEDIA','Неверный тип файла комплекта.')
                allowed.add(field)
    require({n for n in actual if n.endswith('.npy')}==allowed,
            'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.')


def _check_cluster_npz(store, name, model, row):
    """Verify bounded numerical GMM/scaler/PCA data, never load pickles."""
    import numpy as np

    k=model.get('K');selected=model.get('selected_features');pca=model.get('PCA_explained_variance')
    recipe=model.get('binding',{}).get('recipe',{})
    require(type(k) is int and 1<=k<=64 and isinstance(selected,list) and 1<=len(selected)<=64
            and isinstance(pca,list) and 1<=len(pca)<=min(2,len(selected))
            and type(recipe.get('K_max')) is int and k<=recipe['K_max']
            and type(recipe.get('features_max')) is int and len(selected)<=recipe['features_max']
            and row.get('K') in (None,k),
            'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.',file=name)
    f=len(selected);p=len(pca)
    shapes=dict(means=(k,f),covariances=(k,f),weights=(k,),scale_center=(f,),scale_MAD=(f,),
                PCA_components=(p,f),PCA_center=(f,),PCA_variance=(p,))
    meta=store.files[name]
    require(meta['bytes']<=MAX_CLUSTER_NPZ and meta['role'] in ('COMMITTED_ANALYSIS','BASELINE_COMMITTED_ANALYSIS'),
            'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.',file=name)
    with store.open(name) as stream:data=stream.read(MAX_CLUSTER_NPZ+1)
    require(len(data)==meta['bytes'],'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.',file=name)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries=archive.infolist()
            require(len(entries)==len(shapes) and {v.filename for v in entries}=={n+'.npy' for n in shapes}
                    and sum(v.file_size for v in entries)<=MAX_CLUSTER_NPZ,
                    'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.',file=name)
            for v in entries:
                require(not v.is_dir() and v.orig_filename==v.filename and not (v.flag_bits&1)
                        and stat.S_IFMT(v.external_attr>>16) in (0,stat.S_IFREG)
                        and v.compress_type in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED),
                        'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.',file=name)
                with archive.open(v) as stream:
                    version=np.lib.format.read_magic(stream)
                    require(version in ((1,0),(2,0)),'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.',file=name)
                    reader=np.lib.format.read_array_header_1_0 if version==(1,0) else np.lib.format.read_array_header_2_0
                    shape,_,dtype=reader(stream);expected=shapes[v.filename[:-4]];size=math.prod(expected)*8
                    require(shape==expected and dtype.kind=='f' and dtype.itemsize==8
                            and stream.tell()+size==v.file_size,
                            'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.',file=name)
                    body=stream.read(size+1)
                    require(len(body)==size and np.isfinite(np.frombuffer(body,dtype=dtype)).all(),
                            'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.',file=name)
    except (OSError,ValueError,zipfile.BadZipFile,EOFError) as error:
        require(False,'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.',file=name,reason=type(error).__name__)


def committed_cluster_arrays(store,prefix,report,actual):
    """Only an exact model declared by the report and its CLUSTER commit."""
    files=store.files;all_npz={n for n in actual if n.endswith('.npz')};allowed=set()
    for row in report.get('cluster_results',[]):
        model_id=row.get('model_id')
        if not row.get('model'):
            require(row.get('state')!='FITTED','AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.')
            continue
        require(sha(model_id) and row['model']=='models/'+model_id+'/cluster-model.json',
                'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.')
        folder=prefix+'/models/'+model_id;name=folder+'/model-arrays.npz'
        # A report may reference a failed/insufficient-support cluster with
        # no arrays; preserve that status rather than manufacture a model.
        model=verify_sealed(store.json(folder+'/cluster-model.json'),SCHEMAS['cluster'])
        require(model['id']==model_id,'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.')
        if model.get('state')!='FITTED':
            require(row.get('state')!='FITTED' and name not in all_npz,
                    'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.',file=name)
            continue
        require(cluster_npz_member(name) and name in all_npz
                and model.get('target')==row.get('target') and model.get('feature_mode')==row.get('mode')
                and model.get('scientific_qualification') is False,
                'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.',file=name)
        nested=verify_sealed(store.json(folder+'/commit.json'),'compass.analysis-commit/1')
        arrays=model.get('arrays') or {}
        require(nested['kind']=='CLUSTER' and nested['binding']==model['binding']
                and set(arrays)=={'file','sha256'} and arrays['file']=='model-arrays.npz'
                and nested['files'].get('model-arrays.npz')==arrays['sha256']
                and 'cluster-model.json' in nested['files']
                and {n for n in actual if n.startswith(folder+'/')}=={folder+'/'+relative(n) for n in nested['files']}|{folder+'/commit.json'},
                'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.',file=name)
        for n,h in nested['files'].items():require_ref(files,folder+'/'+relative(n),h)
        _check_cluster_npz(store,name,model,row);allowed.add(name)
    require(all_npz==allowed,'AQ03_MEDIA','В новый комплект не входят GT, W, веса или несогласованные бинарные файлы.')


def report_closure(store,prefix,project,plan_id):
    files=store.files
    name=prefix+'/report.json';report=verify_sealed(store.json(name),SCHEMAS['report'])
    plan=verify_sealed(report['source_plan'],SCHEMAS['plan']);cohort=verify_sealed(report['cohort'],SCHEMAS['cohort'])
    c=verify_sealed(store.json(prefix+'/commit.json'),'compass.analysis-commit/1')
    require(c['kind']=='REPORT' and c['binding']==dict(plan_id=plan_id,cohort_id=cohort['id'],ledger=identity(report['source_ledger']))
            and report['project_id']==project==plan['project_id'] and report['plan_id']==plan_id==plan['id']
            and type(report['biological_n']) is int and report['biological_n']==1
            and report['scientific_qualification'] is False and report['mask_volume_is_tissue'] is False,
            'AQ03_BASE_CLOSURE','Отчёт относится к другой исходной выборке.')
    for f,h in c['files'].items():require_ref(files,prefix+'/'+relative(f),h)
    require('report.json' in c['files'],'AQ03_BASE_CLOSURE','Нет committed исходного Analysis.')
    # A commit is exact, not a prefix. No uncommitted view of Analysis is used.
    actual={n for n in files if n.startswith(prefix+'/')}
    require(actual=={prefix+'/'+n for n in c['files']}|{prefix+'/commit.json'},
            'AQ03_BASE_CLOSURE','Изменён состав committed отчёта.')
    _committed_qc_fields(store,prefix,report,plan,actual)
    if (getattr(store,'manifest',None) or {}).get('schema')!=LEGACY:
        committed_cluster_arrays(store,prefix,report,actual)
    by={u['key']:u for u in plan['units']};ledger=report['source_ledger']['units'];measured=sum(v['state']=='DONE' for v in ledger.values())
    require(len(by)==len(plan['units']) and set(by)==set(ledger)
            and len(report['units'])==len(by) and {u['key'] for u in report['units']}==set(by)
            and report['coverage']['expected']==len(by) and report['coverage']['measured']==measured
            and report['technical_completion']==(measured==len(by)),
            'AQ03_BASE_CLOSURE','Не совпали измеренные единицы или знаменатель Analysis.')
    for row in report['units']:
        unit=by[row['key']]
        require(all(row.get(k)==unit.get(k) for k in ('scene_id','target','variant'))
                and row['state']==ledger[row['key']]['state'],
                'AQ03_BASE_CLOSURE','Подменена строка измеренного отчёта.')
    scenes={r['scene_id']:r for r in cohort['scene_rows']}
    require(len(scenes)==len(cohort['scene_rows'])
            and set(scenes)=={u['scene_id'] for u in by.values()}
            and set(cohort['included_scenes'])=={s for s,r in scenes.items() if r['decision']!='EXCLUDE'},
            'AQ03_BASE_CLOSURE','Не совпал полный состав технической выборки.')
    return report,c


def _mask_sources(store,fields,p):
    sources={};files=store.files
    for item in fields['mask_packages']:
        name=item['index'];h=item['index_sha256'];relative(name)
        require(name=='masks/'+h+'/RETURN_INDEX.json' and h not in sources
                and item['project_id']==p['project_id'],'AQ03_BASE_CLOSURE','Повтор или чужой индекс масок.')
        require_ref(files,name,h);index=store.json(name)
        require(index.get('schema') in ('compass.operator-selective-return/1','compass.xy-analysis-return/1')
                and type(index.get('complete')) is bool and index['complete']==item['declared_complete']
                and isinstance(index.get('files'),dict) and len(index['files'])<=200000,
                'AQ03_BASE_CLOSURE','Неизвестный индекс принятых масок.')
        if index['schema']=='compass.xy-analysis-return/1':
            verify_sealed(index,index['schema'])
            require(index.get('primary_scope')=='project','AQ03_BASE_CLOSURE','Для передачи нужны PROJECT-маски.')
        prefix='masks/'+h+'/';seen=set();available={}
        for n,r in index['files'].items():
            relative(n)
            from .analysis_maria_transfer_archive import name_key
            key=name_key(n);require(key not in seen,'MARIA_PACKAGE_DUPLICATE','Повтор переносимого имени файла.');seen.add(key)
            require(sha(r.get('sha256')) and type(r.get('bytes')) is int and r['bytes']>=0,
                    'AQ03_BASE_CLOSURE','Повреждён индекс принятых масок.')
            if prefix+n in files:available[n]=require_ref(files,prefix+n,r['sha256'],r['bytes'])
        source_report=store.json(prefix+'project/report.json')
        rc=store.json(prefix+'project/report-commit.json')
        require(rc.get('schema')=='compass.xy-volume-report-commit/1' and 'report.json' in rc['files'],
                'AQ03_BASE_CLOSURE','Нет committed исходного отчёта масок.')
        for n,h0 in rc['files'].items():require_ref(files,prefix+'project/'+relative(n),h0)
        pc=store.json(prefix+'project/plan-commit.json')
        require_ref(files,prefix+'project/plan.json',pc['sha256'])
        source_rows=source_report.get('rows',[])
        require(isinstance(source_rows,list) and len(source_rows)==item['expected_units']
                and len({r['key'] for r in source_rows})==len(source_rows),
                'AQ03_BASE_CLOSURE','Не совпал исходный roster масок.')
        require(source_report.get('project_id')==p['project_id']
                and source_report.get('expected_units')==item['expected_units']
                and prefix+'project/report.json' in files,
                'AQ03_BASE_CLOSURE','Чужой проект или состав масок.')
        # The return index binds these bytes; reject extra unindexed payloads.
        allowed={prefix+n for n in available}|{name}
        receipt=prefix+'RETURN_VERIFIED.json'
        if receipt in files:allowed.add(receipt)
        require({n for n in files if n.startswith(prefix)}==allowed,
                'AQ03_BASE_CLOSURE','Незарегистрированный файл возврата масок.')
        unit_by_sha=defaultdict(list)
        for n,r in available.items():
            if n.startswith('project/') and PurePosixPath(n).name=='unit.json':
                unit_by_sha[r['sha256']].append(n)
        sources[h]=dict(index=index,available=available,units=unit_by_sha,report_rows={r['key']:r for r in source_rows},prefix=prefix)
    require(sources,'AQ03_BASE_CLOSURE','Нет принятых масок проекта.')
    bygen={}
    for source in p['source_plan']['sources']:
        matched={b['sha256'] for b in source.get('evidence',[]) if b.get('sha256') in sources
                 and str(b.get('path','')).replace('\\','/').endswith('/RETURN_INDEX.json')}
        require(len(matched)==1,'AQ03_BASE_CLOSURE','Не закреплён exact индекс масок поколения.')
        bygen[source['id']]=next(iter(matched))
    require(set(bygen.values())==set(sources),'AQ03_BASE_CLOSURE','Индекс масок не относится к исходному плану.')
    return sources,bygen


def _match_binding(relative_refs,binding):
    path=str(binding['path']).replace('\\','/')
    matches=[r for name,r in relative_refs.items() if path.endswith('/'+name)
             and r['sha256']==binding['sha256'] and r['bytes']==binding['bytes']]
    require(len(matches)==1,'AQ03_BASE_CLOSURE','Не замкнута точная привязка маски или опоры.')
    return matches[0]


def _mask_unit(store,source,u,project):
    up=u.get('upstream');require(up is not None,'AQ03_BASE_CLOSURE','Не закреплён исходный unit маски.')
    avail=source['available'];candidates=source['units'].get(up['sha256'],[])
    matched=[n for n in candidates if str(up['path']).replace('\\','/').endswith('/'+n) and avail[n]['bytes']==up['bytes']]
    require(len(matched)==1,'AQ03_BASE_CLOSURE','Неоднозначный исходный unit маски.')
    n=matched[0];prefix=str(PurePosixPath(n).parent)+'/';value=store.json(avail[n]['file'])
    report_row=source['report_rows'].get(u.get('upstream_unit_key'))
    if report_row is None:
        matches=[r for r in source['report_rows'].values() if r.get('unit_sha256')==up['sha256']
                 and all(r.get(k)==u.get(k) for k in ('scene_id','target','mode','method'))]
        require(len(matches)==1,'AQ03_BASE_CLOSURE','Чужой или неполный исходный unit маски.')
        report_row=matches[0]
    require(report_row.get('unit_sha256')==up['sha256']
            and all(report_row.get(k)==u.get(k) for k in ('scene_id','target','mode','method')),
            'AQ03_BASE_CLOSURE','Исходный отчёт масок относится к другой сцене.')
    require(value.get('schema')=='compass.xy-volume-unit/1' and value.get('state')=='COMPLETE'
            and value.get('role')=='PROJECT' and value.get('project_id')==project
            and all(value.get(k)==u.get(k) for k in ('scene_id','target','mode','method'))
            and type(value.get('biological_n')) is int and value['biological_n']==1,
            'AQ03_BASE_CLOSURE','Чужой или неполный исходный unit маски.')
    from .analysis_sources import _xy_grid
    require(_xy_grid(value['grid'])==u['grid'] and value['grid']['extent']==u['extent']
            and value['binding']['profile_sha256']==u['profile_sha256'],
            'AQ03_BASE_CLOSURE','Изменилась физическая сетка или профиль принятой маски.')
    names=list(MASK_MEMBERS)
    if value['grid']['extent']=='OBSERVED_CONTEXT':names.append('labels_context.ome.tif')
    elif value['grid']['extent']!='CORE_ONLY':
        raise ValueError('unknown extent')
    for name in SUPPORT_FILES:
        if prefix+name in avail:names.append(name)
    members={}
    for name in names:
        require(prefix+name in avail,'AQ03_BASE_CLOSURE','Не замкнут обязательный член маски.',file=prefix+name)
        r=avail[prefix+name]
        if name not in ('unit.json','commit.json'):
            require(value['files'].get(name)==r['sha256'],'AQ03_BASE_CLOSURE','Не совпал pinned файл unit маски.')
        members[name]=r
    require(store.json(members['commit.json']['file'])==dict(schema=value['schema'],sha256=up['sha256']),
            'AQ03_BASE_CLOSURE','Не совпал commit исходного unit маски.')
    # Also pin exact SOURCE PLAN bindings; never infer them from a matching
    # array SHA in another field.
    refs={};local={n:r for n,r in avail.items() if n.startswith(prefix)}
    for key in SOURCE_FIELDS:
        b=u.get(key)
        if b:refs[key]=_match_binding(local,b)
    require('labels' in refs and 'upstream' in refs and ('support' in refs or 'received_core_support' in refs),
            'AQ03_BASE_CLOSURE','Нет exact меток или опоры исходной сцены.')
    return dict(unit=members['unit.json'],unit_commit=members['commit.json'],members=members,source_bindings=refs,
                support_recovery=u.get('support_recovery'),grid=u['grid'])


def base_context(store,fields,*,boundary=lambda:None):
    """Derive all admitted crosswalk unit identities from an exact base data closure."""
    require(fields.get('schema') in (LEGACY,FULL) and fields.get('report')=='analysis/report.json'
            and fields.get('upstream_cohort_immutable') is True,'AQ03_BASE_CLOSURE','Нужен полный комплект Analysis и масок.')
    p,commit=report_closure(store,'analysis',fields['project_id'],fields['plan_id'])
    require((fields['report_id'],fields['cohort_id'],fields['expected_units'],fields['measured_units'])==
            (p['id'],p['cohort']['id'],p['coverage']['expected'],p['coverage']['measured']),
            'AQ03_BASE_CLOSURE','Не совпал исходный численный отчёт.')
    sources,bygen=_mask_sources(store,fields,p);plan=p['source_plan'];ledger=p['source_ledger']['units'];rows=[]
    by={r['source_unit_key']:r for r in fields['units']}
    require(len(by)==len(fields['units'])==len(plan['units']) and set(by)=={u['key'] for u in plan['units']},
            'AQ03_BASE_CLOSURE','Не совпали исходные единицы комплекта.')
    for u in sorted(plan['units'],key=lambda u:u['key']):
        boundary();r=by[u['key']];up=u.get('upstream') or {};native=u.get('native') or {}
        require(all(r.get(k)==u.get(k) for k in ('scene_id','target','state','reason','preparation_sha256'))
                and r['upstream_sha256']==up.get('sha256') and r['source_CZI_sha256']==u.get('source_file_id')
                and r['native_scene']==(native.get('scene') or {}).get('selectors')
                and r['analysis_included']==(u['scene_id'] in p['cohort']['included_scenes']),
                'AQ03_BASE_CLOSURE','Изменена исходная карта единиц.')
        generation=u['generation_id'];h=bygen.get(generation)
        require(h is not None and u.get('role')=='PROJECT','AQ03_BASE_CLOSURE','Неизвестное поколение или роль единицы.')
        a=ledger[u['key']]
        source=None;mask=None
        if u['state']=='READY':
            require(a['state']=='DONE' and sha(a.get('commit_id')),
                    'AQ03_MEASUREMENTS','Нужны принятые измерения и маски исходного выпуска.')
            source=_source(u,plan)
            mask=_mask_unit(store,sources[h],u,p['project_id'])
        else:
            require(a['state']!='DONE','AQ03_BASE_CLOSURE','Нет маски для принятой единицы.')
        prep=native.get('preparation_manifest')
        preparation=None
        if prep:
            require(r['preparation']=='preparation/'+prep['sha256']+'.json','AQ03_BASE_CLOSURE','Изменена привязка подготовки.')
            preparation=require_ref(store.files,r['preparation'],prep['sha256'],prep['bytes'])
        else:require(r.get('preparation') is None,'AQ03_BASE_CLOSURE','Подменена привязка подготовки.')
        rows.append(dict(source_unit_key=u['key'],scene_id=u['scene_id'],target=u['target'],generation_id=generation,
                         variant=u.get('variant'),state=u['state'],reason=u.get('reason'),source=source,
                         analysis_included=r['analysis_included'],unit_measurement_commit_id=a.get('commit_id'),
                         source_index_sha256=h,release=_unit_release(u) if mask else None,mask=mask,
                         preparation=preparation,preparation_sha256=u.get('preparation_sha256')))
    # The data identity does not include the overlay, transport path, optional
    # RAW or duplicated ancillary evidence. It pins the exact numerical report,
    # accepted masks and original registrations used by the consumer.
    data=sealed(dict(schema='compass.maria-base-data-closure/1',project_id=p['project_id'],plan_id=p['plan_id'],
                     report_id=p['id'],cohort_id=p['cohort']['id'],report=ref(store.files,'analysis/report.json'),
                     report_commit=ref(store.files,'analysis/commit.json'),source_revision=identity(ledger),
                     expected_units=len(rows),measured_units=p['coverage']['measured'],units=rows))
    return dict(report=p,commit=commit,data=data,files=store.files)


def crosswalk(context,scope):
    d=context['data'];require(d['project_id']==scope['project_id'] and d['plan_id']==scope['plan_id']
                              and d['source_revision']==scope['source_revision'],
                              'AQ03_BASE_MISMATCH','Исходный комплект относится к другой редакции Analysis.')
    rows=[r for r in d['units'] if r['generation_id']==scope['generation_id']]
    require(all(r['state']=='READY' and r['mask'] is not None for r in rows),
            'AQ03_MASKS_PENDING','Для полного основания нужны принятые маски всех ожидаемых единиц поколения.')
    scenes=defaultdict(list)
    for r in rows:scenes[r['scene_id']].append(r)
    roster=[r['scene_id'] for r in scope['roster']]
    require(set(scenes)==set(roster),'AQ03_BASE_MISMATCH','Не совпал полный roster поколения.')
    out=[];real_addresses={}
    for item in scope['roster']:
        s=item['scene_id'];rs=sorted(scenes[s],key=lambda r:(r['target'],r['source_unit_key']))
        target=[r for r in rs if r['source_unit_key']==item['unit_key']]
        require(len(target)==1 and target[0]['target']==scope['target'] and target[0]['state']=='READY'
                and target[0]['release']==scope['release'],'AQ03_BASE_MISMATCH','Другая маска диагностического канала.')
        source=target[0]['source'];require(source is not None,'AQ03_BASE_CLOSURE','Нет исходного адреса сцены.')
        if scope['environment_kind']=='REAL':
            require(source['kind']=='CZI' and all(r['source']==source for r in rs if r['state']=='READY'),
                    'AQ03_MAPPING','Поканальные исходные адреса сцены не согласованы.')
            token=identity(source);require(token not in real_addresses,'AQ03_MAPPING','Две сцены имеют один исходный CZI/selector.')
            real_addresses[token]=s
        out.append(dict(scene_id=s,source=source,units=rs,selected_unit_key=item['unit_key'],
                        mapping_state='WAIT_MARIA_MAPPING'))
    return sealed(dict(schema=CROSSWALK,project_id=d['project_id'],plan_id=d['plan_id'],generation_id=scope['generation_id'],
                       roster_id=scope['roster_id'],data_closure_id=d['id'],source_revision=d['source_revision'],
                       diagnostic_target=scope['target'],scenes=out,mapping_state='WAIT_MARIA_MAPPING',
                       biological_n=1,scientific_qualification=False))


def accepted_pin(context,manifest,zip_sha256,zip_bytes):
    d=context['data']
    require(sha(zip_sha256) and type(zip_bytes) is int and zip_bytes>0,'AQ03_BASE_MISMATCH','Не закреплён точный базовый ZIP.')
    return sealed(dict(schema=BASE_PIN,manifest_id=manifest['id'],package_schema=manifest['schema'],
                       archive_sha256=zip_sha256,archive_bytes=zip_bytes,data_closure_id=d['id'],
                       project_id=d['project_id'],plan_id=d['plan_id'],report_id=d['report_id'],
                       cohort_id=d['cohort_id'],report_sha256=d['report']['sha256'],source_revision=d['source_revision'],
                       acceptance='OWNER_DECLARED; MARIA_MUST_VERIFY_ACCEPTED_BASE'))
