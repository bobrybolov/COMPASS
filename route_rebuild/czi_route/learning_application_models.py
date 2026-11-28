"""Exact catalogue models, including imported evidence without a live training run."""
from pathlib import Path
from copy import deepcopy
from . import experiment_manager as E
from .core import TARGETS
from .remote_contracts import require,read_json,digest
from .learning_catalog_contracts import read_evidence


def resolve(experiment,model_id):
    v=E.read(experiment);require(model_id in v['models'],'APPLICATION_MODEL','Модель отсутствует в каталоге.')
    row=deepcopy(v['models'][model_id]);card=read_json(E.checked(experiment,row['card']));E.checked(experiment,row['weights'])
    require(row['status']=='FINAL_MODEL_READY' and card['target']==row['target'] and card['sha256']==row['weights']['sha256'],
            'APPLICATION_MODEL','Нужны фактические финальные веса этого канала.')
    proof=read_evidence(experiment,row);profile=None;refs=[]
    run=v['runs'].get(row['run_id']);root=Path(run['path']) if run else None
    if root and (root/'targets'/row['target']/'model-commit.json').is_file():
        from .learning_models import accept
        plan=read_json(root/'plan.json');accepted=accept(root/'targets'/row['target'],plan)
        require(accepted==card,'APPLICATION_MODEL','В исходном запуске другая карта.')
        profile=read_json(root/'targets'/row['target']/'inference-profile.json')
        from .core import file_hash
        for name in ('plan.json','targets/'+row['target']+'/training-report.json','CHECK_HEAD.json','CHECK3D_HEAD.json'):
            if (root/name).is_file():refs.append(dict(role=name,sha256=file_hash(root/name),bytes=(root/name).stat().st_size,state='METADATA_REFERENCE'))
    elif proof:
        for ref in proof['files']:
            p=E.checked(experiment,ref)
            if p.stat().st_size>16*1024**2:continue
            try:value=read_json(p)
            except (ValueError,UnicodeError):continue
            if digest(value)==row['profile_sha256']:profile=value;break
    if row['route']=='XY':
        from .xy_protocol import PROFILE
        require(row['profile_sha256']==digest(PROFILE),'APPLICATION_PROFILE','Карта не закрепляет известный XY inference profile.')
        if profile is None:profile=deepcopy(PROFILE)  # Exact declared hash, not a library default.
        require(profile==PROFILE,'APPLICATION_PROFILE','Несовместимый XY профиль.')
    require(profile is not None and digest(profile)==row['profile_sha256'],'WAIT_COMMON_INFERENCE','Нет точного закреплённого inference profile.')
    if row['route']=='ORTHOGONAL':
        require(profile['D_reference']['D_y_um'] is not None and profile['D_reference']['D_x_um'] is not None,
                'WAIT_INFERENCE_PROFILE','Нужен полный TRAIN-only профиль 3D.')
    return dict(row=row,card=card,profile=profile,history=E.exposures(v,model_id),CHECK_refs=refs,
                catalog_proof_reference=deepcopy(row.get('catalog_evidence')),
                ancestry_state='KNOWN' if E.exposures(v,model_id)['history_known'] else 'ANCESTRY_UNKNOWN')


def freeze(experiment,pool,models):
    require(models and set(models)<=set(TARGETS),'APPLICATION_MODELS','Выберите поканальные модели.')
    rows={t:resolve(experiment,mid) for t,mid in models.items()}
    require(all(r['row']['target']==t for t,r in rows.items()) and len({r['row']['route'] for r in rows.values()})==1
            and len({r['row']['data_environment'] for r in rows.values()})==1
            and len({r['row']['model_engine'] for r in rows.values()})==1,'APPLICATION_MODELS','Различаются каналы, геометрия или REAL/SYN.')
    for r in rows.values():
        # D03 has already validated the historical closure above. Application
        # pins its reference; it needs no copied TRAIN/CHECK image/GT arrays.
        row=r['row']
        for ref in [row['weights'],row['card']]:E.capture(pool,E.checked(experiment,ref),expected_sha256=ref['sha256'])
    return rows
