"""Materialized method profiles. REAL deployment requires a two-TRAIN receipt."""
import copy,math
from pathlib import Path
from .remote_contracts import read_json,digest,require
from .core import file_hash
RECIPE_PATH=Path(__file__).parent/'spec/revisions/2026-11-05/XY_VOLUME_v0_1.json'
RECIPE=read_json(RECIPE_PATH)
RECIPE_SHA='9d75f3c660d4e07d818335f192e99f311d444d9d4e8bdb1628b1f64c0072781c'
require(file_hash(RECIPE_PATH)==RECIPE_SHA,'XV_RECIPE_CHANGED','Изменён закреплённый рецепт XY→3D.')
_SOURCES=RECIPE_PATH.parents[2]/'XY_VOLUME_SOURCE_MANIFEST.json'
require(file_hash(_SOURCES)=='423d6b7876e6ef320ab6dc11ef060d038473ea72e7a52420b2766092f35a4e55','XV_SOURCE_CHANGED','Изменена source matrix XY→3D.')
for _name,_hash in read_json(_SOURCES)['files'].items():require(file_hash(_SOURCES.parent/_name)==_hash,'XV_SOURCE_CHANGED','Изменён источник XY→3D.')
METHODS={'G0':'Базовая физическая сшивка','G1':'Граф · согласование трёх слоёв','U0':'uSegment3D · из XY'}

def profile(method,spacing,*,environment='SYNTHETIC',parameters=None,selection=None):
    require(method in METHODS,'XV_METHOD','Неизвестный метод сборки.')
    p=copy.deepcopy(RECIPE['useg']['params'] if method=='U0' else RECIPE['graph'])
    if method!='U0':p.update(L_max_um=max(10*spacing[1],2*spacing[0]),Z_max_um=spacing[0]*(1+1e-8))
    if parameters is not None:p=copy.deepcopy(parameters)
    v=dict(schema='compass.xy-volume-profile/1',revision='0.1',method=method,recipe_sha256=file_hash(RECIPE_PATH),environment_kind=environment,parameters=p,
        calibration=selection,scientific_qualification=False)
    validate(v,deploy=False);return v

def validate(v,deploy=True):
    require(v['schema']=='compass.xy-volume-profile/1' and v['method'] in METHODS and v['recipe_sha256']==file_hash(RECIPE_PATH),'XV_PROFILE_CHANGED','Изменён рецепт/профиль сборки.')
    p=v['parameters']
    if v['method']!='U0':
        require(set(p)==set(RECIPE['graph']),'XV_PROFILE','Нужен полный графовый профиль.')
        require(all(type(p[k]) in (int,float) and math.isfinite(p[k]) for k in ('tau_iou','L_max_um','Z_max_um','ambiguity_margin_iou')) and 0<p['tau_iou']<=1 and p['L_max_um']>0 and p['Z_max_um']>0 and 0<=p['ambiguity_margin_iou']<=1,'XV_PROFILE','Недопустимые физические gates.')
        require(all(math.isfinite(x) and 0<=x<=1e6 for x in p['edge_weights']) and len(p['edge_weights'])==3 and all(math.isfinite(p[k]) and 0<=p[k]<=1e6 for k in ('triple_weight','birth_cost','ambiguity_cost','numeric_tolerance')),'XV_PROFILE','Неверные стоимости.')
        require(0<p['solver_seconds']<=600 and 0<p['solver_nodes']<=10000000 and 0<p['maximum_variables']<=1000000,'XV_BUDGET','Нужны конечные solver budgets.')
    else:
        def same_structure(a,b):
            return isinstance(a,dict) and set(a)==set(b) and all(same_structure(a[k],v) if isinstance(v,dict) else not isinstance(a[k],dict) for k,v in b.items())
        require(same_structure(p,RECIPE['useg']['params']),'XV_PROFILE','Нужен полный явный набор uSegment3D parameters.')
        require(set(p)==set(RECIPE['useg']['params']) and p['gradient_descent']['do_mp'] is False and p['indirect_method']['n_cpu'] in (1,2,4,8),'XV_PROFILE','U0 требует явного serial/CPU профиля.')
        require(p['connected_component']['min_area']==1 and all(not x for x in p['postprocess_binary'].values()),'XV_PROFILE','Не разрешена скрытая морфология/size filtering.')
    if deploy and v['environment_kind']=='REAL':
        c=v.get('calibration');require(c and c.get('state')=='FROZEN' and c.get('role')=='TRAIN' and len(set(c['sources']))==2 and c['CHECK_used'] is False,'BLOCKED_ASSEMBLY_PROFILE','Нужен замороженный профиль двух TRAIN.')
        require(c.get('environment_kind')=='REAL','XV_SYNTHETIC_PROFILE','SYN TRAIN-профиль не применим к реальным данным.')
        from .xy_volume_check import validate_selection
        validate_selection(c,p,v['method'])
    return v

def candidates(method,spacing,distance_scale=None):
    from itertools import product
    base=profile(method,spacing,environment='REAL')['parameters'];c=RECIPE['calibration'];out=[]
    if method=='U0':
        for transform,decay,sigma in product(c['useg_transforms'],c['useg_decay'],c['useg_cluster_sigma']):
            p=copy.deepcopy(base);p['indirect_method']['dtform_method']=transform;p['gradient_descent']['gradient_decay']=decay;p['connected_component']['smooth_sigma']=sigma;out.append(p)
    else:
        scales=distance_scale or [base['L_max_um']]*3
        for tau,L in product(c['tau_iou'],scales):
            p=copy.deepcopy(base);p.update(tau_iou=tau,L_max_um=max(float(L),spacing[0]*(1+1e-6)));out.append(p)
        if method=='G1':
            out=[dict(copy.deepcopy(out[i]),triple_weight=w) for i,w in product((0,2,4,8),c['global_triplet_weights'])]
    unique={digest(p):p for p in out};return list(unique.values())[:c['maximum_candidates']]
