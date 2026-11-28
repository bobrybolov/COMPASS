"""Exact physical supports and native object features for the common reference."""
from collections import defaultdict
from pathlib import Path

import numpy as np

from . import analysis_input_passport as P, experiment_cluster_model as M
from .analysis_contracts import inside, require, verify_sealed, identity, RouteError
from .core import check_cancel


def acquired_morphology(scalars, acquired_z):
    """Map an addressed field record to the same physical axes as the archive reader."""
    return M.features({'context':dict(scalars, occupied_source_z=sorted(set(acquired_z or ())))})


class Dataset:
    def __init__(self,path):
        self.path=Path(path)
        if self.path.is_file():
            self.path=self.path.parent
        self.path=self.path.resolve()
        data,manifest=P._read_bytes(inside(self.path,'snapshot.json'),32*1024**2)
        self.snapshot=verify_sealed(P._json(data),P.SNAPSHOT)
        self.id=self.snapshot['snapshot_id']
        data,proof=P._read_bytes(inside(self.path,'commit.json'),32*1024**2)
        value=verify_sealed(P._json(data),'compass.analysis-commit/1')
        require(value['kind']=='DATASET_NUMERIC' and value['files']['snapshot.json']==manifest
                and value['binding']=={'snapshot_id':self.id},
                'CLUSTER_SOURCE','Связь численного снимка и commit изменилась.')
        self.files=value['files']
        self.pin=dict(numeric_id=self.snapshot['id'],snapshot_id=self.id,manifest_sha256=manifest,
                      commit_sha256=proof,source_project_id=self.snapshot['project_id'])

    def rows(self,table,cancel=None):
        spec=self.snapshot['tables'].get(table)
        if spec is not None:
            for row,*_ in P._addressed_rows(self.path,self.id,table,spec,self.files,set(),cancel):
                yield row

    def units(self,target=None,cancel=None):
        by={}
        for u in self.rows('MODEL_PROVENANCE',cancel):
            if target and u['target']!=target:
                continue
            key=u['scene_id'],u['target']
            require(key not in by and u['project_id']==self.pin['source_project_id'],
                    'CLUSTER_SOURCE_ROSTER','Снимок содержит несколько поколений одного поля.')
            by[key]=u
        return by


def optical_scale(target,scene,unit,row,photos):
    """Use the frozen M06b detector scope on the exact native object's support."""
    from . import experiment_fluorometry_protocol as P6, experiment_fluorometry as F
    from .experiment_raw_inventory import _depth
    if not photos:
        return None,'WAIT_COMMON_FLUORESCENCE'
    direct=photos['direct']
    native=(unit.get('native') or {})
    raw=(row.get('fluorescence') or {}).get('context') or {}
    limits=[raw.get('minimum'),raw.get('maximum')]
    extent=(row.get('context') or {}).get('volume_um3')
    ro=photos['rows'].get(scene)
    if ro is None or ro['native'] is None:
        return None,'WAIT_FIELD_NATIVE_ACQUISITION_PASSPORT'
    depth=_depth(ro)
    if depth is None or not np.isclose(depth,direct['eligible_depth_um'],rtol=0,atol=1e-6):
        return None,'FLUORO_DEPTH_MISMATCH'
    source=ro['native']
    d=native.get('scene') or {}
    address=source['sha256'],source['selectors'],source['channel_index']
    if address!=((native.get('file') or {}).get('sha256'),d.get('selectors'),(d.get('channel_map') or {}).get(target)):
        return None,'NATIVE_OBJECT_ADDRESS_MISMATCH'
    if native.get('kind')!='ORIGINAL_CZI' or native.get('registration')!='VERIFIED_SAME_SOURCE_SCENE_AXES':
        return None,'NATIVE_OBJECT_ADDRESS_MISMATCH'
    if (not all(M.numeric(v) for v in [extent,raw.get('V_um3'),raw.get('q_raw_J_over_V'),*limits])
            or extent<=0 or not np.isclose(extent,raw['V_um3'],rtol=1e-7,atol=1e-8)
            or not 0<=limits[0]<=raw['q_raw_J_over_V']<=limits[1]
            or raw.get('unit')!='ADU' or row['fluorescence'].get('source_identity')!=source['sha256']):
        return None,'WAIT_COMPLETE_NATIVE_OBJECT_SIGNAL'
    if raw.get('digital_endpoint_fraction')!=0.:
        return None,'NATIVE_OBJECT_CLIPPED_OR_UNKNOWN'
    limit=ro['raw'].get('detector_limit_adu')
    if not M.numeric(limit) or limits[1]>=limit:
        return None,'NATIVE_OBJECT_SATURATION_UNKNOWN_OR_PRESENT'
    if ro['configuration_key']==direct['root']:
        scales=direct['scopes']
        a,b=1.,0.
        bound=[0.,65535.]
    else:
        choices=[b for b in photos['bridges'] if any(P6.matches(ro,s) for s in b['plan']['scopes'])]
        if len(choices)!=1:
            return None,'WAIT_UNIQUE_VALIDATED_FLUORESCENCE_BRIDGE'
        fit=choices[0]['fit']
        a,b,bound=fit['a'],fit['b'],fit['range_adu']
        scales=choices[0]['plan']['scopes']
    gate=dict(V_raw=extent,V_expected=extent,range_adu=limits,saturation=0.,digital_endpoint=0.)
    why=F._scope(ro,scales,gate,bound,0.,1.)
    return (None,why) if why else (float(a*raw['q_raw_J_over_V']+b),None)


def photo_evidence(root,state,dataset,project,target,direct_id,cancel):
    """Bind the current RAW inventory by numerical commit, not by scene name alone."""
    from . import experiment_raw_inventory as I, experiment_fluorometry_registry as R, experiment_fluorometry_protocol as P6
    if direct_id is None:
        return None
    refs=state.get(R.SLOT,{})
    if direct_id not in refs:
        return None
    direct=R.load(root,refs[direct_id])
    require(direct['schema']==P6.DIRECT and direct['target']==target
            and direct['environment']==dataset.snapshot['environment'] and direct['background'] is None
            and direct['domain'] in (P6.CORE,P6.MASK),
            'CLUSTER_SCALE','Эталон связан с другой шкалой M06b.')
    rows={}
    inventories={}
    for ref in sorted(state.get(I.SLOT,{}).values(),key=lambda r:r['revision'],reverse=True):
        check_cancel(cancel)
        if project not in ref['projects']:
            continue
        inv=I.load(root,ref)
        selected=[r for r in inv['rows'] if r['project_id']==project and r['target']==target
                  and all((r.get('archive') or {}).get(k)==v for k,v in dataset.pin.items())]
        for row in selected:
            if row['scene_id'] not in rows:
                rows[row['scene_id']]=row
                inventories[row['scene_id']]=inv['id']
        if any(selected):
            break  # One immutable inventory per project/snapshot and channel.
    bridges=[]
    for ref in refs.values():
        if ref['schema']==P6.BRIDGE and ref['target']==target and ref['environment']==direct['environment']:
            value=R.load(root,ref)
            if value['state']=='VALIDATED' and value['plan']['direct_profile_id']==direct_id:
                bridges.append(value)
    return dict(direct=direct,bridges=sorted(bridges,key=lambda v:v['id']),rows=rows,inventories=inventories)


def photo_pins(photo):
    if photo:
        return dict(direct=photo['direct']['id'],bridges=[v['id'] for v in photo['bridges']],
                    inventories=sorted(set(photo['inventories'].values())))
    return None


def population(dataset,target,p10_id,*,root,state,project,mode,scale_id=None,roles=('PROJECT',),
               selected=None,cancel=None,cohort='QC_SELECTED',frozen_photo=None,fit=False):
    units=dataset.units(target,cancel)
    fields={}
    roster=dataset.snapshot['summary']['cohorts']
    require(cohort in roster, 'CLUSTER_COHORT','В снимке отсутствует выбранный состав полей.')
    scene_scope=set(roster[cohort]['scene_ids'])
    release=receipt=None
    if not fit and dataset.snapshot['environment']=='REAL' and any(u.get('channel_release_id') for u in units.values()):
        from .learning_channel_catalog import selection
        from .experiment_manager import read
        active=selection(root,read(root),project,target)
        check=active.get('check') or {}
        if active['state']=='TECHNICAL_READY' and check.get('state')=='LOCAL_CHECK_PASSED':
            release=active['release']
            receipt=check.get('receipt_id')
    for scene in sorted(scene_scope if selected is None else scene_scope.intersection(selected)):
        u=units.get((scene,target))
        if u and u['role'] not in roles:
            continue
        pin={k:u.get(k) for k in ('model_sha256','profile_sha256','inference_profile_sha256',
             'model_input_contract_sha256','preparation_policy_sha256')} if u else {}
        release_id=u.get('channel_release_id') if u else None
        same_release=(dataset.snapshot['environment']=='SYNTHETIC' or bool(release and receipt
                      and release['id']==release_id and release['weights']['sha256']==pin.get('model_sha256')
                      and identity(release['inference'])==pin.get('inference_profile_sha256')
                      and identity(release['assembly']['profiles'][target] if release['assembly'] else
                                   release['inference'])==pin.get('profile_sha256')))
        operator=identity(dict(pin,release=release_id)) if same_release and P.is_sha(release_id) and all(
                          map(P.is_sha,pin.values())) else None
        fields[scene]=dict(scene_id=scene,unit_key=u['unit_key'] if u else None,volume_um3=None,N_P10=None,
                           reason='WAIT_COMMON_P10_ON_FIELD' if u else 'WAIT_CHANNEL_FIELD',
                           operator=operator,check_receipt=receipt if operator else None,
                           support_key=None,origin=None,object_records=[])
    for record in dataset.rows('SUPPORTS',cancel):
        field=fields.get(record['scene_id'])
        if (not field or record['target']!=target or record['domain']!='GUARD'
            or record['depth']!='OBSERVED_CORE' or record['filter']!='ALL_IDS'):
            continue
        require(field['support_key'] is None and record['unit_key']==field['unit_key'],
                'CLUSTER_FIELD_SUPPORT','Повторена или заменена опора поля.')
        field['support_key']=record['support_key']
        v,n=record['V'],record['N_P10']
        if M.numeric(v) and v>=0 and (type(n) is int and n>=0 or v==0 and n is None):
            field.update(volume_um3=float(v),N_P10=n or 0,reason=None)
    need_ids=defaultdict(set)
    for row in dataset.rows('OBJECTS',cancel):
        field=fields.get(row['scene_id'])
        if not field or row['target']!=target:
            continue
        require(row['source_unit_key']==field['unit_key'] and row['role'] in roles,
                'CLUSTER_SOURCE_ROSTER','Объект ссылается на другое поле, канал или роль.')
        require(row['object_key'] not in need_ids[row['scene_id']], 'CLUSTER_OBJECT_ADDRESS','Повторён исходный объект.')
        need_ids[row['scene_id']].add(row['object_key'])
        field['object_records'].append(row)
    photo=photo_evidence(root,state,dataset,project,target,scale_id,cancel) if mode==M.JOINT else None
    if fit:
        require(photo_pins(photo)==frozen_photo,'CLUSTER_PHOTOMETRY_CHANGED',
                'Изменилась калибровка RAW. Закрепите новый план подбора эталона.')
    defs=M.definitions(mode)
    eligible=[]
    lost=[]
    for scene,field in fields.items():
        check_cancel(cancel)
        objects=field.pop('object_records')
        unit=units.get((scene,target),{})
        guards={(r.get('guard') or {}).get('reference_id') for r in objects}
        declared=unit.get('p10_reference_id')
        if field['reason'] is None and (guards and guards!={p10_id} or
                                        ((declared or (next(iter(guards)) if guards else None))!=p10_id)):
            field.update(volume_um3=None,N_P10=None,reason='WAIT_COMMON_P10_ON_EXACT_SNAPSHOT')
        field.update(objects=len(objects),complete=sum(r['observed_complete'] is True for r in objects),numeric=0)
        field['origin']=dict(unit_key=field['unit_key'],support_key=field['support_key'],snapshot_id=dataset.id)
        if field['reason']:
            continue
        tracked=0
        for row in objects:
            item=dict(object_key=row['object_key'],object_id=row['id'],scene_id=scene,
                      field_key=project+'/'+scene,unit_key=field['unit_key'])
            admitted=row['observed_complete'] is True and (row['domains'].get('GUARD') or {}).get('P10') is True
            if not admitted:
                lost.append(dict(item,eligible=False,reason='CENSORED' if not row['observed_complete'] else 'OUTSIDE_P10'))
                continue
            require((row.get('guard') or {}).get('eligible') is True,'CLUSTER_OBJECT_GUARD','ID не совпал с общей рамкой.')
            tracked+=1
            values=M.features(row)
            why=None
            if mode==M.JOINT:
                values['q_raw_common'],why=optical_scale(target,scene,unit,row,photo)
            if why or not M.ready(values,defs):
                lost.append(dict(item,eligible=True,features_available=False,reason=why or 'MISSING_FROZEN_FEATURE'))
            else:
                field['numeric']+=1
                eligible.append(dict(item,values=values))
        require(tracked==field['N_P10'],'CLUSTER_OBJECT_ROSTER','ID объектов и N_P10 опоры расходятся.')
    return list(fields.values()),eligible,lost,photo_pins(photo)


def train_gt(root,source,manager,reference,cancel):
    """Native anatomical morphology from exact registered TRAIN GT."""
    from .learning_data import arrays, require_volume_reference
    from .analysis_geometry import measure
    from .measurement_guard import evaluate
    require(source['role']=='TRAIN' and source['target'] in reference['D95_xyz_um'],
            'CHECK_FIREWALL','Для подбора допускается только зарегистрированный TRAIN.')
    require_volume_reference(source)
    check_cancel(cancel)
    _,labels,support=arrays(root,source)
    geometry=source['geometry']; spacing=geometry['spacing_zyx_um'];z=geometry['source_z']
    from .learning_af488 import freeze_geometry
    address=freeze_geometry(root,manager,[source],target=source['target'])[source['id']]
    native=address['native_spacing_zyx_um']
    grid=dict(axes='ZYX',coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF',
              context_source_z=z,core_source_z=z,shape_yx=list(labels.shape[1:]),spacing_zyx_um=spacing,
              origin_xyz_um=[0.,0.,0.])
    rows,_=measure(labels,support,grid,max_mesh_voxels=0)
    result=evaluate(rows,support,grid,source['target'],reference,
                    native_pitch_zyx=native,coordinate_error_xyz_um=[0.,0.,0.])
    field=address['project_id']+'/'+source['scene_id']
    definitions=M.definitions(M.MORPH)
    features=[]
    thresholds=dict(objects=len(rows),complete=sum(r['observed_complete'] for r in rows),
                    p10=sum(r['guard']['eligible'] is True for r in rows),numeric=0)
    for o in rows:
        values=M.features(o)
        if o['guard']['eligible'] is True and M.ready(values,definitions):
            features.append(dict(field_key=field,object_id=o['id'],
                         object_key=identity(dict(source=source['id'],id=o['id'])),
                         scene_id=source['scene_id'],values=values))
    thresholds['numeric']=len(features)
    return dict(field_key=field,source_id=source['id'],reason=result['reason'],
                volume_um3=result['V_guard_um3'],**thresholds),features
