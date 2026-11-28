"""Native full-acquisition integral on the same physical XY field, no masks."""
import numpy as np
from .analysis_contracts import *
from .analysis_native import NativeReader,Transfer

def measure(unit,support,core_raw,*,boundary=lambda:None):
    native=unit.get('native');missing=dict(state='MISSING',fraction=None,J_full=None,J_core=None,reason='FULL_NATIVE_RAW_UNAVAILABLE')
    if not native or native.get('kind')=='REGISTERED_NATIVE_GEOMETRY' or not core_raw:return missing
    if not np.all(support):return dict(missing,reason='COMPARABLE_RECTANGULAR_CORE_SUPPORT_REQUIRED')
    with NativeReader(native) as reader:
        grid=unit['grid'];transfer=Transfer(grid,support.shape,reader);w=transfer.weights(np.ones(support.shape[1:],float));full=core=0.;core_z=set(grid['core_source_z'])
        require(core_z<=set(reader.source_z),'NATIVE_SOURCE_Z_MISMATCH','Core не входит в полный acquired raw.')
        for z in reader.source_z:
            boundary();value=float(np.sum(reader.plane(z).astype(float)*w)*reader.voxel_volume);full+=value
            if z in core_z:core+=value
        require(np.isclose(core,core_raw['J_raw'],rtol=1e-10,atol=1e-7),'RAW_CORE_INVARIANCE','Интеграл core изменился при чтении полного raw.');check_binding(native['file'])
        return dict(state='OBSERVED' if full else 'UNSUPPORTED',reason=None if full else 'ZERO_FULL_RAW_INTEGRAL',fraction=core/full if full else None,J_full=full,J_core=core,unit=reader.unit+'*um3',core_source_z=grid['core_source_z'],full_source_z=reader.source_z,source_sha256=native['file']['sha256'],physical_XY_grid_sha256=identity({k:grid[k] for k in ('shape_yx','spacing_zyx_um','origin_xyz_um')}),full_observed_depth_um=len(reader.source_z)*reader.pitch[0],core_invariance=True,scope='SAME_NATIVE_PHYSICAL_XY_FIELD_NO_MASK_OR_W_SIGNAL')
