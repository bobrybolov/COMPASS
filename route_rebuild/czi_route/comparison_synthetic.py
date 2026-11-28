"""Analytic, explicitly non-Cellpose fixture for the complete comparison route."""
import numpy as np
from .core import TARGETS
from .remote_contracts import digest,fields,require
from .comparison_contracts import ARMS

def fixture_request(cfg):
    fields(cfg,(),('fixture_scenes','fixture_scope','fixture_blocked'))
    count=cfg.get('fixture_scenes',4);scope=cfg.get('fixture_scope','CHECK')
    require(type(count) is int and 1<=count<=1000 and scope in ('CHECK','PROJECT') and (scope!='CHECK' or count==4),'ABC_CHECK_ROSTER','SYN CHECK содержит четыре стека.')
    blocked=cfg.get('fixture_blocked',[]);require(isinstance(blocked,list) and all(type(i) is int and 0<=i<count*9 for i in blocked))
    plan=dict(schema='compass.comparison-plan/1',project_id='SYNTHETIC',scope=scope,scene_ids=['SYN_'+str(i) for i in range(count)],profile_set_sha256=digest('ANALYTIC_NO_P09_TUNING'),environment_kind='SYNTHETIC',CHECK_tuning=False,biological_n=1,GT_bias='ANALYTIC_PHANTOM_NOT_OWNER_GT')
    ph=digest(plan);units=[]
    for scene in plan['scene_ids']:
        for target in TARGETS:
            for arm in ARMS:
                a=dict(scene_id=scene,target=target,role='CHECK' if scope=='CHECK' else 'OTHER_PROJECT_SCENE',blockers=['SYNTHETIC_BLOCKED_INPUT'] if len(units) in blocked else [])
                c=dict(schema='compass.comparison-unit/1',plan_sha256=ph,project_id='SYNTHETIC',scope=scope,arm_id=arm,model_role='FINETUNED' if arm==ARMS[2] else 'BASE_PRETRAINED',source_sha256=digest(scene),raw=None,GT=None,profile_set_sha256=plan['profile_set_sha256'])
                units.append(dict(application=a,comparison=c))
    return dict(plan=plan,plan_sha256=ph,units=units)

def arrays(args):
    """Deterministic IDs with a miss, split and FP; C is analytic ground truth."""
    z,y,x=np.mgrid[:7,:24,:24];truth=np.zeros(z.shape,np.uint32)
    truth[(z>=2)&(z<=4)&((y-8)**2+(x-8)**2<16)]=11
    truth[(z>=2)&(z<=4)&((y-16)**2+(x-16)**2<16)]=37
    raw=(300+40*z+3*y+2*x+(truth>0)*1500).astype(np.uint16)
    image=(raw.astype(np.float32)-raw.min())/(raw.max()-raw.min())
    arm=args['comparison']['arm_id'];labels=truth.copy()
    if arm==ARMS[0]:labels[labels==37]=0;labels[2:5,3:5,18:20]=83
    if arm==ARMS[1]:labels[(labels==37)&(x>16)]=81
    grid=dict(axes='ZYX',context_source_z=list(range(7)),core_source_z=[2,3,4],master_source_z=list(range(7)),spacing_zyx_um=[2.,1.,1.],shape_yx=[24,24],origin_xyz_um=[0.,0.,0.],coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF',coordinate_frame='SCENE_LOCAL')
    native=dict(role='NATIVE_RAW',source_kind='ANALYTIC_SYNTHETIC_NATIVE',axes='ZYX',coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF',transform='VERIFIED_AXIS_ALIGNED_PHYSICAL_FOOTPRINTS',source_identity=args['comparison']['source_sha256'],unit='ADU',spacing_zyx_um=grid['spacing_zyx_um'],origin_xyz_um=grid['origin_xyz_um'],source_z=grid['context_source_z'])
    return image,labels,truth[2:5],raw,grid,native
