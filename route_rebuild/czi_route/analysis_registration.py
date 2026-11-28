"""Registered rigid physical maps used for descriptors, never to edit masks."""
import numpy as np
from .analysis_contracts import *

def map_point(point,unit,profile):
    if not profile:return dict(XYZ_um=None,reason='REGISTERED_ANATOMY_MISSING',anatomy=None,side=None)
    verify_sealed(profile,'compass.analysis-registration/1');require(profile['project_id']==unit['project_id'] and profile['unit']=='um' and profile.get('source_hashes'),'ANALYSIS_REGISTRATION','Нужны зарегистрированные физические координаты проекта и evidence.')
    entry=profile.get('scenes',{}).get(unit['scene_id'])
    if not entry:return dict(XYZ_um=None,reason='REGISTERED_SCENE_TRANSFORM_MISSING',anatomy=None,side=None)
    require(entry['grid_sha256']==identity(unit['grid']),'ANALYSIS_REGISTRATION','Трансформ относится к другой физической сетке.')
    matrix=np.asarray(entry['matrix_4x4'],float);require(matrix.shape==(4,4) and np.isfinite(matrix).all() and np.allclose(matrix[3],[0,0,0,1],atol=1e-10) and np.allclose(matrix[:3,:3].T@matrix[:3,:3],np.eye(3),atol=1e-8) and np.isclose(np.linalg.det(matrix[:3,:3]),1,atol=1e-8),'ANALYSIS_REGISTRATION','Поддерживается проверенное жёсткое отображение в мкм; изменение масштаба требует отдельного контракта.')
    result=matrix@np.r_[point,1.];return dict(XYZ_um=result[:3].tolist(),reason=None,anatomy=entry.get('anatomy'),side=entry.get('side'),profile_id=profile['id'],coordinate_uncertainty_um=entry.get('uncertainty_um'),descriptor_scope='REGISTERED_PHYSICAL_MAP_NOT_MASK_TRANSFORM')
