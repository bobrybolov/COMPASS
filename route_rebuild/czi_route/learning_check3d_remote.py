"""CHECK-only CPU packet; consumes accepted XY masks, never fits a model."""
from pathlib import Path
from .core import atomic_json,file_hash
from .remote_contracts import read_json,digest,require,relative
from . import experiment_manager as E
from .learning_workflow import check_authority

OP='CHECK_EXPERIMENT_3D'
NAMES=('result.json','commit.json','labels.npz','labels.ome.tif')

def names(unit):
    return NAMES+(('xy-observed.npz',) if unit.get('xy_observed') else ())+(('inference-fields.npz',) if unit.get('inference_fields') else ())


def packet(root,source):
    from .learning_run import plan
    from .learning_results import latest_check,read_unit
    root=Path(root);p=plan(root);xy=latest_check(root)
    require(p['schema'].endswith('/2') and p['route']=='XY' and check_authority(root,p),
            'WAIT_ASSEMBLY','Для CPU CHECK нужен frozen комплект сборки XY.')
    rows=[r for r in xy['rows'] if r['source_id']==source['id']]
    roster=[r for r in xy['roster'] if r['source_id']==source['id']]
    if xy.get('evaluation_plan_sha256'):
        # A held arm must not block independent results of ready arms.
        roster=[r for r in roster if r['variant'] in {v['variant'] for v in rows}]
    require(rows and len(rows)==len(roster),'WAIT_XY_CHECK','Сначала получите XY arms этой единицы.')
    files={}
    for row in rows:
        path=root/relative(row['unit_file']);unit=read_unit(path)
        require(unit['source']==source and unit['binding']['plan_sha256']==digest(p),
                'LEARNING_CHECK3D_CHANGED','XY относится к другому источнику/плану.')
        for name in names(unit):files[str(path.parent.relative_to(root)/name)]=path.parent/name
    single=dict(xy,rows=rows,roster=roster,missing=[],unknown_rosters=[],expected_rows=len(roster),known_expected_rows=len(roster))
    value=dict(schema='compass.experiment-check3d-packet/2',plan_sha256=digest(p),source=source,
        assembly=check_authority(root,p),xy=single)
    path=root/'remote-packets'/('check3d-'+xy['selection_sha256']+'-'+source['id']+'.json')
    atomic_json(path,value);files['check3d-packet.json']=path;files['check-plan.json']=root/'check-plan.json'
    files['pool/'+source['data']['file']]=E.checked(root/'pool',source['data'])
    return files


def server(root,p,args,*,python,boundary,progress):
    from .learning_results import read_unit
    from .learning_check3d_v2 import execute
    root=Path(root);v=read_json(root/'check3d-packet.json');s=v['source'];xy=v['xy']
    require(v['schema']=='compass.experiment-check3d-packet/2' and v['plan_sha256']==digest(p)
        and s['id']==args['source_id'] and s['target']==args['target'] and s['role']=='CHECK'
        and v['assembly']==check_authority(root,p) and p['route']=='XY','LEARNING_CHECK3D_CHANGED','Чужой CPU пакет.')
    allowed={'experiment-snapshot.json','plan-commit.json','check-plan.json','check3d-packet.json','pool/'+s['data']['file']}
    keys=lambda row:(row['project_id'],row['scene_id'],row['target'],row['variant'])
    require(len(xy['rows'])==len(xy['roster']) and {keys(r) for r in xy['rows']}=={keys(r) for r in xy['roster']}
            and not xy['missing'] and not xy['unknown_rosters'],'LEARNING_CHECK3D_CHANGED','Неполные arms CPU пакета.')
    for row in xy['rows']:
        path=root/relative(row['unit_file']);u=read_unit(path)
        if xy.get('evaluation_plan_sha256'):
            from .learning_workflow import read_check
            from .learning_evaluation import validate,arm,issue
            selection=read_check(root);ev=validate(p,selection)
            selected_arm=arm(selection,s['target'],row['variant'])
            require(ev['id']==xy['evaluation_plan_sha256']==u['binding']['evaluation_plan_sha256']
                    and selection['generation_id']==u['binding']['evaluation_id']
                    and not issue(selection,row) and selected_arm['weights']['sha256']==row['weights_sha256'],
                    'LEARNING_CHECK3D_CHANGED','Чужой вариант CPU CHECK.')
        require(u['source']==s and u['binding']['plan_sha256']==digest(p) and u['binding']['source_id']==s['id']
            and row['unit_sha256']==file_hash(path) and u['metrics']==row['metrics']
            and u['binding']['weights_sha256']==row['weights_sha256'],'LEARNING_CHECK3D_CHANGED','Изменён committed XY input.')
        allowed|={str(path.parent.relative_to(root)/n) for n in names(u)}
    require(set(args['files'])==allowed,'LEARNING_REMOTE_INPUT_SCOPE','Лишние или неполные CPU входы.')
    snap=read_json(root/'experiment-snapshot.json')
    require(snap['sources'].get(s['id'])==s,'LEARNING_REMOTE_CHECK','CHECK не принадлежит снимку эксперимента.')
    return execute(root,v['assembly'],xy=xy,python=python,boundary=boundary,progress=progress)


def accept(root,received,result):
    from .learning_run import plan
    from .learning_results import latest_check,read_unit as read_xy
    from .learning_check3d import read_unit
    from .learning_check3d_v2 import location,token,collect
    from .learning_remote import copy_verified
    root=Path(root);p=plan(root);xy=latest_check(root);authority=check_authority(root,p)
    expected=[r for r in xy['rows'] if r['source_id']==result['source_id'] and r['target']==result['target']]
    variants={r['variant'] for r in expected}
    require(expected and len({r['variant'] for r in result['rows']})==len(result['rows'])
            and {r['variant'] for r in result['rows']}<=variants
            and (not xy.get('evaluation_plan_sha256') or
                 len({r.get('variant') for r in result.get('missing',[])})==len(result.get('missing',[]))
                 and not {r['variant'] for r in result['rows']}&{r.get('variant') for r in result.get('missing',[])}
                 and all(r.get('source_id')==result['source_id'] and r.get('target')==result['target']
                     and r.get('variant') in variants for r in result.get('missing',[]))),
            'LEARNING_RETURN_BINDING','Чужой CPU CHECK result.')
    for row in result['rows']:
        prior=next(r for r in expected if r['variant']==row['variant']);source=read_xy(root/prior['unit_file'])['source']
        path=Path(received)/relative(row['unit_file']);unit=read_unit(path);binding=token(prior,source,authority)
        require(unit['binding']==binding and row['unit_sha256']==file_hash(path),'LEARNING_RETURN_BINDING','Чужая сборка CHECK.')
        if xy.get('evaluation_plan_sha256'):
            import numpy as np
            from .learning_data import arrays
            from .learning_check_metrics import evaluate
            _,gt,support=arrays(root/'pool',source)
            with np.load(path.parent/'labels.npz',allow_pickle=False) as data:labels=data['labels']
            require(unit['source']==source and unit['metrics']==row['metrics']
                    and unit['metrics']==evaluate(gt,labels,support,source['geometry']['spacing_zyx_um'],'ORTHOGONAL'),
                    'LEARNING_RETURN_BINDING','Метрики 3D не воспроизводятся на закреплённой GT.')
        dest=location(root,xy,authority)/'units'/digest(binding)
        for name in [*unit['files'],'result.json']:copy_verified(path.parent/relative(name),dest/relative(name))
        copy_verified(path.parent/'commit.json',dest/'commit.json')
    # Numerical/source failures are retained without losing already accepted XY.
    for row in result.get('missing',[]):
        prior=next((r for r in expected if r['variant']==row.get('variant')),None)
        if prior:
            source=read_xy(root/prior['unit_file'])['source'];dest=location(root,xy,authority)/'units'/digest(token(prior,source,authority))
            atomic_json(dest/'failure.json',dict(state=row['state'],reason=row.get('reason','CPU CHECK unavailable')))
    return collect(root,xy,authority)


def failure(root,source,error):
    from .learning_results import latest_check,read_unit as read_xy
    from .learning_run import plan
    from .learning_check3d_v2 import token,location
    root=Path(root);p=plan(root);xy=latest_check(root);authority=check_authority(root,p)
    for row in xy['rows']:
        if row['source_id']!=source['id']:continue
        original=read_xy(root/row['unit_file'])['source']
        folder=location(root,xy,authority)/'units'/digest(token(row,original,authority))
        if not (folder/'commit.json').exists():atomic_json(folder/'failure.json',dict(state=error['code'],reason=error['message']))
