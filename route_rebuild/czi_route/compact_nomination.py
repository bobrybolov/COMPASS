"""Image-only compact LoG nominations in physical coordinates with sealed artifacts."""
from __future__ import annotations

from copy import deepcopy
import hashlib
from io import BytesIO
import json
from pathlib import Path

import numpy as np
import scipy
from scipy import ndimage
from scipy.spatial import cKDTree

from .core import RouteError, TARGETS, atomic_bytes, atomic_json, file_hash, finite, identity

POLICY = Path(__file__).parent/'spec/revisions/2026-11-11/LOG_NOMINATION_v1.json'
SCHEMA = 'compass.compact-log-plane/1'
ARRAYS = ('mask', 'centers_yx', 'radius_um', 'diameter_um', 'response')


def require(ok, message, code='COMPACT_NOMINATION_INVALID'):
    if not ok:
        raise RouteError(code, message)


def policy(target):
    require(target in TARGETS, 'Неизвестный канал LoG.')
    value = json.loads(POLICY.read_text())
    diameters = value.pop('diameters_um')[target]
    value.update(target=target, diameters_um=diameters, implementation_sha256=file_hash(Path(__file__)))
    return dict(value, id=identity(value))


def resolve_profile(profile):
    """Pin the default before dispatch. Pinned external masks retain their route."""
    result = deepcopy(profile)
    require(result.get('schema') == 'czi-route.scoring-profile/1' and set(result.get('targets', {})) == set(TARGETS),
            'Нужен профиль пригодности трёх каналов.')
    for target, settings in result['targets'].items():
        require(isinstance(settings, dict) and isinstance(settings.get('profile_id'), str)
                and settings['profile_id'], 'Для канала нужен идентификатор профиля.')
        if settings.get('compact_nomination_masks'):
            require(not settings.get('compact_nomination_profile'), 'Одновременно заданы LoG и внешние номинации.')
            checksum = settings.get('compact_nomination_sha256', '')
            require(isinstance(checksum, str) and len(checksum) == 64 and all(c in '0123456789abcdef' for c in checksum),
                    'Для внешних номинаций нужен SHA256.')
            continue
        expected = policy(target)
        supplied = settings.get('compact_nomination_profile')
        require(supplied is None or supplied == expected, 'LoG-профиль изменён или имеет другую версию.',
                'COMPACT_NOMINATION_PROFILE_CHANGED')
        declared = settings.get('nomination_origin_profile_id', settings['profile_id'])
        parameters = {k:v for k,v in settings.items() if k not in (
            'profile_id', 'nomination_origin_profile_id', 'compact_nomination_profile')}
        resolved_id = identity(dict(declared_profile_id=declared, parameters=parameters, nomination_id=expected['id']))
        require(supplied is None or settings['profile_id'] == resolved_id,
                'Идентификатор профиля не совпал с параметрами LoG.')
        settings.update(compact_nomination_profile=expected, nomination_origin_profile_id=declared, profile_id=resolved_id)
    return result


def array_hash(array):
    a = np.ascontiguousarray(array)
    h = hashlib.sha256()
    h.update(str(a.dtype).encode())
    h.update(str(a.shape).encode())
    h.update(a.tobytes())
    return h.hexdigest()


def detect(image, spacing_yx_um, profile, *, boundary=lambda: None):
    """Return Y/X indices, physical sigma, nominal diameter and response, without labels."""
    image = np.asarray(image)
    require(image.ndim == 2 and min(image.shape) >= 2 and image.dtype.kind in 'uif'
            and np.isfinite(image).all() and image.min() >= 0 and image.max() <= 1,
            'Для LoG нужна конечная YX-плоскость в [0,1].')
    sy, sx = [finite(v, positive=True) for v in spacing_yx_um]
    require(profile == policy(profile['target']), 'LoG-профиль не совпал с версией реализации.')
    if np.ptp(image) == 0:
        return np.empty((0, 5), np.float64)
    sigmas = np.maximum(np.asarray(profile['diameters_um'], float)/(2*np.sqrt(2)),
                        profile['minimum_sigma_pixels']*max(sy, sx))
    response = np.empty((len(sigmas), *image.shape), np.float64)
    image = image.astype(np.float64)
    for i, sigma in enumerate(sigmas):
        boundary()
        kwargs = dict(sigma=(sigma/sy, sigma/sx), mode=profile['boundary'], truncate=profile['truncate'])
        yy = ndimage.gaussian_filter(image, order=(2, 0), **kwargs)/(sy*sy)
        xx = ndimage.gaussian_filter(image, order=(0, 2), **kwargs)/(sx*sx)
        response[i] = -(sigma*sigma)*(yy+xx)
    peaks = ((response > profile['response_threshold']) &
             (response == ndimage.maximum_filter(response, size=profile['maxima_neighborhood'],
                                                 mode='constant', cval=-np.inf)))
    regions, count = ndimage.label(peaks, structure=np.ones((3, 3, 3), bool))
    require(count <= profile['candidate_limit'], 'Превышен лимит LoG-кандидатов.', 'COMPACT_NOMINATION_BUDGET')
    candidates = []
    for index, bounds in enumerate(ndimage.find_objects(regions), start=1):
        boundary()
        coords = np.argwhere(regions[bounds] == index)
        coords += np.asarray([s.start for s in bounds])
        values = response[tuple(coords.T)]
        # np.argwhere supplies scale, Y, X order, including exact plateau ties.
        level, y, x = coords[np.argmax(values)]
        candidates.append((int(y), int(x), float(sigmas[level]),
                           profile['diameters_um'][level], float(response[level, y, x])))
    candidates.sort(key=lambda r: (-r[4], r[3], r[0], r[1]))
    if not candidates:
        return np.empty((0, 5), np.float64)
    points = np.asarray(candidates, np.float64)
    tree = cKDTree(points[:, :2]*np.asarray([sy, sx]))
    suppressed = np.zeros(len(points), bool)
    retained = []
    for i, row in enumerate(points):
        boundary()
        if suppressed[i]:
            continue
        retained.append(row)
        nearby = np.asarray(tree.query_ball_point(row[:2]*[sy, sx], row[2]*.5), dtype=int)
        distance = np.linalg.norm((points[nearby, :2]-row[:2])*[sy, sx], axis=1)
        duplicates = (nearby > i) & (distance < .5*np.minimum(row[2], points[nearby, 2]))
        suppressed[nearby[duplicates]] = True
    return np.asarray(retained, np.float64)


def paint(mask, center, radius, spacing_yx_um):
    """Rasterize a physical disk, clipped to the native image footprint."""
    sy, sx = spacing_yx_um
    y, x = center
    y0, x0 = max(0, int(np.ceil(y-radius/sy))), max(0, int(np.ceil(x-radius/sx)))
    y1, x1 = min(mask.shape[0], int(np.floor(y+radius/sy))+1), min(mask.shape[1], int(np.floor(x+radius/sx))+1)
    if y0 < y1 and x0 < x1:
        yy, xx = np.ogrid[y0:y1, x0:x1]
        mask[y0:y1, x0:x1] |= ((yy-y)*sy)**2+((xx-x)*sx)**2 <= radius*radius


def exclusions(data, labels, object_id, spacing_yx_um):
    """Assign ownership only after detection. Own nominations retain their ring support."""
    require(labels.shape == data['mask'].shape, 'Разные сетки маски и LoG-номинаций.')
    # Other Cellpose masks must not become detector evidence. Labels are used
    # only to establish whether a nominated center belongs to this object.
    result = np.zeros(labels.shape, bool)
    for center, radius in zip(data['centers_yx'], data['radius_um'], strict=True):
        owner = np.clip(np.floor(center+.5).astype(int), 0, np.asarray(labels.shape)-1)
        if labels[tuple(owner)] != object_id:
            paint(result, center, radius, spacing_yx_um)
    return result


def read_plane(directory, manifest, binding):
    require(manifest.get('schema') == SCHEMA and manifest.get('id') == identity(
        {k:v for k,v in manifest.items() if k != 'id'}) and manifest['binding'] == binding,
        'Номинации принадлежат другому входу.', 'COMPACT_NOMINATION_STALE')
    root = Path(directory).resolve()
    name = Path(manifest['file'])
    path = root/name
    require(not name.is_absolute() and '..' not in name.parts and path.resolve().is_relative_to(root)
            and not path.is_symlink() and path.is_file() and file_hash(path) == manifest['sha256'],
            'Архив номинаций отсутствует или изменён.', 'COMPACT_NOMINATION_CORRUPT')
    with np.load(path, allow_pickle=False) as archive:
        require(set(archive.files) == set(ARRAYS), 'Изменён состав архива номинаций.')
        data = {k:archive[k] for k in ARRAYS}
    require({k:array_hash(v) for k,v in data.items()} == manifest['array_sha256']
            and list(data['mask'].shape) == binding['native_shape_yx'] and data['mask'].dtype == bool,
            'Изменились массивы номинаций.', 'COMPACT_NOMINATION_CORRUPT')
    n = len(data['radius_um'])
    require(data['centers_yx'].shape == (n, 2) and all(data[k].shape == (n,) for k in ('diameter_um', 'response'))
            and all(np.isfinite(data[k]).all() for k in ARRAYS if k != 'mask')
            and np.all(data['radius_um'] > 0) and np.all(data['diameter_um'] > 0)
            and np.all(data['response'] > manifest['profile']['response_threshold'])
            and np.all(data['centers_yx'] >= -.5)
            and np.all(data['centers_yx'] < np.asarray(binding['native_shape_yx'])-.5)
            and manifest['profile']['schema'] == 'compass.compact-log-policy/1'
            and manifest['profile']['target'] in TARGETS
            and manifest['profile']['id'] == identity({k:v for k,v in manifest['profile'].items() if k != 'id'})
            and manifest['profile']['id'] == binding['profile_id']
            and manifest['candidates'] == n
            and manifest['state'] == ('GENERATED' if n else 'VALID_EMPTY'),
            'Нарушена геометрия номинаций.')
    return data


def generate(image, native_shape_yx, spacing_yx_um, profile, directory, source, *, boundary=lambda: None):
    """Commit one reusable native mask and its independent detector geometry."""
    directory = Path(directory)
    profile = deepcopy(profile)
    # Reading old, sealed geometry remains possible; numerical reuse requires
    # the current implementation and policy, including on a cache hit.
    require(profile == policy(profile['target']), 'LoG-профиль не совпал с версией реализации.',
            'COMPACT_NOMINATION_PROFILE_CHANGED')
    image = np.asarray(image)
    require(image.ndim == 2 and min(image.shape) >= 2, 'Нужна рабочая сетка YX.')
    shape = np.asarray(native_shape_yx)
    require(shape.shape == (2,) and shape.dtype.kind in 'iu' and np.all(shape >= 2), 'Неверная нативная сетка.')
    native_spacing = [finite(v, positive=True) for v in spacing_yx_um]
    working_spacing = shape*np.asarray(native_spacing)/np.asarray(image.shape)
    binding = dict(source=source, profile_id=profile['id'], native_shape_yx=shape.tolist(),
                   spacing_yx_um=native_spacing, input_shape_yx=list(image.shape), input_sha256=array_hash(image),
                   working_spacing_yx_um=working_spacing.tolist(), runtime=dict(numpy=np.__version__, scipy=scipy.__version__))
    key = identity(binding)
    relative = Path('nominations')/(key+'.npz')
    metadata = directory/relative.with_suffix('.json')
    require(not (directory/'nominations').is_symlink(), 'Ссылка вместо каталога номинаций.')
    if metadata.exists():
        require(not metadata.is_symlink(), 'Ссылка вместо манифеста номинаций.')
        value = json.loads(metadata.read_text())
        return value, read_plane(directory, value, binding)
    points = detect(image, working_spacing, profile, boundary=boundary)
    centers = (points[:, :2]+.5)*shape/np.asarray(image.shape)-.5
    radii = points[:, 2]/np.sqrt(2)
    mask = np.zeros(tuple(shape), bool)
    for center, radius in zip(centers, radii, strict=True):
        boundary()
        paint(mask, center, radius, native_spacing)
    data = dict(mask=mask, centers_yx=centers, radius_um=radii, diameter_um=points[:, 3], response=points[:, 4])
    buffer = BytesIO()
    np.savez_compressed(buffer, **data)
    atomic_bytes(directory/relative, buffer.getvalue())
    value = dict(schema=SCHEMA, binding=binding, profile=profile, file=str(relative),
                 sha256=file_hash(directory/relative), candidates=len(points),
                 state='VALID_EMPTY' if len(points) == 0 else 'GENERATED',
                 array_sha256={k:array_hash(v) for k,v in data.items()})
    value['id'] = identity(value)
    atomic_json(metadata, value)
    return value, data
