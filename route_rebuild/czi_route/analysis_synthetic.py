"""Explicit analytical Analysis fixture; no biological inputs, model or server."""
from pathlib import Path
import numpy as np
import tifffile
from .analysis_contracts import *
from .measurement_guard import register_reference
from .analysis_domains import register_tissue


def create_fixture(folder,*,scenes=3,objects_per_scene=2,missing_channel=False,project_id='ANALYTICAL_ANALYSIS_NOT_REAL'):
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=False);units=[];shape=(15,38,42) if objects_per_scene<=4 else (19,92,100);z=list(range(10,10+shape[0]));grid=dict(axes='ZYX',coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF',context_source_z=z,core_source_z=z[1:-1],shape_yx=list(shape[1:]),spacing_zyx_um=[1.25,1.,1.],origin_xyz_um=[0.,0.,0.]);rng=np.random.default_rng(42)
    for scene_index in range(scenes):
        scene='SYN_ANALYSIS_'+str(scene_index+1)
        masks={}
        for target in TARGETS:
            labels=np.zeros(shape,np.uint32)
            for i in range(objects_per_scene):
                zz=7+(i%2);yy=(10+(i//2)*15) if objects_per_scene<=4 else 8+(i//5)*19;xx=(12+(i%2)*18) if objects_per_scene<=4 else 9+(i%5)*19
                if target=='DAPI_nucleus':dz,dy,dx=1,1,1
                else:dz,dy,dx=1+(i%2),1+(i%3==0),1+(i%4==0)
                labels[zz-dz:zz+dz+1,yy-dy:yy+dy+1,xx-dx:xx+dx+1]=np.uint32(2**31+i+1)
            masks[target]=labels
        for target in TARGETS:
            entry=dict(project_id=project_id,scene_id=scene,target=target,variant='SYN_XY_ADAPTIVE|G0',source_kind='ANALYTIC_SYNTHETIC',state='READY',reason=None,role='PROJECT',grid=grid,source_file_id='INVENTED_CZI_'+str(scene_index//2),source_files=[],route='SLICE_2D_STITCH_ANISOTROPIC',mode='ADAPTIVE',method='G0',profile_sha256='a'*64,model_sha256='b'*64,prepared_input_sha256='c'*64,preparation_sha256='d'*64,runtime=dict(state='ANALYTICAL_SYN_NOT_CELLPOSE'),environment_kind='SYNTHETIC',logit_basis='YX_SINGLE')
            if missing_channel and scene_index==scenes-1 and target=='DAPI_nucleus':entry.update(state='MISSING',reason='EXPECTED_NOT_RECEIVED');units.append(entry);continue
            root=folder/scene/target;root.mkdir(parents=True);labels=masks[target];support=np.ones(shape,np.uint8)
            for name,array in [('labels',labels),('support',support)]:
                file=root/(name+'.ome.tif');tifffile.imwrite(file,array,metadata={'axes':'ZYX'},photometric='minisblack',compression='deflate');entry[name]=file_binding(file)
            raw=rng.integers(95,106,size=shape,dtype=np.uint16)
            for value in np.unique(labels):
                if value:raw[labels==value]=np.uint16(300+(int(value)%40)*25+scene_index*3)+rng.integers(0,10,size=int((labels==value).sum()),dtype=np.uint16)
            path=root/'native-raw.npy';np.save(path,raw,allow_pickle=False)
            entry['native']=dict(kind='SYNTHETIC_NPY',environment_kind='SYNTHETIC',role='NATIVE_RAW',file=file_binding(path),source_z=z,spacing_zyx_um=grid['spacing_zyx_um'],origin_xyz_um=grid['origin_xyz_um'],transform='VERIFIED_AXIS_ALIGNED_PHYSICAL_FOOTPRINTS',coordinate_error_xyz_um=[0.,0.,0.],registration='VERIFIED_SAME_SOURCE_SCENE_AXES',target=target,unit='SYNTHETIC_ADU',acquisition_family='ANALYTICAL_COMMON_ACQUISITION_NOT_REAL')
            units.append(entry)
    value=sealed(dict(schema='compass.analysis-input/1',project_id=project_id,environment_kind='SYNTHETIC',biological_n=1,units=units,upstream={}));atomic_json(folder/'input.json',value)
    calibration=[dict(target=t,observed_complete=True,scene_id='CAL'+str(i%3),role='CALIBRATION',context={'dimensions_xyz_um':[5.,5.,6.25]}) for t in TARGETS for i in range(24)]
    guard=register_reference(calibration,name='ANALYTICAL KNOWN CUBOIDS; NOT REAL GT',role='CALIBRATION',source_ids=['INVENTED_ANALYTIC_CUBOID_POPULATION'])
    tissue=register_tissue(project_id,authority='INVENTED WHOLE-DOMAIN SYN TISSUE DECLARATION',uncertainty='ANALYTICAL NOT BIOLOGICAL')
    extrap=sealed(dict(schema='compass.analysis-extrapolation-profile/1',kind='WHAT_IF',target_area_um2=float(shape[1]*shape[2]),domain_correspondence='EXPLICIT ANALYTIC SAME FIELD; TRANSFER GUARDED DENSITY TO DECLARED FIELD',representativeness='INVENTED CONSTANT DENSITY WHAT-IF, NOT REAL NEURON ESTIMATE',sampling='SYNTHETIC',shrinkage=None))
    profiles=dict(guard=guard,tissue=tissue,extrapolation=extrap,acquisition_family='ANALYTICAL_COMMON_ACQUISITION_NOT_REAL');atomic_json(folder/'profiles.json',profiles)
    return folder/'input.json',profiles
