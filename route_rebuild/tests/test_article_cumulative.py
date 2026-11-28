"""Four-animal dose, actual checkpoint replay and same-field CHECK contracts."""
import copy
from pathlib import Path

import pytest

from czi_route import article_cumulative_math as math,learning_cumulative as study
from czi_route.core import atomic_json,file_hash,identity
from czi_route.learning_cumulative_run import execute
from czi_route.server.control import Boundary

TARGET='488_soma'


def sources(n,target=TARGET):
    return [dict(id=f'{a}-{i}-{target}',native_identity=f'{a}-{i}',biological_unit_id=str(a),target=target,role='TRAIN')
            for a in range(n) for i in range(2)]


def test_two_four_five_and_balance():
    for n in (2,4,5):
        rows=sources(n)
        rows.append(dict(rows[0],id='third',native_identity='third'))
        plan=study.design(rows,['0','1'],[TARGET])
        a,b,c,d=plan
        assert [x['updates'] for x in plan]==[3600,n*1800,3600,3600]
        assert b['milestones']==sorted({3600,n*1800})
        assert set(a['sources'])==set(d['sources']) and c['sources']==b['sources']
        assert b['source_shares']['third']==pytest.approx(1/(n*3))
        assert sum(b['source_shares'][r['id']] for r in rows if r['biological_unit_id']=='0')==pytest.approx(1/n)
    with pytest.raises(Exception,match='TRAIN'):
        study.design([*sources(2),dict(sources(2)[0],id='other',role='CHECK')],['0'],[TARGET])


def fixture(tmp):
    rows=sources(4)
    initial=tmp/'base';atomic_json(initial,{'level':0.12})
    dataset=tmp/'data';dataset.mkdir()
    atomic_json(dataset/'dataset.json',dict(targets={TARGET:[
        dict(source=r['id'],id=r['id'],biological_unit_id=r['biological_unit_id'],orientation='YX') for r in rows]}))
    runtime={'fixture':'ANALYTICAL'}
    p=study.freeze('experiment',rows,['0','1'],{TARGET:dict(BASE=file_hash(initial),A='a'*64,card='b'*64)},
          [TARGET],dataset_sha256=file_hash(dataset/'dataset.json'),runtime=runtime,code='e'*64,environment='SYNTHETIC',epochs=1)
    return initial,dataset,runtime,p


@pytest.mark.parametrize('cut',[13,36,58])
def test_resume_and_two_b_milestones(tmp_path,cut):
    initial,dataset,runtime,p=fixture(tmp_path)
    b=p['jobs'][0]
    assert len(p['jobs'])==3 and b['milestones']==[36,72]
    full=execute(tmp_path/'full',b,initial,dataset,runtime=runtime)
    seen=[]
    def boundary():
        if len(seen)==cut:raise Boundary('PAUSED')
    with pytest.raises(Boundary):
        execute(tmp_path/'resume',b,initial,dataset,runtime=runtime,boundary=boundary,
                progress=lambda **r:seen.append(r['completed']))
    from czi_route.remote_contracts import read_json
    partial=read_json(tmp_path/'resume/cursor.json');assert partial['update']==cut and partial['state']=='PAUSED'
    wrong=study.sealed(dict(b,parent_card='b'*63+'c'))
    with pytest.raises(Exception,match='exact parent'):
        execute(tmp_path/'resume',wrong,initial,dataset,runtime=runtime)
    with pytest.raises(Exception):
        execute(tmp_path/'resume',study.sealed(dict(b,recipe_sha256='e'*64)),initial,dataset,runtime=runtime)
    resumed=execute(tmp_path/'resume',b,initial,dataset,runtime=runtime)
    assert full['releases']==resumed['releases'] and full['exposures']==resumed['exposures']
    assert full['state_file']['sha256']==resumed['state_file']['sha256']
    assert resumed['exposures']==dict.fromkeys(b['animals'],18)
    assert execute(tmp_path/'resume',b,initial,dataset,runtime=runtime)==resumed
    path=tmp_path/'resume'/resumed['releases']['36']['file']
    path.write_bytes(b'wrong')
    with pytest.raises(Exception,match='milestone weights'):
        execute(tmp_path/'resume',b,initial,dataset,runtime=runtime)


def test_pair_identity_and_missing_zero():
    cases={'field':dict(animal='p')}
    points=[dict(model=m,target=TARGET,weights=identity(m),total_by_animal={'p':1}) for m in math.MODELS]
    space=dict(AP50=math.M.matching(0,0,0),AP75=math.M.matching(0,0,0),gt=0,pred=0,splits=0,merges=0)
    rows=[dict(case='field',target=TARGET,animal='p',model=p['model'],weights=p['weights'],input='W',state='COMPLETE',
        binding='gt',image='W',assembly='G0',guard='p10',frame='9',logical_id=p['model'],prediction_id=p['weights'],
        spaces={'XY':space,'3D':space},p10=math.M.endpoints(0,0,1),core_volume=1) for p in points]
    f,g=math.paired(rows,cases,points)
    assert len(f)==3 and all(r['matched']==1 and r['difference']['3D_AP50'] is None for r in g)
    rows[1]['image']='other'
    f,g=math.paired(rows[:-1],cases,points)
    assert [r['state'] for r in f]==['INCOMPATIBLE_CHECK','WAIT_MATCHED_CHECK','OBSERVED']
    assert not g[0]['complete'] and g[0]['difference']=={}
    with pytest.raises(Exception,match='duplicate'):
        math.paired(rows+[rows[0]],cases,points)
