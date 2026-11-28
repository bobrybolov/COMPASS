"""Explicit P09 orientation plans, float-field interpolation and durable stages.

Definition: segmentation_routes_v0_3.json. GPU/device qualification is external.
No masks are interpolated. Adaptive acquired-YX differs from the dense reference.
"""
from __future__ import annotations
import math
from pathlib import Path
import numpy as np
from .core import atomic_json,file_hash
from .remote_contracts import digest,read_json,require

ADAPTIVE='ADAPTIVE_ORTHOGONAL_3D'
DENSE='DENSE_ORTHOGONAL_3D_REFERENCE'

def indices(length,stride):
    require(type(length) is int and length>0 and type(stride) is int and stride>0,'BLOCKED_GEOMETRY','Неверная длина/шаг.')
    return sorted(set(range(0,length,stride))|{length-1})

def make_plan(shape,spacing,route,D_reference=None):
    spec=Path(__file__).parent/'spec';manifest=read_json(spec/'GPU_NEXT_SOURCE_MANIFEST.json')
    source=manifest['documents'][0];require(source['id']=='SEGMENTATION_ROUTES' and file_hash(spec/source['path'])==source['sha256'],'ROUTE_SOURCE_CHANGED','Изменился закреплённый источник маршрутов.')
    require(route in (ADAPTIVE,DENSE),'UNSUPPORTED_ROUTE','Нужен явный ортогональный маршрут.')
    require(len(shape)==3 and all(type(n) is int and n>0 for n in shape),'BLOCKED_GEOMETRY','Нужна ZYX shape.')
    require(len(spacing)==3 and all(type(x) in (int,float) and math.isfinite(x) and x>0 for x in spacing),'BLOCKED_GEOMETRY','Нужны положительные физические шаги.')
    dz,sy,sx=spacing
    require(math.isclose(sx,sy,rel_tol=1e-9,abs_tol=1e-12),'BLOCKED_GEOMETRY','Не квалифицирована неквадратная XY-сетка.')
    reference=D_reference or {};reason='DENSE_REFERENCE';ry=rx=1
    if route==ADAPTIVE:
        require(reference.get('source_role') in ('TRAIN','CALIBRATION') and reference.get('frozen_before_CHECK') is True,'D_REFERENCE_NOT_FROZEN','Нужен TRAIN/calibration-frozen reference, независимо от CHECK и текущих предсказаний.')
        values=[reference.get('D_y_um'),reference.get('D_x_um')]
        valid=all(type(x) in (int,float) and math.isfinite(x) and x>0 for x in values)
        if valid:
            ry=max(1,math.floor(min(dz/sy,values[0]/(4*sy))))
            rx=max(1,math.floor(min(dz/sx,values[1]/(4*sx))))
            reason='TRAIN_CALIBRATION_FROZEN_K4_PROVISIONAL'
        else:reason='SIZE_ESTIMATE_UNAVAILABLE_DENSE'
    virtual_z=int(shape[0]*dz/sy)
    require(virtual_z>0,'BLOCKED_GEOMETRY','Виртуальная Z-сетка пуста.')
    field_shape=[virtual_z,shape[1],shape[2]] if route==DENSE else list(shape)
    result=dict(schema='compass.orthogonal-plan/1',route_id=route,route_revision='0.3',shape_zyx=list(shape),spacing_zyx_um=list(spacing),
                field_shape_zyx=field_shape,virtual_Z=virtual_z,YX=indices(field_shape[0],1),ZX=indices(shape[1],ry),ZY=indices(shape[2],rx),
                stride_ZX=ry,stride_ZY=rx,D_reference=reference,D_reference_sha256=digest(reference),reason=reason,
                interpolation='LINEAR_FLOAT32_PRESERVE_SAMPLED_VALUES',logit_basis='THREE_ORIENTATION_SUM',
                YX_basis='ACQUIRED_Z' if route==ADAPTIVE else 'PINNED_VIRTUAL_Z_DENSE_REFERENCE',k=4,source_sha256=source['sha256'])
    result['plan_sha256']=digest(result);return result

def validate_plan(plan):
    expected=make_plan(plan['shape_zyx'],plan['spacing_zyx_um'],plan['route_id'],plan['D_reference'])
    require(plan==expected,'ROUTE_PLAN_CHANGED','Изменён frozen план ортогонального расчёта.')

def interpolate(values,positions,length,axis):
    require(isinstance(values,np.ndarray) and values.dtype==np.float32 and np.isfinite(values).all(),'FIELD_LAYOUT','Интерполируются только конечные float32 fields.')
    require(positions and positions==sorted(set(positions)) and positions[0]==0 and positions[-1]==length-1 and all(type(x) is int for x in positions),'FIELD_COVERAGE','Нужны оба края и полное покрытие float fields.')
    require(values.shape[axis]==len(positions),'FIELD_COVERAGE','Не совпало число sampled fields.')
    if positions==list(range(length)):return values.copy()
    source=np.moveaxis(values,axis,0);result=np.empty((length,*source.shape[1:]),np.float32)
    for i,position in enumerate(positions):result[position]=source[i]
    for i,(left,right) in enumerate(zip(positions[:-1],positions[1:])):
        for p in range(left+1,right):
            t=np.float32((p-left)/(right-left))
            result[p]=source[i]*(np.float32(1)-t)+source[i+1]*t
    return np.moveaxis(result,0,axis)

def fuse(samples,plan):
    validate_plan(plan);z,y,x=plan['field_shape_zyx']
    expected={'YX':(y,x,3),'ZX':(z,x,3),'ZY':(z,y,3)}
    for orientation in expected:
        require(set(samples[orientation])==set(plan[orientation]),'FIELD_COVERAGE','Неполное покрытие ориентации.',orientation=orientation)
        require(all(a.dtype==np.float32 and a.shape==expected[orientation] and np.isfinite(a).all() for a in samples[orientation].values()),'FIELD_LAYOUT','Неверные sampled float fields.')
    yx=np.stack([samples['YX'][p] for p in plan['YX']])
    zx=interpolate(np.stack([samples['ZX'][p] for p in plan['ZX']],axis=1),plan['ZX'],y,1)
    zy=interpolate(np.stack([samples['ZY'][p] for p in plan['ZY']],axis=2),plan['ZY'],x,2)
    result=np.empty((z,y,x,4),np.float32)
    result[...,0]=zx[...,0]+zy[...,0]
    result[...,1]=yx[...,0]+zy[...,1]
    result[...,2]=yx[...,1]+zx[...,1]
    result[...,3]=yx[...,2]+zx[...,2]+zy[...,2]
    require(np.isfinite(result).all(),'FAILED_NUMERICAL','Неконечные fused fields.')
    return result

class Fields:
    def __init__(self,root,binding):
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True);self.binding=digest(binding)
        path=self.root/'binding.json'
        if path.exists():require(read_json(path)==dict(binding_sha256=self.binding,binding=binding),'FIELD_CACHE_IDENTITY','Fields принадлежат другому input/model/profile/runtime.')
        else:atomic_json(path,dict(binding_sha256=self.binding,binding=binding))
    def load(self,name):
        require(name.replace('-','').replace('_','').isalnum(),'FIELD_NAME','Некорректное имя поля.')
        meta=self.root/(name+'.json');path=self.root/(name+'.npz')
        if not meta.exists():return None
        record=read_json(meta)
        require(record['binding_sha256']==self.binding and path.is_file() and file_hash(path)==record['sha256'],'FIELD_CACHE_CORRUPT','Повреждено сохранённое поле.')
        with np.load(path,allow_pickle=False) as a:
            require(a.files==['field'],'FIELD_LAYOUT','Неверная структура сохранённого поля.')
            field=a['field']
        require(field.dtype==np.float32 and list(field.shape)==record['shape'] and np.isfinite(field).all(),'FIELD_LAYOUT','Неверные сохранённые float fields.')
        return field
    def commit(self,name,field):
        require(field.dtype==np.float32 and np.isfinite(field).all(),'FIELD_LAYOUT','Публикуются только конечные float32 fields.')
        old=self.load(name)
        if old is not None:
            require(np.array_equal(old,field),'FIELD_OVERWRITE','Повторная публикация другого поля запрещена.');return
        from .full_route_data import save_npz
        path=self.root/(name+'.npz');save_npz(path,dict(field=field))
        atomic_json(self.root/(name+'.json'),dict(binding_sha256=self.binding,sha256=file_hash(path),shape=list(field.shape)))
        require(np.array_equal(self.load(name),field),'FIELD_READBACK','Поле изменилось при сохранении.')

def calculate_fields(plan,store,predict,*,boundary=lambda:None,progress=lambda **kw:None,return_to_acquired=None):
    validate_plan(plan)
    fused=store.load('fused')
    if fused is not None:return fused,dict(network_planes=0,reused_fused=True)
    samples={o:{} for o in ('YX','ZX','ZY')};computed=reused=0
    for orientation in samples:
        for index in plan[orientation]:
            boundary();name=orientation+'-'+str(index);field=store.load(name)
            if field is None:
                field=predict(orientation,index)
                store.commit(name,field);computed+=1
            else:reused+=1
            samples[orientation][index]=field
            progress(stage='ORTHOGONAL_'+orientation,planned_planes=sum(len(plan[o]) for o in ('YX','ZX','ZY')),network_planes=computed,reused_planes=reused,orientation_index=index)
    boundary();fused=fuse(samples,plan)
    if plan['route_id']==DENSE:
        require(return_to_acquired is not None,'FIELD_GRID_TRANSFORM','Нужен pinned virtual→acquired transform.')
        fused=return_to_acquired(fused)
    require(fused.shape==(*plan['shape_zyx'],4) and fused.dtype==np.float32,'FIELD_LAYOUT','Fused fields не на acquired ZYX.')
    store.commit('fused',fused);progress(stage='FLOWS_COMMITTED',planned_planes=sum(len(plan[o]) for o in ('YX','ZX','ZY')),network_planes=computed,reused_planes=reused)
    return fused,dict(network_planes=computed,reused_planes=reused,reused_fused=False)
