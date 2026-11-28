"""Two synthetic n, independently addressed FIT and CHECK sections, no biological data."""
from pathlib import Path

import numpy as np

from czi_route import experiment_comparison as C, experiment_manager as E
from czi_route import experiment_raw_inventory as I, experiment_raw_metadata as X, experiment_raw_repeats as G
from czi_route import experiment_fluorometry_protocol as P
from czi_route.analysis_contracts import TARGETS, identity, sealed
from czi_route.project import Project

DAY=('2026-01-01T00:00:00Z','2026-01-02T00:00:00Z')
T=TARGETS[0]


def proof(unit=None):
    value=dict(author='QA',basis='Известные отсчёты, геометрия и режим синтетического контроля',
               source_sha256='c'*64)
    return dict(value,unit=unit) if unit else value


def facts(**values):
    return {k:[X.evidence(k,v,X.NUMERIC.get(k),'fixture', 'c'*64)] for k,v in values.items()}


def mode_scope(key):
    return dict(configuration_key=key,valid_from=DAY[0],valid_until=DAY[1],
                sessions=['SYN session'],stain_batches=['SYN B1','SYN B2'], range_adu=[0,100],
                maximum_saturation_fraction=0.,linearity=proof(),stability=proof())


def create(root,*,count=2):
    exp=Path(root)/'experiment'
    root.mkdir(parents=True,exist_ok=True)
    E.create(exp,'M06b · Синтетический эксперимент',managed=True)
    pids=[]
    for n in range(count):
        directory=root/f'synthetic-{n}'
        p=Project(directory,title=f'Животное {n+1}')
        pids.append(p.meta('id'))
        p.close()
        E.add_project(exp,directory,f'SYN animal {n+1}',environment='SYNTHETIC')
    factor=dict(factor_id='group',label='Группа',kind='categorical',role='FACTOR',
                levels=[dict(level_id=x,label=x) for x in ('A','B')])
    C.save_design(exp,C.design([factor]),{pid:dict(values={'group':'A' if i==0 else 'B'})
                                           for i,pid in enumerate(pids)},
                  expected=C.revisions(E.read(exp),C.read_registry(exp)))
    return exp,pids


def field(pid,scene,target,section,mode,frame='SYN µm',*,stage_x=4.5,stain='SYN B1',stage_z=0.):
    sha=identity(dict(pid=pid, scene=scene))
    n=TARGETS.index(target)
    native=dict(sha256=sha,selectors=dict(S=0),channel_index=n,shape_yx=[8,8],
                spacing_xyz_um=[1.,1.,1.],source_z=[0])
    source=I._field(pid,scene,target,native=native,filename=scene+'.czi',core_z=[0],volume=64.)
    source['archive_statistics']=dict(raw_support=dict(V_RAW=64.),unit='ADU',
              whole_raw=dict(V_um3=64.,minimum=1,maximum=61,digital_endpoint_fraction=0.))
    source=dict(source, archive_statistics=source['archive_statistics'])
    common=facts(instrument='SYN serial', acquisition_mode='CAMERA',detector='SYN CCD',
                 detector_mode='SYN linear',filter='F01',storage_bits=16,saturation_limit=4096,
                 objective='60x',objective_na=1.3,magnification=60,immersion='Oil',gain=1+mode,
                 offset=0,binning='1x1',wavelength=(488,647,405)[n],laser_power=1,
                 raw_transform=X.RAW_TRANSFORM,processing='NONE',exposure=.002,
                 target_identity=target,session_id='SYN session',stain_batch=stain,
                 stage_frame=frame,stage_x=stage_x,stage_y=4.5,stage_z=stage_z,stage_rotation=0.,
                 stage_z_direction=1,optical_section=1.,section_id=section,time_start=DAY[mode],time_end=DAY[mode])
    h=dict(elements=common,coverage_by_z={'0':1},axes=dict(S=0),shape_yx=[8,8],
           spacing_xyz_um=native['spacing_xyz_um'],native_z=native['source_z'],mosaic=False,
           pixel_type='gray16',header_channel=target,raw_positions={},focus=['0'],center_native=None,
           name=scene,positions_grid_verified=True,time_complete=True)
    meta=dict(id='f'*64,metadata_sha256='e'*64,bytes=1000,path=source['filename'])
    member=dict(biological_unit_id=f'{pid}',environment='SYNTHETIC',values={})
    return I._row(source,member,meta,h,None,{},False,None)


def square(x0,x1,y0,y1):
    return [[x0,y0],[x1,y0],[x1,y1],[x0,y1]]


def map_inputs(expid,row):
    zones={key:dict(xy_um=square(x,x+2,.5,8.5),z_um=[-.5,.5])
           for key,x in (('TARGET',.5),('REFERENCE',2.5),('BG_TARGET',4.5),('BG_REFERENCE',6.5))}
    anatomy=P.parse(dict(schema=P.ANATOMY,experiment_id=expid,environment='SYNTHETIC',
                            strata=dict(core=dict(side='LEFT',level='SYN medial',regions=zones)),independent_landmarks=proof()))
    points=[[1.,1.,0.],[2.,1.,0.],[1.,2.,0.]]
    separate=[[2.,2.,0.]]
    review=P.registration(dict(experiment_id=expid,environment='SYNTHETIC',anatomy_id=anatomy['id'],
               section_id=row['physical']['section_id'],frame=row['physical']['frame'],
               biological_unit_id=row['biological_unit_id'], stratum='core',side='LEFT',level='SYN medial',xy_sign=1,z_sign=1,
               maximum_registration_error_um=.01,review=proof('um'),fit=dict(atlas=points,field=points),
               validation=dict(atlas=separate,field=separate)))
    return anatomy,review


def fixture(root,*,number_sites=5):
    exp,pids=create(root)
    req=I.request(exp)
    members=req['members']
    rows=[]
    readers={}
    for t in TARGETS:
        for section in range(number_sites):
            pid=pids[int(section>=number_sites-2)]
            for mode in (0,1):
                scene=f'S{section}-{mode}'
                r=field(pid,scene,t,f'section-{section}',mode)
                r.update({k:members[pid][k] for k in ('biological_unit_id','environment','values')})
                z=np.arange(8,dtype=np.uint16)
                raw=1+2*(z+z[:,None])
                readers[r['id']]=raw if mode==0 else 2*raw+3
                rows.append(r)
    pairs=G.search(rows)
    r_by_id={r['id']:r for r in rows}
    registrations=[]
    for p in pairs['pairs']:
        a,b=(r_by_id[p[k]] for k in ('left','right'))
        roles='FIT' if a['project_id']==pids[0] else 'CHECK'
        fit=[[1.,1.,0.],[2.,1.,0.],[1.,2.,0.]]
        val=[[2.,2.,0.]]
        review=dict(schema=G.REGISTRATION,pair_id=p['id'],same_tissue_confirmed=True,
                    author='QA',evidence='Синтетический линейный отклик',role=roles,
                    max_error_um=.01,edge_margin_um=0.,pixel_exclusions_reviewed=True,
                    fit=dict(left=fit,right=fit),validation=dict(left=val,right=val))
        registrations.append(G.register(p,a,b,review,proof()))
    inv=sealed(dict(schema=I.INVENTORY,domain=I.DOMAIN,experiment_id=req['experiment_id'],id=None,
                request_id=req['id'],members=members,rows=rows,registrations=registrations,
                repeat_search=pairs,group_factors=['group'],time_factors=[],design=req['design'],
                parent=None,source_index=I._source_index(rows),scientific_qualification=False))
    I.validate_inventory(inv)
    return exp,inv,pids,readers


def protocols(inv,target,*,domain=P.CORE,anatomy=None,background=None):
    rows=[r for r in inv['rows'] if r['target']==target]
    a,b=(r['configuration_key'] for r in rows[:2])
    base=dict(experiment_id=inv['experiment_id'],environment='SYNTHETIC',target=target)
    direct=P.parse(dict(base,schema=P.DIRECT,domain=domain,anatomy_id=anatomy,background=background,
                        root=b,eligible_depth_um=1.,scale_unit='ADU',scopes=[mode_scope(b)],review=proof(),matched_support=proof()))
    limits=dict(maximum_registration_error_um=(.05,'um'),minimum_coverage=(.99,'fraction'),
                maximum_saturation_fraction=(0.,'fraction'),maximum_abs_bias_adu=(.01,'ADU'),
                maximum_p95_residual_adu=(.01,'ADU'),range_edge_tolerance_adu=(1.,'ADU'),
                minimum_range_width_adu=(20.,'ADU'),sample_pitch_um=(1.,'um'))
    plan=P.parse(dict(base,schema=P.BRIDGE_PLAN,review=proof(),inventory_id=inv['id'],direct_profile_id=direct['id'],
            source_configuration=a,root_configuration=b,scopes=[mode_scope(a)],variance_ratio=4.,
            error_variances_adu2=[1.,4.],variance_evidence=proof('ADU^2'),
            **{k:v[0] for k,v in limits.items()},limit_evidence={k:proof(v[1]) for k,v in limits.items()},
            source_range_adu=[1,29],root_range_adu=[5,61],edges_adu=[1,15,29],
            minimum_points_per_bin=8,minimum_sites={'FIT':2,'CHECK':2},
            pairs={r['id']:dict(bleaching=proof(),illumination=proof(),tissue_identity=proof())
                   for r in inv['registrations'] if r['scope'][-1]==target}))
    return direct,plan
