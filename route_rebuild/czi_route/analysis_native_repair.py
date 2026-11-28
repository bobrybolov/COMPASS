"""Addressed successor: retain authenticated CORE, recalculate named RAW boxes.

Old source is parsed as data, never imported. Its numerical CORE must have the
same AST and dependencies; changed status/presentation readers are explicit.
"""
import ast,copy,shutil
from pathlib import Path
from .analysis_contracts import *

SCHEMA='compass.analysis-native-domain-repair/1'
PROFILE_KEY='native_domain_repair'
IGNORED_FUNCTIONS={'analysis_native.py':{'measure_domain_signals'},'analysis.py':{'create_analysis','_read_run_status','control','read_run','read_run_summary'},'analysis_contracts.py':{'snapshot_freshness'}}
POSTPROCESSING={'analysis_cohorts.py','analysis_contrasts.py','analysis_maria_package.py','analysis_model_pairs.py','analysis_planning.py','analysis_table_presentation.py','analysis_native_domains.py','analysis_native_repair.py'}


def core_ast(path,ignored):
    tree=ast.parse(Path(path).read_text());tree.body=[n for n in tree.body if getattr(n,'name',None) not in ignored]
    # Cache eviction changes I/O work, not the validated uint16 plane. Only
    # these two explicit read-only LRU policies may be normalized; every read,
    # axis/shape/value check and calculation remains in the compared AST.
    old=ast.parse('while len(self.cache)>2:self.cache.popitem(last=False)').body[0]
    new=ast.parse('while len(self.cache)>2 and sum(v.nbytes for v in self.cache.values())>64*1024**2:self.cache.popitem(last=False)').body[0]
    policies={ast.dump(n.test,include_attributes=False) for n in (old,new)}
    class CachePolicy(ast.NodeTransformer):
        def visit_While(self,node):
            if ast.dump(ast.Module(body=node.body,type_ignores=[]),include_attributes=False)==ast.dump(ast.Module(body=old.body,type_ignores=[]),include_attributes=False) and ast.dump(node.test,include_attributes=False) in policies:
                node.test=ast.Name(id='READ_ONLY_NATIVE_LRU_POLICY',ctx=ast.Load())
            return self.generic_visit(node)
    tree=CachePolicy().visit(tree)
    return identity(ast.dump(tree,include_attributes=False))


def compatibility(old,current,old_source):
    from .analysis_reuse import measurement_code
    before=measurement_code(old);after=measurement_code(current);proof={}
    for name in set(before)|set(after):
        if before.get(name)==after.get(name) or name in POSTPROCESSING:continue
        require(name in IGNORED_FUNCTIONS,'ANALYSIS_CORE_REPAIR_INCOMPATIBLE','Изменён численный CORE kernel.',kernel=name)
        source=Path(old_source)/name;require(file_hash(source)==before.get(name),'ANALYSIS_CORE_REPAIR_INCOMPATIBLE','Не закреплён исходный код CORE.')
        a=core_ast(source,IGNORED_FUNCTIONS[name]);b=core_ast(Path(__file__).with_name(name),IGNORED_FUNCTIONS[name])
        require(a==b,'ANALYSIS_CORE_REPAIR_INCOMPATIBLE','Изменился AST численного CORE.',kernel=name)
        proof[name]=dict(source=file_binding(source),core_ast_sha256=a,excluded_functions=sorted(IGNORED_FUNCTIONS[name]),cache_policy_scope='ONLY_EQUIVALENT_VALIDATED_RAW_PLANE_EVICTION; VALUES_UNCHANGED')
    return proof


def register(previous,old_source):
    from .analysis import code_pins
    p=verify_sealed(read(Path(previous)/'plan.json'),SCHEMAS['plan'])
    require(file_hash(Path(old_source)/'analysis_native.py')==p['code'].get('analysis_native.py'),'ANALYSIS_CORE_REPAIR_INCOMPATIBLE','Источник native CORE не соответствует исходному плану.')
    proof=compatibility(p['code'],code_pins(),old_source)
    return sealed(dict(schema=SCHEMA,project_id=p['project_id'],source_run=str(Path(previous)),source_plan=file_binding(Path(previous)/'plan.json'),source_plan_id=p['id'],old_source=str(old_source),source_native=file_binding(Path(old_source)/'analysis_native.py'),core_compatibility=proof,
        recompute=['NAMED_DOMAIN_NATIVE_STATISTICS','NAMED_DOMAIN_C_TERMS','NATIVE_DOMAIN_DEPTH','DEPENDENT_UNIT_METRICS'],preserve=['SOURCE_MASKS','GEOMETRY','CORE_CONTEXT_RAW','BACKGROUND','RAW_RETENTION','GUARD','COHORT'],new_training=False,new_segmentation=False))


def discover(previous):
    p=verify_sealed(read(Path(previous)/'plan.json'),SCHEMAS['plan'])
    if p['code'].get('analysis_native.py')==file_hash(Path(__file__).with_name('analysis_native.py')):return None
    releases=Path(__file__).parents[3]
    for folder in sorted(releases.glob('compass-*/app/czi_route'))[:64]:
        candidate=folder/'analysis_native.py'
        if candidate.is_file() and file_hash(candidate)==p['code'].get('analysis_native.py'):
            try:return register(previous,folder)
            except (RouteError,OSError):continue
    return None


def reuse(root,plan,unit,staging,boundary):
    profile=plan['profiles'].get(PROFILE_KEY)
    if not profile:return None
    from .analysis import read_unit,assert_idle
    from .analysis_sources import load_unit
    from .analysis_reuse import measurement_profiles
    from .analysis_native import measure_domain_signals
    from .analysis_domains import tissue_array
    from .analysis_metrics import unit_metrics
    verify_sealed(profile,SCHEMA);previous=Path(profile['source_run']);require(previous.parent==Path(root).parent and previous!=Path(root),'ANALYSIS_CORE_REPAIR_SCOPE','CORE источник другого workspace.')
    assert_idle(previous);old=verify_sealed(read(check_binding(profile['source_plan'])),SCHEMAS['plan'])
    require(file_hash(check_binding(profile['source_native']))==old['code'].get('analysis_native.py'),'ANALYSIS_CORE_REPAIR_INCOMPATIBLE','Изменён исходный native CORE.')
    require(old['id']==profile['source_plan_id'] and old['project_id']==plan['project_id'] and old['runtime']==plan['runtime'] and old['recipe']==plan['recipe'] and old['source_pins']==plan['source_pins'],'ANALYSIS_CORE_REPAIR_INCOMPATIBLE','Изменены проект, runtime или научный рецепт.')
    actual=compatibility(old['code'],plan['code'],profile['old_source']);require(actual==profile['core_compatibility'],'ANALYSIS_CORE_REPAIR_INCOMPATIBLE','Изменено основание CORE reuse.')
    current_profiles={k:v for k,v in measurement_profiles(plan['profiles']).items() if k!=PROFILE_KEY}
    require(current_profiles=={k:v for k,v in measurement_profiles(old['profiles']).items() if k!=PROFILE_KEY},'ANALYSIS_CORE_REPAIR_INCOMPATIBLE','Изменены measuring profiles.')
    def measured(u):return {k:v for k,v in u.items() if k not in ('generation_id','analysis_group')}
    source_unit=next((u for u in old['units'] if measured(u)==measured(unit)),None)
    require(source_unit is not None,'ANALYSIS_CORE_REPAIR_INCOMPATIBLE','Другое поколение маски, геометрия или роль исходной единицы.')
    source=previous/'units'/unit['key'];proof=verify_commit(source,kind='UNIT');result,objects=read_unit(previous,source_unit,objects=True)
    labels,support=load_unit(unit);tissue,reason=tissue_array(plan['profiles'].get('tissue'),unit,labels.shape)
    runtime={name:dict(frame=d['frame'],summary=d['summary'],tissue=tissue if d.get('tissue_profile_id') else None) for name,d in result['domains'].items()}
    signals=measure_domain_signals(labels,support,unit['grid'],objects,unit.get('native'),runtime,boundary=boundary)
    result=copy.deepcopy(result);result.update(plan_id=plan['id'],source_unit=unit,domain_signals=signals)
    receipt=dict(root=str(previous),run_id=old['run_id'],plan_id=old['id'],commit_id=proof['id'],scope='CORE_UNCHANGED_AST_KERNELS_RUNTIME_INPUTS_PROFILES; NAMED_RAW_DOMAINS_RECALCULATED',repair_profile_id=profile['id'],core_compatibility=actual,source_descriptor_id=source_unit['generation_id'],source_object_identity_preserved=True,descriptor_metadata_revision=unit['generation_id'])
    result['native_domain_repair_from']=receipt;result['reused_from']=receipt
    for row in objects:
        row['analysis_object_key']=identity(dict(run=plan['run_id'],unit=unit['key'],global_id=row['id']));row['analysis_group']=unit['analysis_group']
    for row in result.get('depth_profile',[]):row['signal']=next((s for s in signals.get(row['domain'],{}).get('depth',[]) if s['source_z']==row['source_z']),None)
    result['metrics']=unit_metrics(unit,result,objects);result['objects']=write_rows(staging,'objects',objects,max_rows=plan['resources']['shard_rows'],max_bytes=int(plan['resources']['export_file_MiB']*1024**2));names=[s['file'] for s in result['objects']['shards']]
    for table in result.get('assembly',{}).get('tables',{}).values():
        for shard in table['shards']:
            name='assembly/'+shard['file'];dest=staging/name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source/name,dest);names.append(name)
    result['view_cache']=None
    boundary();require(verify_commit(source,kind='UNIT')['id']==proof['id'],'ANALYSIS_REUSE_CHANGED','CORE источник менялся во время переноса.')
    atomic_json(staging/'result.json',result);names.append('result.json');return commit(staging,names,binding=dict(plan_id=plan['id'],unit_key=unit['key']),kind='UNIT')
