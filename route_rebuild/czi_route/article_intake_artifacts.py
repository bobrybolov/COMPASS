"""Additional received bytes keyed by unit, role and immutable algorithm inputs."""
from collections import defaultdict

from .analysis_contracts import verify_sealed
from .article_intake_io import check, document, member
from .article_inventory import _identifier
from .core import identity

ROLES = ('RAW','W','RECIPE','GT','WEIGHTS','XY','3D','SUPPORT','BACKGROUND','HISTORY','LOGITS')
ARRAY = {'W','GT','XY','3D','SUPPORT','LOGITS'}


def arrays(path, name, role, unit):
    import numpy as np
    import tifffile
    g = unit['grid']
    if name.lower().endswith('.npy'):
        data = np.load(path, allow_pickle=False, mmap_mode='r')
    else:
        check(name.lower().endswith(('.tif','.tiff')), name)
        with tifffile.TiffFile(path) as tif:
            series = tif.series[0]
            check(series.axes == 'ZYX' and len(tif.series) == 1 and
                  series.shape == (len(g['context_source_z']), *g['shape_yx']), name)
            data = series.asarray()
    check(data.shape == (len(g['context_source_z']), *g['shape_yx']), name)
    if role == 'SUPPORT':
        check(data.dtype.kind in 'bu' and not (data > 1).any(), name)
    elif role in ('XY','3D','GT'):
        check(data.dtype.kind == 'u', name)
    else:
        check(data.dtype.kind in 'fui' and np.isfinite(data).all(), name)
    return data


def attachments(root, store, units, catalog, gt):
    name = 'article-artifacts.json'
    evidence = defaultdict(dict)
    if not member(root,name).exists():
        return evidence
    store.add(root, name)
    manifest = verify_sealed(document(store.path(name)), 'compass.article-artifacts/1')
    check(manifest['catalog_sha256'] == catalog, name)
    paths = {}
    volumes = {}
    for entry in manifest['artifacts']:
        role, key, filename, sha = (entry[k] for k in ('role','unit','file','sha256'))
        u = units.get(key)
        check(u and role in ROLES and role not in evidence[key] and _identifier(sha)
              and entry['source_sha256'] == u['source_sha'] and entry['selectors'] == u['selector']
              and entry['grid_sha256'] == identity(u['grid']) and entry['target'] == u['target'], filename)
        pins = dict(RAW=u['source_sha'], W=u['W'], RECIPE=u['recipe'], WEIGHTS=u['model'],
                    SUPPORT=(u['support'] or {}).get('sha256'), **{'3D':u['label']['sha256']})
        if role in pins:
            check(sha == pins[role], role+' source digest')
        if role == 'GT':
            check(entry.get('id_scope') == 'VOLUME' and gt.get(key,{}).get('GT') == sha, 'CHECK GT source')
        if role in ('XY','LOGITS','HISTORY'):
            check(entry.get('weights_sha256') == u['model'] and entry.get('W_sha256') == u['W']
                  and u['W'] and entry.get('runtime_id') == u['runtime'] and u['runtime'], role+' ancestry')
        if role == 'BACKGROUND':
            check(entry.get('labels_sha256') == u['label']['sha256'] and entry.get('domain') == u['domain']
                  and entry.get('native_sha256') == u['source_sha'], role+' ancestry')
        if filename in paths:
            check(paths[filename] == sha, filename)
        else:
            store.add(root, filename, sha)
            paths[filename] = sha
        if role in ARRAY:
            check(entry.get('axes') == 'ZYX', filename)
            data = arrays(store.path(filename), filename, role, u)
            check(str(data.dtype) == entry.get('dtype'), filename)
            if role in ('3D','SUPPORT','GT'):
                volumes[key,role] = filename
        evidence[key][role] = sha
    for key, u in units.items():
        support = volumes.get((key,'SUPPORT'))
        if support and any((key,r) in volumes for r in ('3D','GT')):
            mask = arrays(store.path(support),support,'SUPPORT',u).astype(bool,copy=False)
            for role in ('3D','GT'):
                file = volumes.get((key,role))
                if file:
                    labels = arrays(store.path(file),file,role,u)
                    check(not labels[~mask].any(),'objects outside registered support')
    return evidence
