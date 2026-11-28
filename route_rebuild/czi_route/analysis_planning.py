"""Heavy plan preparation off the Qt thread; SQLite remains with its owner."""
from pathlib import Path
import fcntl

from .analysis_contracts import atomic_json, identity, inside, read, require


class PreparedWorkspace:
    def __init__(self,directory,uuid):self.directory=Path(directory);self.uuid=uuid;self.registrations=[]
    def meta(self,key):
        if key!='id':raise ValueError('Only immutable workspace identity may be read by planner')
        return self.uuid
    def put(self,kind,key,value):self.registrations.append((kind,key,value))


def _register(workspace,root,plan,status):
    cohort=read(root/'active-cohort.json')['cohort_id']
    workspace.put('analysis_run',root.name,dict(id=root.name,path=str(root.relative_to(workspace.directory)),
        created_at=plan['created_at'],state=status['state'],source_project_uuid=plan['project_id'],
        cohort_id=cohort,schema=plan['schema']))
    for name,value in plan['profiles'].items():
        if isinstance(value,dict) and value.get('id'):
            workspace.put('analysis_profile',value['id'],dict(id=value['id'],kind=name,run_id=root.name,profile=value))


def _project(workspace,sources,profiles,resources,supersedes,guard_project,experiment):
    from .analysis import create_analysis, read_run
    from .measurement_guard_auto import for_analysis
    profiles=for_analysis(sources,profiles,guard_project or workspace.directory,experiment=experiment)
    index=workspace.directory/'analysis_intake';index.mkdir(exist_ok=True)
    intake=identity(dict(workspace_uuid=workspace.uuid,source=[s['id'] for s in sources],
                         profiles=profiles,review_required=True))
    path=index/(intake+'.json');parent=workspace.directory/'analysis_runs'
    with (index/'writer.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if path.is_file():
            pointer=read(path);root=inside(workspace.directory,pointer['path'])
            plan,ledger,status=read_run(root)
            require(plan['project_intake_id']==intake and plan['id']==pointer['plan_id'],
                    'DATASET_INTAKE_CHANGED','Изменилась связь принятого поколения.')
            _register(workspace,root,plan,status)
            return root
        # Reconcile a prior intake whose canonical Analysis files were committed
        # before its workspace pointer was published.
        matches=[]
        for candidate in sorted(parent.glob('*/plan.json')):
            if not (candidate.parent/'ledger.json').is_file():continue
            raw=read(candidate)
            if raw.get('project_intake_id')==intake:matches.append(candidate.parent)
        require(len(matches)<2,'DATASET_INTAKE_DUPLICATE','Найдено несколько запусков для одного основания.')
        if matches:
            root=matches[0];plan,ledger,status=read_run(root)
            _register(workspace,root,plan,status)
        else:
            root=create_analysis(workspace,sources,profiles,resources,supersedes=supersedes,
                                 review_required=True,intake_id=intake,_guard_resolved=True)
            plan,ledger,status=read_run(root)
        atomic_json(path,dict(path=str(root.relative_to(workspace.directory)),plan_id=plan['id']))
        return root


def prepare(directory,workspace_uuid,sources,profiles,resources,supersedes,*,review_required=False,guard_project=None,experiment=None):
    from .analysis import create_analysis
    from .analysis_plan_cache import verified_summary
    workspace=PreparedWorkspace(directory,workspace_uuid)
    root=(_project(workspace,sources,profiles,resources,supersedes,guard_project,experiment) if review_required else
          create_analysis(workspace,sources,profiles,resources,supersedes=supersedes,guard_project=guard_project,experiment=experiment))
    verified_summary(root/'plan.json')
    return dict(root=str(root),workspace_uuid=workspace_uuid,registrations=sorted(workspace.registrations,key=lambda r:(r[0],r[1])))
