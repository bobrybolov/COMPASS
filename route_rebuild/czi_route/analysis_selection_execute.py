"""A new current-build Analysis for reviewed cohorts, reusing frozen numbers.

Old plans/reports are not resumed by a different build. Original masks and
committed per-unit measurements remain immutable, with normal reuse guards.
"""
from pathlib import Path
import os,fcntl
from .analysis_contracts import read,file_binding,atomic_json,require,sealed,verify_sealed,check_binding,identity


class SelectionWorkspace:
    """Process-bound file authority plus deferred GUI-thread SQLite intents."""
    def __init__(self,project):
        self.directory=project.directory;self.uuid=project.meta('id')
        self.owner=project;self.lock=project._lock;self.pid=os.getpid();self.pending=[]
    def guard(self):
        require(os.getpid()==self.pid and not self.lock.closed,'PROJECT_WRITER_CLOSED','Владелец проекта закрыт.')
        current=(self.directory/'.writer.lock').stat();opened=os.fstat(self.lock.fileno())
        require((current.st_dev,current.st_ino)==(opened.st_dev,opened.st_ino),'PROJECT_WRITER_CHANGED','Изменился writer lock проекта.')
        fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    def meta(self,key):
        self.guard();require(key=='id','PROJECT_METADATA_SCOPE','Worker запрашивает только identity рабочего пространства.');return self.uuid
    def put(self,kind,key,value):
        self.guard();self.pending.append((kind,key,value));return 0
    def commit(self,project):
        self.guard();require(project is self.owner,'PROJECT_WRITER_CHANGED','Метаданные должен принять исходный владелец проекта.')
        while self.pending:
            kind,key,value=self.pending[0];project.put(kind,key,value);self.pending.pop(0)


def continue_selection(root,*,control=lambda:None,progress=lambda **kw:None):
    from . import analysis as A
    from .analysis_cohorts import read_cohort,create_cohort
    root=Path(root);path=root/'selection-request.json'
    request=verify_sealed(read(path),'compass.analysis-selection-request/1')
    check_binding(request['source_cohort'])
    if request['stage']=='DONE':
        return dict(root=str(root),cohort_id=request['cohort_id'],state=A.read_run_summary(root)[2]['state'],cluster_refit=False)
    if request['stage']=='BASELINE':
        result=A.execute_analysis(root,control=control,progress=progress)
        if result['state']!='COMPLETE':return dict(root=str(root),cohort_id=request['baseline_cohort_id'],state=result['state'],cluster_refit=False)
        baseline=read_cohort(root,request['baseline_cohort_id'])
        require({r['scene_id'] for r in baseline['scene_rows']}==set(request['decisions']),'QC_ROSTER_CHANGED','Изменился состав сцен.')
        def signature(rows):
            return identity([{k:r.get(k) for k in ('scene_id','decision','reason','flags','evidence','author','reviewed_at','comment')} for r in rows])
        chosen=None
        for candidate in sorted((root/'cohorts').glob('*.json')):
            value=read_cohort(root,candidate)
            if value.get('supersedes')==baseline['id'] and signature(value['scene_rows'])==signature(list(request['decisions'].values())):chosen=value;break
        if chosen is None:chosen=create_cohort(root,request['decisions'],supersedes=baseline['id'],guarded=request['guarded'])
        request=sealed({**request,'stage':'SELECTED','cohort_id':chosen['id']});atomic_json(path,request)
    cohort=request.get('cohort_id',request['baseline_cohort_id'])
    atomic_json(root/'active-cohort.json',dict(cohort_id=cohort));progress(stage='SELECTION_COHORT',root=str(root),cohort_id=cohort)
    result=A.execute_analysis(root,control=control,progress=progress)
    if result['state']=='COMPLETE':atomic_json(path,sealed({**request,'stage':'DONE'}))
    return dict(root=str(root),cohort_id=cohort,baseline_cohort_id=request['baseline_cohort_id'],state=result['state'],source_cohort_id=request['source_cohort_id'],source_run=request['source_run'],cluster_refit=False)


def recalculate_selection(workspace,previous,cohort_id,*,progress=lambda **kw:None):
    from . import analysis as A
    from .analysis_reuse import restore_inputs
    from .analysis_cohorts import read_cohort,create_cohort
    direct=not isinstance(workspace,SelectionWorkspace)
    workspace=SelectionWorkspace(workspace) if direct else workspace
    workspace.guard();previous=Path(previous)
    require(previous.resolve().parent==workspace.directory/'analysis_runs','QC_WORKSPACE_CHANGED','Исходный запуск другого рабочего пространства.')
    from .analysis_scene_review import require_review
    cohort=read_cohort(previous,cohort_id);require_review(previous,A.plan(previous),cohort_id=cohort['id']);restored=restore_inputs(previous)
    profiles=restored['profiles'];profiles['cluster_fit_policy']='FROZEN_ONLY'
    models=dict(profiles.get('cluster_models',{}))
    if (previous/'clusters.json').is_file():
        for row in read(previous/'clusters.json').get('rows',[]):
            if row.get('model') and row.get('state')=='FITTED':
                models[row['target']+':'+row['mode']]=file_binding(row['model'])
    profiles['cluster_models']=models
    try:
        root=A.create_analysis(workspace,restored['descriptors'],profiles,
            resources=read(previous/'plan.json')['resources'],supersedes=str(previous))
        baseline=read(root/'active-cohort.json')['cohort_id']
        atomic_json(root/'selection-request.json',sealed(dict(schema='compass.analysis-selection-request/1',stage='BASELINE',source_run=str(previous),source_cohort_id=cohort_id,source_cohort=file_binding(previous/'cohorts'/(cohort_id+'.json')),baseline_cohort_id=baseline,guarded=cohort['guarded'],decisions={r['scene_id']:r for r in cohort['scene_rows']})))
        from .analysis_sources import analysis_groups
        units=[u for descriptor in restored['descriptors'] for u in descriptor['units']];scenes=set()
        for descriptor in restored['descriptors']:
            generation=descriptor.get('restored_from',{}).get('source_generation_id',descriptor['id'])
            groups=analysis_groups(dict(descriptor,id=generation))
            scenes.update((groups[u['key']],u['scene_id']) for u in descriptor['units'])
        progress(stage='SELECTION_CREATED',root=str(root),cohort_id=baseline,unit_count=len(units),scene_count=len(scenes))
        return continue_selection(root,control=workspace.guard,progress=progress)
    finally:
        if direct:workspace.commit(workspace.owner)
