"""Intersect native pixels, label footprints and physical boxes before weighting."""
import copy
import numpy as np
from scipy import sparse

PROFILE='EXACT_NATIVE_LABEL_FOOTPRINT_DOMAIN_INTERSECTION_V2'


def clipped_axis(matrix,native_pitch,native_origin,label_pitch,label_origin,lo,hi):
    m=matrix.tocoo();a=native_origin+m.row*native_pitch;b=label_origin+m.col*label_pitch
    amount=np.maximum(0,np.minimum(np.minimum(a+native_pitch,b+label_pitch),hi)-np.maximum(np.maximum(a,b),lo))/native_pitch
    out=sparse.csr_matrix((amount,(m.row,m.col)),shape=matrix.shape);out.eliminate_zeros();return out


def clipped_transfer(transfer,domain):
    result=copy.copy(transfer);grid=transfer.grid;reader=transfer.reader
    n=reader.pitch;o=reader.origin;p=grid['spacing_zyx_um'];g=grid['origin_xyz_um'];lo=domain['lower_xyz_um'];hi=domain['upper_xyz_um']
    result.X=clipped_axis(transfer.X,n[2],o[0],p[2],g[0],lo[0],hi[0])
    result.Y=clipped_axis(transfer.Y,n[1],o[1],p[1],g[1],lo[1],hi[1])
    return result


def z_fraction(reader,z,domain):
    a=reader.origin[2]+z*reader.pitch[0];b=a+reader.pitch[0]
    return float(np.clip((min(b,domain['upper_xyz_um'][2])-max(a,domain['lower_xyz_um'][2]))/reader.pitch[0],0,1))
