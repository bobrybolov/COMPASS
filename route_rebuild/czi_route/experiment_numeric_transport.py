"""Private JSON transport, after validation in a source-bound own process.

This is not a public artifact reader. Persisted suites/publications still pass
their complete scientific and byte validators in the child. The parent checks
the returned commit/bytes without repeating CSV reduction in Qt's interpreter.
"""
from pathlib import Path
from .analysis_contracts import atomic_json,commit,file_hash,inside,read,require,verify_commit


def write(folder,prepared,*,boundary=lambda:None):
    from . import experiment_question as Q
    boundary();folder=Path(folder);folder.mkdir();snapshot=Q.validate_manifest(prepared.snapshot)
    require(set(prepared.cases)==set(snapshot['cases']),'D09_CACHE_ROSTER','Неполный численный transport.')
    total=sum(r['bytes'] for r in snapshot['cases'].values())
    require(total<=512*1024**2,'D09_CACHE_BUDGET','Превышен предел численного transport.')
    names=['snapshot.json']
    for cid,value in prepared.cases.items():
        boundary();name=snapshot['cases'][cid]['file'];path=inside(folder,name)
        path.parent.mkdir(exist_ok=True);atomic_json(path,value);names.append(name)
    atomic_json(folder/'snapshot.json',snapshot)
    commit(folder,names,binding=dict(comparison_id=snapshot['id']),kind=Q.KIND)


def load(folder,commit_sha256,snapshot_id):
    from . import experiment_question as Q
    folder=Path(folder)
    require(file_hash(folder/'commit.json')==commit_sha256,'D09_CACHE_BYTES','Изменён внутренний transport.')
    proof=verify_commit(folder,binding=dict(comparison_id=snapshot_id),kind=Q.KIND)
    snapshot=read(folder/'snapshot.json')
    require(snapshot['id']==snapshot_id and set(proof['files'])=={'snapshot.json',*[r['file'] for r in snapshot['cases'].values()]},
            'D09_CACHE_ROSTER','Чужой или неполный внутренний transport.')
    cases={}
    for cid,ref in snapshot['cases'].items():
        p=inside(folder,ref['file'])
        require(p.stat().st_size==ref['bytes'] and file_hash(p)==ref['sha256'],'D09_CACHE_BYTES','Изменена конфигурация внутреннего transport.')
        cases[cid]=read(p)
    return Q.Prepared(snapshot,cases)
