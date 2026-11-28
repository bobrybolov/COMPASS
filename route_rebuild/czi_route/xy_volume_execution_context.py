"""One validated immutable input generation per bounded coordinator window."""
import copy,inspect,time
from pathlib import Path
from czi_route import xy_volume_workflow as W,xy_volume_input as I,xy_volume_runtime as R
from czi_route.core import atomic_json,file_hash
from czi_route.remote_contracts import read_json,digest,require,relative


def supports(fn,name):return name in inspect.signature(fn).parameters


def same_run(first,second):
    return all(first.get(k)==second.get(k) for k in ('run_id','project_id','plan_sha256','binding','native_source_hash','helper_sha256','runtime_sha256'))


def code_paths():
    import czi_route
    native=Path(czi_route.__file__).parent
    paths={p for p in native.rglob('*') if p.is_file() and (p.suffix=='.py' or p.is_relative_to(native/'spec') and p.suffix in ('.md','.json')) and '__pycache__' not in p.parts}
    paths.update(Path(__file__).parent.glob('xy_volume_*.py'));paths.add(Path(__file__).with_name('verified_artifact_cache.py'))
    manifest=Path(__file__).with_name('operator-manifest.json')
    if manifest.exists():paths.add(manifest)
    paths.update({native,Path(__file__).parent,*[p.parent for p in paths]})
    return sorted(paths,key=str)


def code_signature(paths):
    values=[]
    for p in paths:
        s=p.lstat();values.append((str(p),s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns))
    return tuple(values)


def input_read(path,verification=None):
    return I.read(path,False,verification=verification) if verification is not None and supports(I.read,'verification') else I.read(path,False)


def revision(root):
    from .verified_artifact_cache import signature
    root=Path(root);paths=[root/'plan.json',root/'plan-commit.json']
    for name in ('prediction-roster.json','prediction-roster-commit.json','remote-binding.json'):
        if (root/name).exists():paths.append(root/name)
    if (root/'resolutions').exists():paths.extend([root/'resolutions',*sorted((root/'resolutions').glob('*.json'))])
    return tuple(signature(p) for p in paths)


class ExecutionContext:
    def __init__(self,root,*,verification=None,use_cache=True,binding=None,window=16):
        from .verified_artifact_cache import VerifiedArtifactCache
        self.root=Path(root).resolve();require(1<=window<=16,'XV_WINDOW','Не более16отдельных команд на контекст.')
        self.window=window;self.prepared=0;self.binding=copy.deepcopy(binding)
        self._code_paths=code_paths();self._code_signature=code_signature(self._code_paths)
        from czi_route.server.qualification import code_identity
        native_source_hash=code_identity();self.runtime_sha256=digest(R.runtime('G0'))
        boot=Path('/proc/sys/kernel/random/boot_id');boot_id=boot.read_text().strip() if boot.exists() else None
        helpers=list(Path(__file__).parent.glob('xy_volume_*.py'))+[Path(__file__).with_name('verified_artifact_cache.py')]
        helper_sha256=digest({p.name:file_hash(p) for p in helpers})
        require(self._code_signature==code_signature(self._code_paths),'XV_SOURCE_CHANGED','Source изменился при построении контекста.')
        self.plan_sha256=file_hash(self.root/'plan.json')
        namespace=dict(root=str(self.root),plan_sha256=self.plan_sha256,binding=binding,native_source_hash=native_source_hash,helper_sha256=helper_sha256,runtime_sha256=self.runtime_sha256,boot_id=boot_id)
        if verification is not None:require(verification.root==self.root and verification.namespace==digest(namespace),'XV_CACHE_SCOPE','Cache другого run/source/profile namespace.')
        self.verification=verification or (VerifiedArtifactCache(self.root,namespace,write_once=True) if use_cache else None)
        before=revision(self.root)
        p=W.plan(self.root,verification=self.verification) if self.verification and supports(W.plan,'verification') else W.plan(self.root)
        require(before==revision(self.root),'XV_CONTEXT_CHANGED','Входная ревизия изменилась во время полного чтения.')
        self._revision=before;self._plan=copy.deepcopy(p)
        self.index={r['key']:i for i,r in enumerate(p['units'])}
        require(len(self.index)==len(p['units']),'XV_DUPLICATE','Повтор ключа в roster.')
        self.identity=dict(run_id=p['run_id'],project_id=p['project_id'],plan_sha256=self.plan_sha256,
                           roster_sha256=digest(p['units']),input_revision=digest(before),binding=binding,native_source_hash=native_source_hash,helper_sha256=helper_sha256,runtime_sha256=self.runtime_sha256)
        self._budget()

    @property
    def plan(self):return copy.deepcopy(self._plan)
    @property
    def rows(self):return copy.deepcopy(self._plan['units'])
    def row(self,key):
        require(key in self.index,'XV_CONTEXT_BINDING','Чужой ключ вне frozen roster.')
        return copy.deepcopy(self._plan['units'][self.index[key]])

    def validate(self,root=None,binding=None):
        require(self._code_signature==code_signature(self._code_paths),'XV_SOURCE_CHANGED','Source/runtime сборки изменился; dispatch удержан.')
        require(root is None or Path(root).resolve()==self.root,'XV_CONTEXT_BINDING','Контекст другого запуска.')
        require(binding is None or binding==self.binding,'XV_CONTEXT_BINDING','Контекст другого server/workspace/source/profile.')
        require(self._revision==revision(self.root) and file_hash(self.root/'plan.json')==self.plan_sha256,
                'XV_CONTEXT_CHANGED','Нужен полный refresh изменившегося input generation.')
        return self

    def unit_binding(self,row,unit):
        # Native validator sees the private frozen plan; no caller can mutate it.
        return W.unit_binding(self._plan,row,unit)

    def consume(self,rows):
        self.validate();require(self.prepared+len(rows)<=self.window,'XV_CONTEXT_WINDOW','Нужен новый проверенный цикл после16команд.')
        for row in rows:require(row==self.row(row['key']),'XV_CONTEXT_BINDING','Строка изменена вне frozen context.')
        self.prepared+=len(rows)

    def _budget(self):
        path=self.root/'pipeline-budget.json'
        if not path.exists():
            atomic_json(path,dict(schema='compass.xy-volume-budget/1',plan_sha256=self.plan_sha256,
                                 started_at=time.time(),deadline_utc=time.time()+self._plan['maximum_seconds']))
        value=read_json(path);require(value['plan_sha256']==self.plan_sha256,'XV_CONTEXT_BINDING','Бюджет другого плана.')
        return value

    def deadline(self):
        path=self.root/'auto-budget.json'
        deadline=self._budget()['deadline_utc']
        if path.exists():deadline=min(deadline,read_json(path)['deadline_utc'])
        owner=self.root/'pipeline-owner-deadline.json'
        if owner.exists():
            value=read_json(owner);require(value['plan_sha256']==self.plan_sha256,'XV_CONTEXT_BINDING','Owner cap другого frozen плана.')
            deadline=min(deadline,value['deadline_utc'])
        return deadline

    def remaining(self):
        self.validate();seconds=int(self.deadline()-time.time())
        require(seconds>=10,'XV_AUTO_LIMIT','В общем бюджете осталось меньше10секунд.')
        return seconds

    def boundary(self,*,resources=lambda:None,external=lambda:None):
        external();self.validate();resources()
        require(digest(R.runtime('G0'))==self.runtime_sha256,'XV_RUNTIME_CHANGED','Среда изменилась во время запуска; dispatch удержан.')
        intent=read_json(self.root/'control.json')['intent']
        if intent!='RUN':raise W.Held('PAUSED' if intent=='PAUSE' else 'CANCELLED')
        if time.time()>=self.deadline():raise W.Held('PAUSED_LIMIT')


def build_execution_context(root,**options):return ExecutionContext(root,**options)


def files_for(root,rows,*,context=None):
    root=Path(root);files={};requests=[]
    if context is not None:context.validate(root);context.consume(rows);p=dict(project_id=context.identity['project_id'])
    else:p=W.plan(root)
    for row in rows:
        task={}
        if not row['blockers']:
            inp=R.checked(root,row['input'],row['input_sha256']);v=input_read(inp,context.verification if context else None);prefix='neutral/'+row['input_sha256']
            require(v['project_id']==p['project_id'] and v['scene_id']==row['scene_id'] and v['target']==row['target'] and v['provenance']['mode']==row['mode'],'XV_PROJECT_BINDING','Строка и нейтральный вход различаются.')
            require(digest(read_json(root/relative(row['profile'])))==row['profile_sha256'],'XV_PROFILE_CHANGED','Профиль изменён перед отправкой.')
            for n in ('input.json','commit.json',*v['files']):files[prefix+'/'+n]=inp.parent/n
            from .xy_qc_diagnostics import source_files
            files.update(source_files(inp,prefix))
            pp='profiles/'+row['profile_sha256']+'.json';files[pp]=root/row['profile'];task=dict(input=prefix+'/input.json',profile=pp)
        requests.append(dict(project_id=p['project_id'],scene_id=row['scene_id'],target=row['target'],task=task,blockers=row['blockers']))
    return files,dict(project_id=p['project_id'],units=requests)
