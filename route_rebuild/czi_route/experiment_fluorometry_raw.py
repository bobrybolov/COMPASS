"""Exact native support for M06b. No intensity resampling or W input."""
from collections import defaultdict
from itertools import product
import math
from pathlib import Path

import numpy as np

from . import experiment_raw_repeats as G
from .analysis_contracts import check_binding, file_binding, identity, require
from .analysis_input_passport import is_number
from .core import check_cancel

EPS = 1e-8


def polygon(value):
    require(isinstance(value, list) and 3 <= len(value) <= 64 and
            all(isinstance(p, list) and len(p) == 2 and all(map(is_number, p)) for p in value),
            'FLUORO_ROI', 'Нужны физические XY границы области.')
    polygon_parts(value)
    return value


def polygon_parts(vertices):
    """Partition one simple CCW polygon with disjoint interiors."""
    points = list(vertices)
    edges = list(zip(points, points[1:]+points[:1]))
    signed = math.fsum(G._cross(points[0],a,b) for a,b in edges)/2
    message = 'Нужен простой контур против часовой стрелки, без пересечения рёбер.'
    require(signed > EPS and len({tuple(p) for p in points}) == len(points), 'FLUORO_ROI', message)
    if all(G._cross(a,b,p) >= -EPS for a,b in edges for p in points):
        # Also reject backtracking along a collinear boundary.
        require(all((b[0]-a[0])*(c[0]-b[0])+(b[1]-a[1])*(c[1]-b[1]) > 0
                    or G._cross(a,b,c) > EPS
                    for a,b,c in zip(points,points[1:]+points[:1],points[2:]+points[:2])),
                'FLUORO_ROI',message)
        return [points]
    for i,(a,b) in enumerate(edges):
        for j,(c,d) in enumerate(edges[:i-1] if i else []):
            if j == 0 and i == len(edges)-1:
                continue
            overlap = all(max(min(a[k],b[k]),min(c[k],d[k])) <=
                          min(max(a[k],b[k]),max(c[k],d[k]))+EPS for k in (0,1))
            if overlap:
                ab = [G._cross(a,b,p) for p in (c,d)]
                cd = [G._cross(c,d,p) for p in (a,b)]
                require(min(ab)>EPS or max(ab)<-EPS or min(cd)>EPS or max(cd)<-EPS,
                        'FLUORO_ROI',message)
    parts = []
    while len(points)>3:
        for i,b in enumerate(points):
            a,c=points[i-1],points[(i+1)%len(points)]
            turn=G._cross(a,b,c)
            if abs(turn)<=EPS:
                require((b[0]-a[0])*(c[0]-b[0])+(b[1]-a[1])*(c[1]-b[1])>0,'FLUORO_ROI',message)
            elif turn>EPS and not any(
                    min(G._cross(a,b,p),G._cross(b,c,p),G._cross(c,a,p))>=-EPS
                    for p in points if p not in (a,b,c)):
                parts.append([a,b,c])
            else:
                continue
            points.pop(i)
            break
        else:
            require(False,'FLUORO_ROI',message)
    if G.area(points)>EPS:
        require(G._cross(*points)>0,'FLUORO_ROI',message)
        parts.append(points)
    require(math.isclose(math.fsum(G.area(p) for p in parts),signed,rel_tol=1e-10,abs_tol=EPS),
            'FLUORO_ROI',message)
    return parts


def overlap_area(left,right):
    return math.fsum(G.area(G.intersect(a,b)) for a in polygon_parts(left) for b in polygon_parts(right))


def interval(value):
    require(isinstance(value, list) and len(value) == 2 and all(map(is_number, value)) and
            value[1] - value[0] > EPS, 'FLUORO_Z', 'Укажите физические края Z в мкм.')
    return value


class NativePlanes:
    """Only hash-verified original CZI selected by the inventory address."""
    def __init__(self, directories=()):
        self.directories = tuple(Path(p).resolve() for p in directories)
        self.files = {}
        self.readers = {}

    def _file(self, row):
        native = row['native']
        require(native and row['geometry_verified'] and row['channel_verified'] and row['native_header']
                and row['native_header']['pixel_type'] == 'gray16' and not row['native_header']['mosaic'],
                'FLUORO_NATIVE_BINDING', 'Нативный канал, селекторы или сетка CZI не подтверждены.')
        sha = native['sha256']
        if sha not in self.files:
            candidates = [d/row['filename'] for d in self.directories if row.get('filename')
                          and Path(row['filename']).name == row['filename']]
            if row.get('locator'):
                candidates.append(Path(row['locator']))
            for p in dict.fromkeys(candidates):
                if p.suffix.casefold() != '.czi' or not p.is_file():
                    continue
                found = file_binding(p)
                if found['sha256'] == sha:
                    self.files[sha] = found
                    break
            require(sha in self.files, 'FLUORO_NATIVE_CZI_MISSING', 'Добавьте папку с исходным CZI указанного SHA.')
        return self.files[sha]

    def __call__(self, row, z):
        from aicspylibczi import CziFile
        bound = self._file(row)
        path = check_binding(bound)
        native, header = row['native'], row['native_header']
        require(z in native['source_z'] and header['coverage_by_z'].get(str(z)) == 1 and
                math.prod(native['shape_yx'])*2 <= 128*1024**2,
                'FLUORO_NATIVE_PLANE', 'Нет единственной приобретённой плоскости в пределах бюджета.')
        sha = bound['sha256']
        if sha not in self.readers:
            if len(self.readers) >= 4:
                self.readers.pop(next(iter(self.readers)))
            self.readers[sha] = CziFile(str(path))
        data, dims = self.readers[sha].read_image(**dict(header['axes'], C=native['channel_index'], Z=z))
        axes = [a for a, _ in dims]
        for i in reversed(range(len(axes))):
            if axes[i] not in ('Y','X'):
                require(data.shape[i] == 1, 'FLUORO_NATIVE_PLANE', 'Селектор покрывает несколько плоскостей.')
                axes.pop(i)
                data = np.take(data, 0, axis=i)
        require(axes == ['Y','X'] and list(data.shape) == native['shape_yx'] and data.dtype == np.uint16,
                'FLUORO_NATIVE_PLANE', 'Ожидалась исходная плоскость uint16 YX.')
        check_binding(bound)
        return data


def has_plane(row,z):
    return (row.get('native_header') or {}).get('coverage_by_z',{}).get(str(z))==1


def plane(reader, row, z):
    im = np.asarray(reader(row, z))
    require(list(im.shape) == row['native']['shape_yx'] and im.dtype == np.uint16,
            'FLUORO_NATIVE_PLANE', 'Изменились тип или размер исходной плоскости.')
    return im


def local_xy(row, xy, shift=(0.,0.,0.)):
    g = row['physical']
    angle = math.radians(g['rotation_deg'])
    c,s = math.cos(angle),math.sin(angle)
    xy = np.asarray(xy, dtype=float) - (np.array(g['center_xy_um']) + shift[:2])
    return xy @ np.array([[c,-s],[s,c]]) + np.asarray(g['extent_xy_um'])/2


def weights(poly, pitch, shape):
    """Pixel-edge clipping in the native plane. Interior and exterior are vectorized."""
    if len(poly) < 3 or G.area(poly) <= EPS:
        return None
    p = np.asarray(poly, dtype=float)
    dx,dy = pitch[:2]
    ny,nx = shape
    x0,y0 = np.maximum(np.floor(p.min(0)/[dx,dy]), 0).astype(int)
    x1,y1 = np.minimum(np.ceil(p.max(0)/[dx,dy]), [nx,ny]).astype(int)
    if x0 >= x1 or y0 >= y1:
        return None
    x = (np.arange(x0,x1)+.5)*dx
    y = (np.arange(y0,y1)+.5)*dy
    inside = np.ones((len(y),len(x)), bool)
    possible = inside.copy()
    for a,b in zip(p, np.roll(p,-1,axis=0)):
        u,v = b-a
        side = u*(y[:,None]-a[1]) - v*(x[None,:]-a[0])
        margin = (abs(u)*dy + abs(v)*dx)/2
        inside &= side >= margin
        possible &= side > -margin
    area = inside.astype(float)*(dx*dy)
    for i,j in np.argwhere(possible & ~inside):
        a,b = (x0+j)*dx,(y0+i)*dy
        area[i,j] = G.area(G.intersect(poly, [[a,b],[a+dx,b],[a+dx,b+dy],[a,b+dy]]))
    return (slice(y0,y1),slice(x0,x1)), area


def pieces(poly, z, boxes):
    """Disjoint XY–Z fragments after geometric union of exclusions."""
    if not boxes:
        yield poly, z[1]-z[0]
        return
    x,y = zip(*poly)
    z0,z1 = z
    coords = [(min(x),max(x)),(min(y),max(y)),(z0,z1)]
    edges = [sorted({a,b, *(e for box in boxes for e in (box[i],box[i+3]) if a<e<b)})
             for i,(a,b) in enumerate(coords)]
    for (x0,x1),(y0,y1),(za,zb) in product(*(zip(e,e[1:]) for e in edges)):
        center = ((x0+x1)/2,(y0+y1)/2,(za+zb)/2)
        if any(all(b[i]<=v<b[i+3] for i,v in enumerate(center)) for b in boxes):
            continue
        part = G.intersect(poly, [[x0,y0],[x1,y0],[x1,y1],[x0,y1]])
        if G.area(part) > EPS:
            yield part, zb-za


def integrate(image, volume, background=None):
    """Background is evaluated only on supported finite voxels, with its sign kept."""
    raw = (volume>0) & np.isfinite(image)
    v = float(np.sum(volume[raw], dtype=float))
    j = float(np.sum(volume[raw]*image[raw], dtype=float))
    if background is None:
        return dict(J=j if v else None,V_raw=v,J_net=None,V_net=0.)
    bg = np.broadcast_to(background, image.shape)
    good = raw & np.isfinite(bg)
    vn = float(np.sum(volume[good], dtype=float))
    jn = float(np.sum(volume[good]*(image[good].astype(float)-bg[good]), dtype=float))
    return dict(J=j if v else None,V_raw=v,J_net=jn if vn else None,V_net=vn)


class NativeSignal:
    def __init__(self, detector_limit):
        self.limit = detector_limit
        self.j = self.v = self.saturated = self.endpoint = 0.
        self.minimum = self.maximum = None

    def add(self, pixels, volume):
        active = volume > 0
        if not active.any():
            return
        data = pixels[active]
        mass = volume[active]
        self.j += float(np.sum(data*mass,dtype=float))
        self.v += float(np.sum(mass,dtype=float))
        self.endpoint += float(mass[data==65535].sum())
        if self.limit is not None:
            self.saturated += float(mass[data>=self.limit].sum())
        low,high=int(data.min()),int(data.max())
        self.minimum=low if self.minimum is None else min(low,self.minimum)
        self.maximum=high if self.maximum is None else max(high,self.maximum)

    def result(self, requested, source):
        v=self.v
        require(is_number(requested) and requested>=0 and v<=requested+max(EPS,1e-8*requested),
                'FLUORO_CONSERVATION','Объём RAW превышает заявленную геометрическую область.')
        return dict(J=self.j if v else None,V_raw=v,V_expected=requested,J_net=None,V_net=0.,
                    range_adu=[self.minimum,self.maximum] if v else None,
                    saturation=self.saturated/v if v and self.limit is not None else None,
                    digital_endpoint=self.endpoint/v if v else None,source=source)


def measure(row, poly, segments, reader, *, requested, boxes=(), shift=(0.,0.,0.), cancel=None):
    """Integrate fractional native voxel support. Segments carry acquired source Z."""
    g = row['physical']
    require(not g['reason'] and row['geometry_verified'] and row['channel_verified'],
            'FLUORO_PHYSICAL_BINDING','У поля нет проверенной физической привязки RAW.')
    native = row['native']
    pitch,shape = native['spacing_xyz_um'],native['shape_yx']
    contours = polygon_parts(poly)
    no_box = [weights(local_xy(row,p,shift).tolist(),pitch,shape) for p in contours] if not boxes else []
    signal = NativeSignal(row['raw']['detector_limit_adu'])
    used,missing = [],[]
    by_plane = defaultdict(list)
    for zi,zlo,zhi in segments:
        by_plane[zi].append((zlo,zhi))
    for zi,z_ranges in sorted(by_plane.items()):
        check_cancel(cancel)
        source_edges = g['source_z_edges_um'].get(str(zi))
        require(source_edges and all(source_edges[0]+shift[2]-EPS <= lo < hi <= source_edges[1]+shift[2]+EPS
                                     for lo,hi in z_ranges),
                'FLUORO_Z','Область попала за края приобретённой плоскости.')
        if not has_plane(row,zi):
            missing.append(zi)
            continue
        im = plane(reader,row,zi)
        used.append(zi)
        for z in z_ranges:
            parts = ((w,z[1]-z[0]) for w in no_box) if not boxes else (
                (weights(local_xy(row,part,shift).tolist(),pitch,shape),depth)
                for contour in contours for part,depth in pieces(contour,z,boxes))
            for w,depth in parts:
                if w is None:
                    continue
                crop,area = w
                signal.add(im[crop],area*depth)
    return signal.result(requested,dict(native_address=row['native_address'],source_sha256=row['source_sha256'],
        source_z=used,unavailable_source_z=missing,
        scope=identity(dict(polygon=poly,segments=segments,excluded=boxes,shift=shift))))


def roi_scope(row, region):
    poly,z = region['xy_um'],region['z_um']
    g = row['physical']
    zparts = []
    for label,(lo,hi) in g['source_z_edges_um'].items():
        lo,hi = max(lo,z[0]),min(hi,z[1])
        if hi-lo > EPS:
            zparts.append((int(label),lo,hi))
    expected=G.area(poly)*(z[1]-z[0])
    return dict(polygon=poly,segments=sorted(zparts)),expected


def roi(row, region, reader, *, cancel=None):
    scope,expected=roi_scope(row,region)
    return measure(row,scope['polygon'],scope['segments'],reader,requested=expected,cancel=cancel)


def repeat_points(left, right, reg, reader, pitch, cancel=None):
    """Common physical sampling grid, with no averaging across either detector."""
    poly = reg['common_polygon_um']
    shift = reg['right_to_left_translation_um']
    boxes = [r['XYZ_edges_um'] for r in reg['exclusions']]
    x,y = np.asarray(poly).T
    start = np.ceil([x.min()/pitch,y.min()/pitch]).astype(int)
    last = np.floor([x.max()/pitch,y.max()/pitch]).astype(int)
    count = max(0,last[0]-start[0]+1)*max(0,last[1]-start[1]+1)*len(reg['common_z'])
    require(count <= 50000,'FLUORO_PAIR_SIZE','Увеличьте заранее выбранный шаг сетки пар.')
    xy = np.array(list(product(*(np.arange(a,b+1)*pitch for a,b in zip(start,last)))),dtype=float).reshape(-1,2)
    good = np.ones(len(xy),bool)
    for a,b in zip(poly,poly[1:]+poly[:1]):
        dx,dy = np.subtract(b,a)
        good &= dx*(xy[:,1]-a[1])-dy*(xy[:,0]-a[0]) > EPS
    xy = xy[good]
    addresses = []
    for row,offset in ((left,(0.,0.,0.)),(right,shift)):
        index = np.floor(local_xy(row,xy,offset)/row['native']['spacing_xyz_um'][:2]).astype(int)
        shape = np.asarray(row['native']['shape_yx'][::-1])
        require(np.all((index>=0)&(index<shape)), 'FLUORO_PAIR_GRID','Точка пары вышла из исходного поля.')
        addresses.append(index)
    (ax,ay),(bx,by) = (index.T for index in addresses)
    points = []
    for p in reg['common_z']:
        check_cancel(cancel)
        if not has_plane(left,p['left_z']) or not has_plane(right,p['right_z']):
            continue
        z = sum(p['Z_um'])/2
        include = np.ones(len(xy),bool)
        for x0,y0,z0,x1,y1,z1 in boxes:
            if z0<=z<z1:
                include &= ~((x0<=xy[:,0])&(xy[:,0]<x1)&(y0<=xy[:,1])&(xy[:,1]<y1))
        a = plane(reader,left,p['left_z'])[ay[include],ax[include]]
        b = plane(reader,right,p['right_z'])[by[include],bx[include]]
        points.extend((float(x),float(y),z,int(v),int(w)) for (x,y),v,w in zip(xy[include],a,b))
    return points
