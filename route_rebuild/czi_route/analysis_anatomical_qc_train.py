"""AQ01 TRAIN morphology witness. No CHECK arrays or threshold fitting on CHECK."""
from __future__ import annotations

from collections import Counter
import math
from pathlib import Path

import numpy as np

from .analysis_contracts import read, require, sealed
from .core import TARGETS, file_hash
from .analysis_anatomical_qc_contracts import (
    TRAIN, sha, number, typed_binding, validate_train_witness,
)


def _preflight(ref,project_id,target,environment):
    from .xy_volume_check import GT_SCHEMA, reference_identity
    require(isinstance(ref,dict) and set(ref)=={'path','reference_id'}
            and sha(ref['reference_id']),'ANATOMICAL_QC_TRAIN_SCOPE','Нужен закреплённый TRAIN reference ID.')
    path=Path(ref['path']).resolve()
    v=read(path)
    # Check all scopes before *any* array is opened.
    require(v.get('schema')==GT_SCHEMA and v.get('role')=='TRAIN'
            and v.get('project_id')==project_id and v.get('target')==target
            and v.get('environment_kind')==environment
            and (v.get('authority') or {}).get('id_scope')=='PERSISTENT_3D_INSTANCE_IDS'
            and v['authority'].get('complete_acquired_core') is True,
            'ANATOMICAL_QC_TRAIN_SCOPE','Не подтверждён TRAIN данного проекта, канала и среды.')
    require(reference_identity(v)==ref['reference_id']
            and read(path.parent/'commit.json')==dict(sha256=file_hash(path)),
            'ANATOMICAL_QC_TRAIN_SCOPE','Изменена identity TRAIN.')
    require(set(v['files'])=={'labels.ome.tif','support.ome.tif'},
            'ANATOMICAL_QC_TRAIN_SCOPE','Неполная closure TRAIN.')
    return path,v


def train_witness(project_id,target,references,*,environment='REAL',
                  native_by_scene=None,boundary=lambda:None):
    """Describe complete, acquired TRAIN morphology using the existing ID reader.

    Native data are optional. A native attachment must be explicitly bound by
    the TRAIN authority to the source CZI SHA and selector; optional sibling
    GTs (TRAIN only) are needed for the registered UNION background. Without
    that closure C is unavailable; no substitute from processed W or CHECK.
    """
    from .xy_volume_check import reference,reference_identity
    from .analysis_sources import _xy_grid
    from .analysis_geometry import measure
    from .analysis_native import measure_stream
    from .analysis_anatomical_qc_inputs import _native,_verified_object_raw
    from .analysis_anatomical_qc import source_address,photometry
    require(target in TARGETS and environment in ('REAL','SYNTHETIC'),
            'ANATOMICAL_QC_TRAIN_SCOPE','Неверный диагностический TRAIN канал.')
    references=list(references)
    require(references,'ANATOMICAL_QC_TRAIN_SCOPE','Не заданы TRAIN ссылки.')
    ready=[_preflight(r,project_id,target,environment) for r in references]
    require(len({v['scene_id'] for _,v in ready})==len(ready)
            and len({v['grid']['spacing_zyx_um'][0] for _,v in ready})==1,
            'ANATOMICAL_QC_TRAIN_SCOPE','TRAIN повторяется или имеет разные Z-шаги.')
    ready=sorted(ready,key=lambda pair:pair[1]['scene_id'])
    attachments=native_by_scene or {}
    require(set(attachments)<={v['scene_id'] for _,v in ready},
            'ANATOMICAL_QC_TRAIN_SCOPE','Native данные чужой TRAIN сцены.')
    # Validate every sibling role before any array read.
    siblings_by={}
    for scene,attachment in attachments.items():
        rp=[(t,_preflight(ref,project_id,t,environment))
            for t,ref in (attachment.get('siblings') or {}).items()]
        require(all(t in TARGETS and t!=target and v['scene_id']==scene for t,(_,v) in rp),
                'ANATOMICAL_QC_TRAIN_SCOPE','Чужая TRAIN маска фона.')
        siblings_by[scene]=rp
    items=[];volumes=[];planes=Counter();N=E=K=0
    for path,meta in ready:
        boundary()
        v,labels,support=reference(path,meta)
        grid=_xy_grid(v['grid'])
        rows,geom=measure(labels,support,grid,max_mesh_voxels=0)
        complete=[r for r in rows if r['observed_complete'] and r['anchor_in_core']]
        own_bindings=[typed_binding(path,'TRAIN_REFERENCE'),
            typed_binding(path.parent/'commit.json','TRAIN_REFERENCE_COMMIT')]
        own_bindings.extend(typed_binding(path.parent/name,'TRAIN_MASK' if name.startswith('labels') else 'TRAIN_SUPPORT',
                    expected_sha256=h,media_type='image/tiff') for name,h in sorted(v['files'].items()))
        n_valid=0;why='TRAIN_NATIVE_RAW_NOT_SUPPLIED'
        if v['scene_id'] in attachments:
            a=attachments[v['scene_id']];native=a.get('native')
            # This is the CZI identity of the GT, not authority.source_sha256
            # (which is the annotated snapshot identity in historical releases).
            source_sha=v['authority'].get('native_source_sha256')
            selectors=v['authority'].get('native_selectors')
            if sha(source_sha) and isinstance(selectors,dict):
                address=source_address(source_sha,selectors,kind='CZI' if environment=='REAL' else 'SYNTHETIC')
                n,why=_native(dict(native=native,target=target,grid=grid),address)
                if n:
                    union=None
                    if {t for t,_ in siblings_by[v['scene_id']]}==set(TARGETS)-{target}:
                        union=labels>0
                        for t,(sb,sv) in sorted(siblings_by[v['scene_id']]):
                            _,other,observed=reference(sb,sv)
                            require(sv['grid']==v['grid'] and np.array_equal(support,observed)
                                    and sv['authority'].get('native_source_sha256')==source_sha
                                    and sv['authority'].get('native_selectors')==selectors,
                                    'ANATOMICAL_QC_TRAIN_SCOPE','TRAIN фоновая опора другой сцены/сетки.')
                            union |= other>0
                            own_bindings.append(typed_binding(sb,'TRAIN_SIBLING_REFERENCE'))
                            own_bindings.append(typed_binding(sb.parent/'commit.json','TRAIN_SIBLING_COMMIT'))
                            own_bindings.extend(typed_binding(sb.parent/name,'TRAIN_SIBLING_MASK_SUPPORT',expected_sha256=h,
                                              media_type='image/tiff') for name,h in sorted(sv['files'].items()))
                    own_bindings.append(typed_binding(n['file']['path'],'TRAIN_NATIVE_RAW',expected_sha256=source_sha,
                                        media_type='application/x-zeiss-czi' if environment=='REAL' else 'application/x-npy'))
                    measure_stream(labels,support,grid,complete,n,all_masks=union,boundary=boundary)
                    for row in complete:
                        r,b,reason=_verified_object_raw(row,n)
                        p=photometry(r,b,eligible_geometry=True,
                                     authority='VERIFIED_NATIVE_SOURCE' if r else None,source_sha256=source_sha if r else None,
                                     reason=reason,unit=(row.get('fluorescence') or {}).get('unit'))
                        n_valid+=p['C'] is not None
                    why=None if n_valid else 'TRAIN_NATIVE_CONTRAST_UNAVAILABLE'
            else:why='TRAIN_NATIVE_SOURCE_IDENTITY_NOT_REGISTERED'
        for row in complete:
            c=row['context'];volumes.append(float(c['volume_um3']));planes[len(c['occupied_source_z'])]+=1
        N+=len(rows);E+=len(complete);K+=n_valid
        items.append(dict(project_id=project_id,scene_id=v['scene_id'],target=target,role='TRAIN',
            reference_id=reference_identity(v),bindings=own_bindings,
            N_ids=len(rows),N_complete=len(complete),K=n_valid,
            contrast_reason=why if n_valid==0 else None))
    q=[float(x) for x in np.quantile(volumes,[.1,.5,.9],method='linear')] if volumes else [None]*3
    dz=float(ready[0][1]['grid']['spacing_zyx_um'][0])
    return validate_train_witness(sealed(dict(schema=TRAIN,project_id=project_id,target=target,role='TRAIN',
        environment_kind=environment,z_step_um=dz,references=items,
        N_ids=N,N_complete=E,occupied_planes_histogram={str(k):n for k,n in sorted(planes.items())},
        volume_um3=dict(Q10=q[0],median=q[1],Q90=q[2],quantile='LINEAR',count=E),
        contrast=dict(K=K,complete=E,coverage=K/E if E else None,
                      state='OBSERVED' if K else 'NOT_AVAILABLE',
                      reason=None if K else 'NO_REGISTERED_TRAIN_NATIVE_CONTRAST'),
        suggested_V_min_um3=q[0],proposal_state='REVIEW_REQUIRED' if E else 'INSUFFICIENT_TRAIN_SUPPORT',
        completeness_scope='NO_CONTACT_WITH_OBSERVED_REFERENCE_BOUNDARY; CORE_ONLY_GT_CONSERVATIVE',
        CHECK_used=False,scientific_qualification=False,auto_profile_applied=False)))
