"""Analysis consumer for indexed mask returns, independent of full native closure.

Only consumed files are verified here. The original native unit reader remains
strict; absent images, weights and graph diagnostics are never manufactured.
"""
from __future__ import annotations
import hashlib,io,json,re
from pathlib import Path,PurePosixPath
import numpy as np
import tifffile
from .analysis_contracts import read,require,file_binding,file_hash,identity,check_binding,TARGETS
SCHEMA='compass.operator-selective-return/1'
NATIVE_SCHEMA='compass.xy-analysis-return/1'
RETURN_SCHEMAS=(SCHEMA,NATIVE_SCHEMA)
MANDATORY=('unit.json','commit.json','profile.json','runtime.json','objects.jsonl','labels_core.ome.tif','observation_support.ome.tif')
NATIVE_FILES={'profile.json','runtime.json','diagnostics.json','objects.jsonl','nodes.json','candidates.json','labels_core.ome.tif','observation_support.ome.tif','image.ome.tif','labels_context.ome.tif','input/input.json','input/commit.json','input/labels.ome.tif','input/image.ome.tif','input/observation_support.ome.tif'}
NATIVE_FILES|={'qc_diagnostics/'+n for n in ('manifest.json','commit.json','cellprob.npy','source.json')}
_support_proofs={}

def relative(name):
    require(isinstance(name,str) and name and len(name)<=2048 and '\\' not in name and ':' not in name,'ANALYSIS_RETURN_PATH','Недопустимый путь возврата.')
    p=PurePosixPath(name);require(not p.is_absolute() and all(v not in ('','.','..') for v in name.split('/')),'ANALYSIS_RETURN_PATH','Выход за пределы возврата.');return name

def find_index(source):
    source=Path(source).expanduser().resolve()
    for root in [source if source.is_dir() else source.parent,*list(source.parents)[:9]]:
        marker=root/'RETURN_INDEX.json'
        if marker.is_file() and marker.stat().st_size<=64*1024**2:
            if read(marker).get('schema') in RETURN_SCHEMAS:return marker
    return None

class Package:
    def __init__(self,index_path):
        self.index_path=Path(index_path).resolve();self.root=self.index_path.parent;self.index=read(self.index_path);self.evidence={};self.bindings={}
        v=self.index;require(v.get('schema') in RETURN_SCHEMAS and isinstance(v.get('files'),dict) and type(v.get('complete')) is bool and len(v['files'])<=200000,'ANALYSIS_RETURN_SCHEMA','Неизвестный индекс возврата.')
        self.native=v['schema']==NATIVE_SCHEMA
        if self.native:
            from .analysis_contracts import verify_sealed
            verify_sealed(v,NATIVE_SCHEMA)
            require(v.get('primary_scope') in ('project','check') and v.get('native_full_offline_reopen') is True,'ANALYSIS_RETURN_SCHEMA','Неизвестная область полного XY-архива.')
        require(re.fullmatch('[0-9a-f]{64}',str(v.get('source_hash',''))),'ANALYSIS_RETURN_IDENTITY','Нет исходной версии сервера.')
        self.remote={}
        for n,row in v['files'].items():
            relative(n);require(isinstance(row,dict) and type(row.get('bytes')) is int and row['bytes']>=0 and re.fullmatch('[0-9a-f]{64}',str(row.get('sha256',''))),'ANALYSIS_RETURN_INDEX','Некорректная запись индекса.')
            remote=relative(row.get('remote'));require(remote not in self.remote,'ANALYSIS_RETURN_DUPLICATE','Одному серверному файлу соответствуют разные локальные пути.');self.remote[remote]=n
        self.evidence['index']=file_binding(self.index_path)
        receipt=self.root/'RETURN_VERIFIED.json'
        if receipt.exists():
            self._safe('RETURN_VERIFIED.json');r=read(receipt)
            require(r.get('index_sha256')==self.evidence['index']['sha256'] and r.get('source_hash')==v['source_hash'],'ANALYSIS_RETURN_RECEIPT','Квитанция относится к другой версии возврата.')
            self.evidence['receiver_receipt']=file_binding(receipt)

    def _safe(self,name):
        relative(name);p=self.root
        for part in PurePosixPath(name).parts:
            p=p/part;require(not p.is_symlink(),'ANALYSIS_RETURN_PATH','Symlink в пакете возврата не разрешён.')
        require(p.resolve().is_relative_to(self.root),'ANALYSIS_RETURN_PATH','Выход за пределы пакета.');return p

    def checked(self,name):
        name=relative(name);row=self.index['files'].get(name);require(row,'ANALYSIS_RETURN_UNINDEXED','Файл не зарегистрирован в индексе.',file=name)
        p=self._safe(name);require(p.is_file(),'ANALYSIS_RETURN_INCOMPLETE','Ещё не получен необходимый файл.',file=name)
        b=file_binding(p);require(b['bytes']==row['bytes'] and b['sha256']==row['sha256'],'ANALYSIS_RETURN_CHANGED','Изменён файл полученного результата.',file=name)
        self.bindings[name]=b;return p

    def metadata(self,name):
        p=self.checked(name);require(p.stat().st_size<=64*1024**2,'ANALYSIS_RETURN_BUDGET','Metadata превышает бюджет.');return read(p)

    def report(self,scope):
        prefix=scope+'/';v=self.metadata(prefix+'report.json');p=self.metadata(prefix+'plan.json');pc=self.metadata(prefix+'plan-commit.json');c=self.metadata(prefix+'report-commit.json')
        require(v.get('schema')=='compass.xy-volume-report/1' and p.get('schema')=='compass.xy-volume-plan/1' and c.get('schema')=='compass.xy-volume-report-commit/1','ANALYSIS_RETURN_REPORT','Неизвестный отчёт.')
        require(pc==dict(sha256=self.bindings[prefix+'plan.json']['sha256']) and v['plan_sha256']==pc['sha256'],'ANALYSIS_RETURN_PLAN','Изменён frozen roster.')
        require(set(c['files'])=={'report.json','report.csv','report-summary.csv','report.html'},'ANALYSIS_RETURN_REPORT','Неполная closure отчёта.')
        for n,h in c['files'].items():require(file_binding(self.checked(prefix+relative(n)))['sha256']==h,'ANALYSIS_RETURN_REPORT','Отчёт и commit различаются.')
        require(isinstance(v['project_id'],str) and v['project_id'] and v['project_id']==p['project_id'] and v['scope']==p['scope']==scope.upper() and type(v['biological_n']) is int and type(p['biological_n']) is int and v['biological_n']==p['biological_n']==1 and v['environment_kind']==p['environment_kind'],'ANALYSIS_RETURN_PROJECT','Различаются project/role/geometry source.')
        planned={r['key']:r for r in p['units']};rows=v['rows'];require(len(planned)==len(p['units'])==len(rows)==v['expected_units'] and {r['key'] for r in rows}==set(planned),'ANALYSIS_RETURN_ROSTER','Изменён ожидаемый состав.')
        require(v['completed_units']==sum(bool(r.get('unit')) and r['state']!='PARTIAL_SOLUTION' for r in rows),'ANALYSIS_RETURN_ROSTER','Не согласован completed denominator.')
        for row in rows:
            old=planned[row['key']];require(all(row[k]==old[k] for k in ('scene_id','target','mode','method')),'ANALYSIS_RETURN_ROSTER','Подменена строка frozen roster.')
        self.evidence[scope+'_report']=self.bindings[prefix+'report.json'];self.evidence[scope+'_plan']=self.bindings[prefix+'plan.json'];self.evidence[scope+'_commit']=self.bindings[prefix+'report-commit.json'];self.evidence[scope+'_plan_commit']=self.bindings[prefix+'plan-commit.json']
        return v,p

def recover_support(proof):
    """Recreate bytes only when the advertised source SHA proves exact equality."""
    require(proof.get('schema')=='compass.analysis-received-support/1' and proof.get('encoding')=='OME_UUID_DEFLATE_UINT8_RECTANGLE_V1','ANALYSIS_RETURN_SUPPORT','Неизвестное доказательство поддержки.')
    shape=proof.get('shape_zyx');require(isinstance(shape,list) and len(shape)==3 and all(type(n) is int and n>0 for n in shape) and int(np.prod(shape))<=32*1024**2,'ANALYSIS_RETURN_BUDGET','Поддержка превышает acquired-grid budget.')
    expected=proof.get('sha256');require(re.fullmatch('[0-9a-f]{64}',str(expected)),'ANALYSIS_RETURN_SUPPORT','Нет SHA исходной поддержки.')
    array=np.ones(shape,np.uint8);key=(tuple(shape),expected)
    if key not in _support_proofs:
        from .xy_volume_input import ome_metadata
        buffer=io.BytesIO();tifffile.imwrite(buffer,array,ome=True,metadata=ome_metadata(array),photometric='minisblack',compression='deflate')
        require(hashlib.sha256(buffer.getvalue()).hexdigest()==expected,'ANALYSIS_RETURN_SUPPORT','Контекстная поддержка не восстановлена побайтово; ones не подставлены.')
        if len(_support_proofs)>=128:_support_proofs.clear()
        _support_proofs[key]=True
    return array

def _stack(binding,shape,dtype):
    path=check_binding(binding)
    with tifffile.TiffFile(path) as f:
        require(len(f.series)==1 and f.series[0].shape in (tuple(shape),tuple(shape[1:]) if shape[0]==1 else tuple(shape)) and f.series[0].dtype==np.dtype(dtype),'ANALYSIS_RETURN_TIFF_GRID','TIFF header отличается от frozen grid; массив не загружен.')
        array=f.series[0].asarray()
    return array[None] if array.ndim==2 else array

def load_arrays(unit):
    support=recover_support(unit['support_recovery']);g=unit['grid'];from .analysis_geometry import validate
    labels=_stack(unit['labels'],support.shape,np.uint32);validate(labels,support,g)
    inds=[g['context_source_z'].index(z) for z in g['core_source_z']]
    shape=(len(inds),*labels.shape[1:]);core=_stack(unit['received_core_labels'],shape,np.uint32);observed=_stack(unit['received_core_support'],shape,np.uint8)
    require(core.dtype==np.uint32 and np.array_equal(labels[inds],core) and observed.shape==core.shape and np.all(observed==1),'ANALYSIS_RETURN_CORE','Core/support не согласованы с контекстом.')
    ids,counts=np.unique(labels,return_counts=True);core_ids,core_counts=np.unique(core,return_counts=True);context_count={int(i):int(n) for i,n in zip(ids,counts) if i};core_count={int(i):int(n) for i,n in zip(core_ids,core_counts) if i}
    table=check_binding(unit['received_objects']);rows=[]
    with table.open() as stream:
        for line in stream:
            if line.strip():rows.append(json.loads(line,parse_constant=lambda x:(_ for _ in ()).throw(ValueError(x))))
    require(len(core_count)==unit['expected_object_count'] and len(rows)==len(context_count) and {r['global_id'] for r in rows}==set(context_count),'ANALYSIS_RETURN_OBJECTS','Не совпали global IDs и upstream count.')
    require(all(type(r['global_id']) is int and type(r['voxels_context']) is int and type(r['voxels_core']) is int and type(r['halo_only']) is bool and r['voxels_context']==context_count[r['global_id']] and r['voxels_core']==core_count.get(r['global_id'],0) and r['halo_only']==(r['global_id'] not in core_count) for r in rows),'ANALYSIS_RETURN_OBJECTS','Не совпала таблица объектов с масками.')
    return labels,support

def native_unit(pack,row,local,path,u):
    from .analysis_sources import _xy_unit
    from .xy_volume_acceptance import strict_unit,analysis_payload

    folder=PurePosixPath(local).parent
    bindings=[]
    for name,h in u['files'].items():
        item=str(folder/name);pack.checked(item);b=pack.bindings[item]
        require(b['sha256']==h,'ANALYSIS_RETURN_UNIT','Файл архива отличается от native unit.',file=name)
        bindings.append(b)
    commit=str(folder/'commit.json');pack.checked(commit);bindings.append(pack.bindings[commit])
    verified=strict_unit(path)
    payload=analysis_payload(path,verified)
    require(payload==pack.index['payloads'].get(row['key']),'ANALYSIS_RETURN_UNIT','Статус W/logits расходится с содержимым архива.')
    result=_xy_unit(path,verified)
    require(verified['grid']==row['grid'] and verified['binding']['input_sha256']==row['input_sha256']
            and result['profile_sha256']==row['profile_sha256'] and result['prepared_input_sha256']==row['model_input_sha256']
            and result['runtime']==row['model_runtime'],'ANALYSIS_RETURN_BINDING','Архивный объём относится к другому входу или профилю.')
    result.update(source_files=bindings,received_payload=payload)
    return result

def resolve(source,*,progress=lambda **kw:None):
    """Return descriptor ingredients; analysis_sources owns final native bindings."""
    from .analysis_sources import _descriptor,_xy_grid
    from .xy_volume_profiles import validate as validate_profile
    from .xy_volume_input import grid as canonical_grid
    from .remote_contracts import digest
    source=Path(source).resolve();marker=find_index(source);require(marker,'ANALYSIS_RETURN_SCHEMA','Нет индекса полученного пакета.');pack=Package(marker)
    scope=pack.index['primary_scope'] if pack.native else 'check' if source.name=='report.json' and source.parent.name=='check' else 'project'
    report,plan=pack.report(scope);project=report['project_id'];upstream=dict(xy_report=report);origin=report.get('model_origin');models={}
    if pack.native:
        from .xy_volume_return import payload_coverage
        require(source==marker or source==pack.root or source.is_relative_to(pack.root/scope),
                'ANALYSIS_RETURN_SCOPE','Откройте корень архива или результат его основной области.')
        expected={r['key'] for r in report['rows'] if r.get('unit') and r['state']!='PARTIAL_SOLUTION'}
        require(pack.index['project_id']==project and set(pack.index['payloads'])==expected and pack.index['complete']==(len(expected)==report['expected_units'])
                and pack.index['analysis_payload']==payload_coverage(report['rows'],pack.index['payloads']),
                'ANALYSIS_RETURN_ROSTER','Индекс W/logits не совпадает с составом отчёта.')
    if origin:
        value=pack.metadata(scope+'/model-origin.json');require(value==origin and pack.bindings[scope+'/model-origin.json']['sha256']==plan['model_origin_sha256'],'ANALYSIS_RETURN_MODEL','Изменён model-origin.')
        pack.evidence['model_origin']=pack.bindings[scope+'/model-origin.json'];upstream['training']=[]
        for n,h in value['files'].items():
            parts=PurePosixPath(relative(n)).parts;require(len(parts)==3 and parts[0]=='model-evidence' and parts[1] in TARGETS,'ANALYSIS_RETURN_MODEL','Чужой target model origin.')
            name=scope+'/'+n if pack.native else 'models/'+parts[1]+'/'+parts[2]
            meta=pack.metadata(name);b=pack.bindings[name];require(b['sha256']==h,'ANALYSIS_RETURN_MODEL','Получены другие model metadata.');pack.evidence[name]=b
            if parts[2]=='model_manifest.json':models[parts[1]]=meta
            if parts[2] in ('training-report.json','selection.json','model_manifest.json'):upstream['training'].append(dict(file=n,sha256=h,value=meta))
    images={}
    if 'PROJECT_IMAGES.json' in pack.index['files']:
        v=pack.metadata('PROJECT_IMAGES.json');require(v.get('schema')=='compass.operator-imported-W-images/1' and v['project_id']==project,'ANALYSIS_RETURN_PREPARATION','Чужая подготовка проекта.');images={(r['scene_id'],r['target']):r for r in v['rows']};require(len(images)==len(v['rows']),'ANALYSIS_RETURN_PREPARATION','Повтор источника W.');pack.evidence['prepared_sources']=pack.bindings['PROJECT_IMAGES.json']
    rows=[];chosen=source.name=='unit.json'
    for i,row in enumerate(report['rows']):
        progress(stage='VERIFY_RECEIVED_MASKS',completed=i,total=len(report['rows']))
        if row.get('unit'):
            remote=scope+'/'+relative(row['unit']);local=pack.remote.get(remote)
            if chosen and (not local or pack.root/local!=source):continue
        elif chosen:continue
        kwargs=dict(state='MISSING',reason=row.get('reason') or row['state'],mode=row['mode'],method=row['method'],upstream_unit_key=row['key'],profile_sha256=row.get('profile_sha256'),role=scope.upper(),route='SLICE_2D_STITCH_ANISOTROPIC',environment_kind=report['environment_kind'])
        if row.get('unit') and row['state']!='PARTIAL_SOLUTION':
            require(local,'ANALYSIS_RETURN_INCOMPLETE','В индексе нет ожидаемого native unit.',key=row['key']);path=pack.checked(local);u=read(path);folder=PurePosixPath(local).parent
            require(pack.bindings[local]['sha256']==row['unit_sha256'] and u.get('schema')=='compass.xy-volume-unit/1' and u['state']=='COMPLETE' and type(u['biological_n']) is int and u['biological_n']==1 and type(u['object_count_core']) is int and u['object_count_core']>=0 and u['project_id']==project and all(u[k]==row[k] for k in ('scene_id','target','mode','method')) and u['role']==scope.upper() and u['environment_kind']==report['environment_kind'],'ANALYSIS_RETURN_UNIT','Чужой или неполный unit.')
            require(set(u['files'])<=NATIVE_FILES and set(MANDATORY)-{'unit.json','commit.json'}<=set(u['files']),'ANALYSIS_RETURN_UNIT','Неизвестная closure native unit.')
            if pack.native:
                kwargs.update(native_unit(pack,row,local,path,u),state='READY',reason=None)
                rows.append(_descriptor(project,row['scene_id'],row['target'],row['mode']+'|'+row['method']+'|'+str(row.get('profile_sha256','MISSING')),'XY',**kwargs))
                continue
            required=[*MANDATORY,*(['labels_context.ome.tif'] if u['grid']['extent']=='OBSERVED_CONTEXT' else [])];bindings={}
            for n in required:
                p=pack.checked(str(folder/n));bindings[n]=file_binding(p)
                if n not in ('unit.json','commit.json'):require(bindings[n]['sha256']==u['files'][n],'ANALYSIS_RETURN_UNIT','Изменён native файл.',file=n)
            commit=read(Path(bindings['commit.json']['path']));require(commit==dict(schema='compass.xy-volume-unit/1',sha256=row['unit_sha256']),'ANALYSIS_RETURN_UNIT','Commit относится к другой unit.')
            prof=read(Path(bindings['profile.json']['path']));runtime=read(Path(bindings['runtime.json']['path']));validate_profile(prof)
            require(prof['method']==u['method'] and digest(prof)==u['binding']['profile_sha256']==row['profile_sha256'] and digest(runtime)==u['binding']['runtime_sha256'] and u['binding']['input_sha256']==row['input_sha256'] and not u['binding'].get('calibration_only'),'ANALYSIS_RETURN_BINDING','Различаются native bindings.')
            g=u['grid'];require(g==canonical_grid(g['shape_zyx'],g['source_z'],g['spacing_zyx_um'],g['core_indices']) and g==row['grid'],'ANALYSIS_RETURN_GRID','Подменена physical/acquired grid.')
            proof=dict(schema='compass.analysis-received-support/1',encoding='OME_UUID_DEFLATE_UINT8_RECTANGLE_V1',shape_zyx=g['shape_zyx'],sha256=u['files'].get('input/observation_support.ome.tif'))
            model=models.get(row['target']);weights=(origin or {}).get('BASE_weights_sha256') if row['mode']=='BASE' else model.get('sha256') if model else None
            if model and row['mode']!='BASE':require(model['target']==row['target'] and model['mode']==row['mode'] and model.get('CHECK_used') is False,'ANALYSIS_RETURN_MODEL','Модель другого канала/режима либо CHECK использован для обучения.')
            kwargs.update(state='READY',reason=None,expected_object_count=u['object_count_core'],grid=_xy_grid(g),labels=bindings['labels_context.ome.tif' if g['extent']=='OBSERVED_CONTEXT' else 'labels_core.ome.tif'],support=None,support_recovery=proof,received_core_labels=bindings['labels_core.ome.tif'],received_core_support=bindings['observation_support.ome.tif'],received_objects=bindings['objects.jsonl'],upstream=bindings['unit.json'],source_files=[v for n,v in bindings.items() if n!='labels_context.ome.tif'],extent=g['extent'],model_sha256=weights,prepared_input_sha256=row.get('model_input_sha256'),preparation_sha256=None,runtime=row.get('model_runtime'),assembly_diagnostics=None,logit_basis='YX_SINGLE',observed_support_authority='EXACT_SHA_RECOVERED_NATIVE_RECTANGLE',received_subset=dict(schema='compass.analysis-received-subset/1',verification='ANALYSIS_CONSUMED_SUBSET',native_complete_closure=False,working_image='NOT_RETURNED',native_raw='REQUIRES_REGISTERED_ORIGINAL_CZI',graph='NOT_RETURNED',source_hash=pack.index['source_hash']))
            image=images.get((row['scene_id'],row['target']))
            if image:
                require(image['context_source_z']==kwargs['grid']['context_source_z'] and image['core_source_z']==kwargs['grid']['core_source_z'],'ANALYSIS_RETURN_PREPARATION','W/source Z не совпадают.');kwargs.update(preparation_sha256=image['preparation_sha256'],source_file_id=image['source_sha256'])
            if 'qc_diagnostics/manifest.json' in u['files']:
                # The independent neutral manifest is mandatory for this new
                # subset. Do not trust provenance copied only from diagnostics.
                for n in ('input/input.json','input/commit.json'):
                    q=pack.checked(str(folder/n));require(file_hash(q)==u['files'][n],'QC_DIAGNOSTICS_BINDING','Нет исходного нейтрального manifest.');bindings[n]=file_binding(q)
                neutral=read(check_binding(bindings['input/input.json']));proof=read(check_binding(bindings['input/commit.json']))
                require(neutral.get('schema')=='compass.xy-volume-input/1' and bindings['input/input.json']['sha256']==u['binding']['input_sha256']
                    and proof==dict(schema='compass.xy-volume-input-commit/1',sha256=u['binding']['input_sha256'])
                    and all(neutral[k]==u[k] for k in ('project_id','scene_id','target','grid','role','environment_kind')),
                    'QC_DIAGNOSTICS_BINDING','Чужой input manifest.')
                provenance=neutral['provenance']
                require(provenance['weights_sha256']==weights and provenance['model_input_sha256']==kwargs['prepared_input_sha256']
                    and provenance['model_runtime']==kwargs['runtime']
                    and (kwargs['preparation_sha256'] is None or provenance['preparation_sha256']==kwargs['preparation_sha256']),
                    'QC_DIAGNOSTICS_BINDING','Не совпали weights/W/runtime подготовки.')
                for n in sorted(n for n in u['files'] if n.startswith('qc_diagnostics/')):
                    q=pack.checked(str(folder/n));require(file_hash(q)==u['files'][n],'QC_DIAGNOSTICS_CHANGED','Изменён возврат QC.');bindings[n]=file_binding(q)
                manifest=read(check_binding(bindings['qc_diagnostics/manifest.json']))
                claimed=manifest['binding'];require(claimed['project_id']==project and claimed['scene_id']==row['scene_id'] and claimed['target']==row['target'] and claimed['labels_sha256']==kwargs['labels']['sha256'] and claimed['grid']==kwargs['grid'] and claimed['variant']['weights_sha256']==weights,'QC_DIAGNOSTICS_BINDING','Чужая диагностика в возврате.')
                expected_contract=identity(dict(dtype='float32',axes='ZYX',normalization='EXPLICIT_PROJECT_W'))
                require(claimed['variant']['inference_profile_sha256']==provenance['inference_profile_sha256']
                    and claimed['variant']['model_input_contract_sha256']==expected_contract,'QC_DIAGNOSTICS_BINDING','Чужой inference contract.')
                kwargs['qc_diagnostics']=bindings['qc_diagnostics/manifest.json']
                kwargs['inference_profile_sha256']=provenance['inference_profile_sha256'];kwargs['preparation_sha256']=provenance['preparation_sha256']
                kwargs['model_input_contract_sha256']=expected_contract
                kwargs['source_files'].extend(v for n,v in bindings.items() if n.startswith(('qc_diagnostics/','input/')))
            load_arrays(kwargs)
        rows.append(_descriptor(project,row['scene_id'],row['target'],row['mode']+'|'+row['method']+'|'+str(row.get('profile_sha256','MISSING')),'XY' if pack.native else 'XY_RETURN',**kwargs))
    require(rows,'ANALYSIS_RETURN_UNIT','В пакете нет выбранной unit.')
    if scope=='project' and 'check/report.json' in pack.index['files']:
        checked,check_plan=pack.report('check')
        require(checked['project_id']==project,'ANALYSIS_RETURN_PROJECT','CHECK другого проекта.')
        upstream['CHECK_reports']=[checked]
        if pack.native:
            selection_sha=plan.get('assembly_selection',{}).get('sha256')
            require(selection_sha and checked['environment_kind']==report['environment_kind']
                    and check_plan.get('assembly_selection',{}).get('sha256')==selection_sha,
                    'ANALYSIS_RETURN_SELECTION','CHECK относится к другой среде или заморозке сборки.')
            name='check/xy-check-abc.json'
            if name in pack.index['files']:
                from .xy_check_abc import validate
                abc=validate(pack.metadata(name))
                require(abc['project_id']==project and abc['environment']==report['environment_kind']
                        and set(abc['targets'])=={r['target'] for r in checked['rows']}
                        and abc['source_reports']['W']==pack.bindings['check/report.json']['sha256'],
                        'XY_ABC_SCOPE','Сравнение A/B/C относится к другому CHECK.')
                upstream['xy_check_abc']=pack.bindings[name];pack.evidence['xy_check_abc']=pack.bindings[name]
    selection=plan.get('assembly_selection') if pack.native else None
    upstream.update(recovered_selection(pack,report,project,selection=selection))
    upstream['received_package']=dict(schema=pack.index['schema'],index_sha256=pack.evidence['index']['sha256'],declared_complete=pack.index['complete'],
                                      verification_scope='NATIVE_XY_UNITS' if pack.native else 'ANALYSIS_CONSUMED_SUBSET',native_full_offline_reopen=pack.native,
                                      missing_graph_reason=None if pack.native else 'ASSEMBLY_DIAGNOSTICS_NOT_RETURNED')
    progress(stage='VERIFY_RECEIVED_MASKS',completed=len(report['rows']),total=len(report['rows']))
    return dict(project_id=project,rows=rows,upstream=upstream,evidence=list(pack.evidence.values()),source_path=str(source if chosen or scope=='check' else marker))


def recovered_selection(pack,report,project,*,selection=None):
    """Exact indexed continuation; diagnostics do not re-read mask arrays."""
    upstream={}
    from .xy_volume_selection import read_set,read_report as read_selection
    if pack.native and not selection:return upstream
    pinned=report['scope'].lower()+'/'+relative(selection['file']) if selection else None
    names=[pinned] if pinned else [n for n in pack.index['files'] if n.endswith('/frozen/selected-set.json')]
    sets=[]
    for name in names:
        value=pack.metadata(name);base=PurePosixPath(name).parent
        if pinned:
            require(pack.bindings[name]['sha256']==selection['sha256'] and value['project_id']==project,
                    'ANALYSIS_RETURN_SELECTION','Подменён закреплённый комплект сборки.')
        if value.get('project_id')!=project:continue
        for selected in value.get('selected',{}).values():
            for file in (selected['profile_file'],selected['selection_file']):pack.metadata(str(base/file))
            pack.metadata(str(base/PurePosixPath(selected['selection_file']).parent/'method-report-commit.json'))
        pack.metadata(str(base/'selected-set-commit.json'))
        value=read_set(pack.root/name)
        if pinned:
            from .remote_contracts import digest
            for r in report['rows']:
                choice=value['selected'].get(r['target'])
                require(choice and r['method']==choice['method']
                        and (not r.get('profile_sha256') or r['profile_sha256']==digest(read(pack.root/base/choice['profile_file']))),
                        'ANALYSIS_RETURN_SELECTION','Архивный объём не соответствует замороженной сборке.')
            sets.append((name,value))
        elif all(not r.get('unit') or r['target'] not in value['selected'] or
               r.get('profile_sha256')==value['selected'][r['target']]['profile_sha256']
               for r in report['rows']):sets.append((name,value))
    require(len(sets)<=1,'ANALYSIS_RETURN_SELECTION','Несколько совместимых frozen sets; требуется явный выбор источника.')
    if sets:
        name,value=sets[0];upstream['frozen_assembly_set']=value
        upstream['method_selection']=[read_selection(pack.root/PurePosixPath(name).parent/r['selection_file']) for r in value['selected'].values()]
        pack.evidence['frozen_set']=pack.bindings[name]
    return upstream
