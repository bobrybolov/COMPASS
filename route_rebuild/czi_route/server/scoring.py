"""Server FULL8 uses the existing numerical adapter, with explicit GPU and cache."""
from pathlib import Path
import time
import numpy as np
from ..core import atomic_json,file_hash,TARGETS
from ..remote_contracts import digest,read_json,require
from ..suitability import measure_scene,_parameter_fingerprint
from ..czi import source_identity,read_scene
from ..rating import calculate_component_package
from .qualification import load_model
from ..compact_nomination import resolve_profile

def relocate_source(record,scene,path):
    """Content identity survives staging; filesystem identity belongs to its node."""
    require(file_hash(path)==record['content_sha256']==scene['source_sha256'],'SOURCE_HASH_CHANGED','Server CZI не совпал с исходной scene identity.')
    return dict(record,origin_locator_identity=record['identity'],identity=source_identity(path),path=str(path))

def execute(ctx):
    request=ctx.request['request'];require(set(request)<= {'base_checkpoint','cases'} and request.get('cases'))
    from ..scoring_requirements import load_nominations,numeric_completeness,require_frozen_profile
    for case in request['cases']:
        require_frozen_profile(case['profile'])
        load_nominations(case['profile'],case['scene'],ctx.file)
    checkpoint=ctx.file(request['base_checkpoint']);handle=[None];tick=time.monotonic();telemetry=dict(model_loads=0,resident_model_limit=1,warm_handle_hits=0,plane_seconds=[],model_load_seconds=None)
    def loader(path):
        if handle[0] is None:
            start=time.monotonic();ctx.progress(stage='LOAD_FULL_CPSAM_ON_SELECTED_GPU',completed=0,total=0)
            cache=getattr(ctx,'model_cache',{});key=('BASE_SCORING',file_hash(path),digest(ctx.request['profile']))
            if key in cache:
                handle[0]=cache[key];model,_,runtime=handle[0]
            else:
                model,runtime=load_model(path,ctx.request['profile']);handle[0]=(model,_parameter_fingerprint(model),runtime);cache[key]=handle[0]
            require(runtime==ctx.request['qualified_runtime'],'GPU_RUNTIME_CHANGED','Текущий worker runtime отличается от принятого preflight.')
            telemetry.update(model_loads=1,model_load_seconds=time.monotonic()-start,inference_tile_batch=ctx.request['profile']['inference_tile_batch'])
        else:telemetry['warm_handle_hits']+=1
        return handle[0][:2]
    all_scenes=[];outputs=[];completed=0;unscorable=[];nomination_sets=[]
    budget=ctx.request['profile'].get('native_stack_budget_bytes')
    require(type(budget) is int and budget>0,'NATIVE_STACK_BUDGET','Нужен явный серверный предел памяти нативного стека.')
    def reader(file,scene,progress=None):
        def update(done,total,message):
            ctx.boundary();ctx.progress(stage='READ_NATIVE_PLANES',completed=completed,total=total_planes,native_planes_read=done,native_planes_total=total)
        return read_scene(file,scene,maximum_bytes=budget,progress=update)
    total=sum(3*len(c['scene']['source_z']) for c in request['cases'])
    total_planes=total
    for index,case in enumerate(request['cases']):
        ctx.boundary();folder=ctx.folder/'scoring'/str(index);folder.mkdir(parents=True,exist_ok=True)
        c=dict(case);file=dict(c['file']);path=ctx.file(c['file_path'])
        file=relocate_source(file,c['scene'],path)
        profile=resolve_profile(c['profile'])
        for settings in profile['targets'].values():
            if settings.get('compact_nomination_masks'):settings['compact_nomination_masks']=str(ctx.file(settings['compact_nomination_masks']))
        if getattr(ctx,'is_batch_unit',False):
            frozen=digest(dict(case=case,unit_key=ctx.request['semantic_unit_key'],source_hash=ctx.request['source_hash'],profile_sha256=digest(ctx.request['profile']),runtime=ctx.request.get('qualified_runtime'),scoring_profile=profile))
        else:frozen=digest(dict(case=case,spec=ctx.request['spec_hash'],execution_binding=ctx.request['execution_binding'],scoring_profile=profile))
        plane_tick={}
        def hook(action,target,z,**value):
            nonlocal completed
            ctx.boundary();name=target+'-'+str(z);meta=folder/(name+'.json');arrays=folder/(name+'.npz')
            if action=='READ':
                plane_tick[(target,z)]=time.monotonic()
                if not meta.exists():return None
                stored=read_json(meta)
                require(stored['identity']==frozen and file_hash(arrays)==stored['sha256']
                        and stored.get('plane_sha256')==digest(stored['plane']),
                        'SCORING_CACHE_CHANGED','Изменился FULL8 cache.')
                with np.load(arrays,allow_pickle=False) as a:baseline=a['baseline']
                completed+=1;ctx.progress(completed=completed,total=total,committed=completed,stage='FULL8_REUSED',target=target,source_z=z)
                return dict(baseline=baseline,plane=stored['plane'])
            temporary=arrays.with_suffix('.writing.npz');np.savez_compressed(temporary,baseline=value['baseline'])
            with temporary.open('rb') as stream:__import__('os').fsync(stream.fileno())
            temporary.replace(arrays)
            atomic_json(meta,dict(identity=frozen,sha256=file_hash(arrays),plane=value['plane'],plane_sha256=digest(value['plane'])))
            telemetry['plane_seconds'].append(dict(target=target,source_z=z,seconds=time.monotonic()-plane_tick[(target,z)]))
            completed+=1;ctx.checkpoint(dict(schema='compass.remote-scoring-checkpoint/1',completed=completed,total=total,spec_hash=ctx.request['spec_hash']))
            ctx.progress(completed=completed,total=total,committed=completed,stage='FULL8_PLANE_COMMITTED',target=target,source_z=z)
        result=measure_scene(dict(file=file,scene=c['scene'],profile=profile,checkpoint=str(checkpoint),window=c.get('window')),
                             folder,model_loader=loader,plane_hook=hook,allow_unscorable=True,scene_reader=reader,boundary=ctx.boundary)
        unscorable.extend(dict(scene=c['scene']['id'],target=t,reason=r) for t,r in result['unscorable_targets'].items())
        all_scenes.extend(result['component_package']['scenes']);outputs.append(ctx.output(Path(result['prelabels']['path'])))
        outputs.extend(ctx.output(folder/name) for name in result['compact_nomination_files'])
        resolved=folder/'scoring-profile.json';atomic_json(resolved,result['resolved_scoring_profile']);outputs.append(ctx.output(resolved))
        nomination_sets.append(dict(scene_key=c['scene']['id'],root=str(folder.relative_to(ctx.folder)),
            scoring_profile=str(resolved.relative_to(ctx.folder)),files=result['compact_nomination_files']))
    package=dict(schema='czi-route.components/1',scenes=all_scenes)
    deferred=getattr(ctx,'is_batch_unit',False)
    rating=dict(rows=[],aggregation='DEFERRED_TO_FULL_BATCH_ROSTER') if deferred else calculate_component_package(package)
    telemetry['total_seconds']=time.monotonic()-tick
    telemetry_path=ctx.folder/'performance.json';atomic_json(telemetry_path,telemetry);outputs.append(ctx.output(telemetry_path))
    values=[('components.json',package)] if deferred else [('components.json',package),('rating.json',rating)]
    for name,value in values:
        path=ctx.folder/name;atomic_json(path,value);outputs.append(ctx.output(path))
    return dict(schema='compass.remote-result/1',operation='SUITABILITY_RANK3',environment_kind='REAL',
                execution_scope='FULL8_RANK3_PRELIMINARY_UNQUALIFIED',rating_rows=rating['rows'],
                scientific_qualification=False,quality_metrics=None,output_files=outputs,
                completed=completed,total=total,unscorable=unscorable,completeness='PARTIAL_NOT_SCORABLE' if unscorable else 'FULL_DECLARED_ROSTER',
                actual_parameter_hash=handle[0][1] if handle[0] else None,component_package=package,
                compact_nomination_sets=nomination_sets,
                rating_completeness=None if deferred else numeric_completeness(rating['rows'],3*len(request['cases'])))
