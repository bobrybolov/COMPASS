import shutil
from czi_route.core import file_hash, atomic_json
from start_week import read, need


def release_staging(stage, scene):
    """Only the known disposable P05 work for this scene, after checked image commit."""
    keep=stage/'preparation-evidence'
    receipt=keep/(scene+'.verified.json')
    scratch=stage/'p05'/scene
    if not scratch.exists():
        return
    need(scratch.resolve()==scratch and receipt.is_file() and read(receipt)['state']=='VERIFIED',
         'No compact image verification for transient P05 data')
    backup=keep/'recovery'/scene
    for src in sorted(scratch.rglob('*.json')):
        need(src.resolve()==src and src.is_file(), 'Unexpected P05 recovery file')
        dst=backup/src.relative_to(scratch)
        dst.parent.mkdir(parents=True,exist_ok=True)
        if not dst.exists():
            shutil.copy2(src,dst)
        need(file_hash(src)==file_hash(dst),'P05 provenance copy mismatch')
    context=keep/(scene+'.W-context.npz')
    need(file_hash(context)==read(receipt)['compact_w_sha256'],'Missing retained unnormalized W context')
    atomic_json(backup/'DISPOSABLE_ARRAYS_RELEASED.json',
                dict(verified_images=file_hash(receipt),original_czi_retained=True,
                     compact_unnormalized_W_sha256=file_hash(context)))
    shutil.rmtree(scratch)
