"""Resumable local D08 evaluation. One owner and an immutable case per configuration."""
from contextlib import contextmanager
import fcntl
from pathlib import Path

from . import experiment_comparison as C, experiment_question as Q
from .analysis_contracts import RouteError, atomic_json, identity, read, require, sealed, verify_sealed
from .analysis_input_passport import is_sha
from .xy_volume_acceptance import sync

SCHEMA='compass.full-dataset-local-run/1'
CASE='compass.full-dataset-case-checkpoint/1'


def folder(root):
    parent=C.root_path(root)/'full-questions'
    require(not parent.is_symlink(),'FULL_RUN_PATH','Локальный расчёт должен принадлежать эксперименту.')
    return parent


def read_run(root,id_):
    require(is_sha(id_),'FULL_RUN_PATH','Выберите сохранённый локальный запуск.')
    path=folder(root)/id_
    require(path.is_dir() and not path.is_symlink(),'FULL_RUN_PATH','Локальный запуск отсутствует.')
    value=verify_sealed(read(path/'run.json'),SCHEMA)
    require(value['id']==id_ and value['server_dispatch']==0,'FULL_RUN_PATH','Запись другого запуска.')
    return path,value


def prepare(root,request,preview_id,*,boundary):
    from .experiment_full_comparison import inspect
    from .experiment_read_process import source

    root=Path(root).resolve()
    require(not (root/'PORTABLE.json').exists(),'FULL_RUN_READ_ONLY','Переносимый эксперимент доступен для чтения.')
    view=inspect(root,request,boundary=boundary)
    require(view['id']==preview_id,'FULL_PREVIEW_STALE','Входы изменились. Обновите предстартовую сводку.')
    base,state,question,pinned=Q.question_inputs(root,request)
    require(view['revisions']==list(C.revisions(base,state)) and view['question_id']==question['id'],
            'FULL_PREVIEW_STALE','Входы изменились после предстартовой сводки.')
    value=sealed(dict(schema=SCHEMA,experiment_id=view['experiment_id'],preview_id=view['id'],
        revision=view['revisions'],question_id=question['id'],bindings=pinned,
        request=request,code=source(),cases=[d['key'] for d in Q.P.catalogue(question)],server_dispatch=0))
    path=folder(root)/value['id']
    path.mkdir(parents=True,exist_ok=True)
    require(not path.is_symlink(),'FULL_RUN_PATH','Недопустимая ссылка запуска.')
    with owner(path):
        file=path/'run.json'
        if file.exists():
            require(read(file)==value,'FULL_RUN_PATH','Закреплён план другого запуска.')
        else:
            atomic_json(file,value)
            sync(path)
    return value['id']


@contextmanager
def owner(path):
    file=path/'run.lock'
    require(not file.is_symlink(),'FULL_RUN_PATH','Недопустимая ссылка блокировки.')
    with file.open('a+b') as stream:
        try:
            fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise RouteError('FULL_RUN_BUSY','Сохранённый запуск уже обрабатывается.')
        yield


class Checkpoint:
    def __init__(self,path,run):
        self.path=path/'completed-cases'
        self.run=run
        require(not self.path.is_symlink(),'FULL_RUN_PATH','Ссылка вместо сохранённых стадий.')
        self.path.mkdir(exist_ok=True)

    def verify(self,base,state,question,pinned):
        from .experiment_read_process import source

        r=self.run
        require(base['experiment_id']==r['experiment_id'] and r['revision']==list(C.revisions(base,state))
                and r['question_id']==question['id'] and r['bindings']==pinned
                and r['cases']==[d['key'] for d in Q.P.catalogue(question)] and r['code']==source(),
                'FULL_RUN_STALE','Входы или расчётная сборка изменились. Подготовьте новый вопрос.')

    def lookup(self,definition):
        path=self.path/(definition['key']+'.json')
        if not path.exists():
            return None
        require(not path.is_symlink(),'FULL_RUN_PATH','Ссылка вместо вычисленной конфигурации.')
        doc=verify_sealed(read(path),CASE)
        case=verify_sealed(doc['case'],Q.CASE)
        require(doc['run']==self.run['id'] and doc['key']==definition['key']
                and case['source']['plan']['query']==definition['query']
                and case['source']['plan']['bindings']==self.run['bindings'],
                'FULL_RUN_FOREIGN','Завершённая конфигурация относится к другому вопросу.')
        return case

    def save(self,definition,case):
        require(self.lookup(definition) is None,'FULL_RUN_FOREIGN','Конфигурация уже закреплена.')
        path=self.path/(definition['key']+'.json')
        atomic_json(path,sealed(dict(schema=CASE,run=self.run['id'],key=definition['key'],case=case)))
        sync(self.path)


def calculate(root,id_,*,boundary=lambda:None,progress=lambda *_:None):
    root=Path(root).resolve()
    path,run=read_run(root,id_)
    with owner(path):
        check=Checkpoint(path,run)
        base,state,question,pins=Q.question_inputs(root,run['request'])
        check.verify(base,state,question,pins)
        result=path/'numerical'
        if result.is_dir():
            previous=Q.read_suite(result)
            proof=verify_sealed(read(path/'view.json'),Q.VIEW) if (path/'view.json').is_file() else None
            if proof is not None:
                require(proof['snapshot_id']==previous.snapshot['id'] and proof['source_revision']==run['revision']
                        and previous.snapshot['plan']['question']['id']==run['question_id'],
                        'FULL_RUN_FOREIGN','Закрывающий снимок относится к другому запуску.')
                return Q.Prepared(previous.snapshot,previous.cases,proof,tuple(run['revision']))
        prepared=Q.preview(root,run['request'],boundary=boundary,progress=progress,checkpoint=check)
        Q.write_suite(result,prepared,boundary=boundary)
        atomic_json(path/'view.json',prepared.audit)
        sync(path)
        return prepared


def runs(root):
    base,state=C.inspection_context(root)
    current=list(C.revisions(base,state))
    results=[]
    for path in folder(root).glob('*/run.json'):
        try:
            runpath,value=read_run(root,path.parent.name)
            require(value['experiment_id']==base['experiment_id'],'FULL_RUN_FOREIGN','Чужой эксперимент.')
            checked=sum((runpath/'completed-cases'/(key+'.json')).is_file() for key in value['cases'])
            results.append(dict(id=value['id'],revision=value['revision'],question_id=value['question_id'],
                complete=(runpath/'view.json').is_file(),resumable=value['revision']==current,done=checked,
                total=len(value['cases']),label=value['request']['query']['metric']))
        except (RouteError,OSError,KeyError):
            continue
    return sorted(results,key=lambda v:(v['complete'],not v['resumable'],-v['done'],v['id']))

def article_recovery(root, ref, requested):
    """Return the least expensive justified action per requested unit. Never dispatch."""
    from .article_intake_io import check, document
    from .article_intake_sources import stage_keys, reuse
    from .experiment_analysis_binding import article_contribution
    from .article_intake import open_result
    manifest = open_result(root,ref,files=False)
    ledger = document(article_contribution(root,ref,manifest['ledger']))
    known = {row['unit']:row for row in ledger}
    allowed = {'source_sha','W','grid','capture','normalization','model','runtime','method','profile',
               'domain','xy','volume','gt','metric'}
    result = {}
    for key, changes in requested.items():
        check(key in known and set(changes) <= allowed, 'article recovery request')
        row = known[key]
        available = row['available']
        actual = {k:v for k,v in changes.items() if k not in ('xy','volume','gt','metric')}
        new = dict(row, **actual)
        xy = changes.get('xy', available.get('XY'))
        volume = changes.get('volume',row['label']['sha256'])
        gt = changes.get('gt',row['check'].get('GT'))
        metric = changes.get('metric',row['check'].get('metric'))
        current = stage_keys(new,xy=xy,volume=volume,gt=gt,metric=metric)
        if all(new[k] == row[k] for k in actual) and xy == available.get('XY') and volume == row['label']['sha256']:
            if gt == row['check'].get('GT') and metric == row['check'].get('metric'):
                result[key] = row['action']
            elif available.get('3D') == volume:
                result[key] = 'REMEASURE_MASK'
            else:
                result[key] = 'WAIT_INPUT'
        else:
            result[key] = reuse(row['keys'],current,mask=available.get('3D') == volume and bool(volume),
                                xy=available.get('XY') == xy and bool(xy),
                                inputs=bool(new['W'] and available.get('W') == new['W'] and
                                            available.get('WEIGHTS') == new['model']))
    return result
