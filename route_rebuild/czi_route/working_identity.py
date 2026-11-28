"""Verified per-array W/V identities; no numerical image transformation."""
from __future__ import annotations
import copy,hashlib,zipfile
from pathlib import Path
import numpy as np
from .core import RouteError,canonical,identity,check_cancel,TARGETS
from .datasets import inside
from .dependency_graph import file_receipt


def array_receipts(directory,artifact,*,keys=None,budget=None,cancel=None):
    path=inside(directory,artifact['path']);container=file_receipt(path,artifact['sha256'],budget=budget,cancel=cancel)
    selected=sorted(keys if keys is not None else artifact['arrays']);result=[]
    if container['state']!='VERIFIED':return container,[dict(container,array=k,role='ARRAY') for k in selected]
    try:
        with zipfile.ZipFile(path) as archive:
            if len(archive.namelist())!=len(set(archive.namelist())):raise ValueError('duplicate NPZ member')
            for name in selected:
                check_cancel(cancel);declared=artifact['arrays'][name]
                with archive.open(name+'.npy') as stream:
                    version=np.lib.format.read_magic(stream)
                    if version not in ((1,0),(2,0)):raise ValueError('unsupported NPY version')
                    shape,fortran,dtype=(np.lib.format.read_array_header_1_0(stream) if version==(1,0) else np.lib.format.read_array_header_2_0(stream))
                    if dtype.hasobject or list(shape)!=declared['shape'] or str(dtype)!=declared['dtype']:raise ValueError('NPY shape/dtype')
                    h=hashlib.sha256(canonical(dict(shape=list(shape),dtype=str(dtype),order='F' if fortran else 'C')));size=0
                    while chunk:=stream.read(2**20):check_cancel(cancel);h.update(chunk);size+=len(chunk)
                    if size!=int(np.prod(shape))*dtype.itemsize:raise ValueError('NPY byte size')
                    result.append(dict(role='WORKING' if name.startswith('W') else 'PRESENTATION' if name.startswith('V') else 'ARRAY',
                        array=name,sha256=h.hexdigest(),bytes=size,shape=list(shape),dtype=str(dtype),state='VERIFIED',reason=None,locator=str(path)))
        stat=path.stat();actual=dict(device=stat.st_dev,inode=stat.st_ino,size_bytes=stat.st_size,mtime_ns=stat.st_mtime_ns,ctime_ns=stat.st_ctime_ns)
        if actual!=container['identity']:raise ValueError('NPZ changed during array verification')
    except (OSError,ValueError,KeyError,zipfile.BadZipFile) as error:
        raise RouteError('DEPENDENCY_ARRAY_INVALID','Архив массивов изменён или не соответствует описанию.',detail=str(error)) from error
    return container,result


def working_manifest(manifest,target=None):
    """Only two explicitly presentation-only P05 fields are omitted.

    Unknown fields stay in the identity; no assumed reference equivalence.
    The frozen annotation keeps its original W/V/view lineage and filenames.
    """
    if manifest.get('method') not in ('P05/3.0','ENGINEERING_SYNTHETIC_WV_V1'):
        raise RouteError('WORKING_IDENTITY_UNSUPPORTED','Для этой версии подготовки независимость W/V не установлена.')
    value=copy.deepcopy(manifest)
    # The import envelope contains V as well; its hash stays in provenance but
    # cannot replace the verified W pixels and resolved scientific parameters.
    value.pop('imported_bundle_sha256',None)
    channels=value.get('channels')
    if not isinstance(channels,dict) or set(channels)!=set(TARGETS):
        raise RouteError('WORKING_IDENTITY_INCOMPLETE','Не описаны параметры всех трёх каналов W/V.')
    for record in channels.values():
        if not isinstance(record,dict):raise RouteError('WORKING_IDENTITY_INCOMPLETE','Неверные параметры канала.')
        record.pop('normalization_N',None);record.pop('mclahe',None)
    if target is not None:
        if target not in TARGETS:raise RouteError('WORKING_IDENTITY_TARGET','Неизвестный канал.')
        value['channels']={target:channels[target]}
    return value


def working_signature(directory,prepared,target=None,*,budget=None,cancel=None):
    manifest=working_manifest(prepared['manifest'],target)
    keys=['W_'+t for t in ([target] if target else TARGETS)]
    container,arrays=array_receipts(directory,prepared['artifact'],keys=keys,budget=budget,cancel=cancel)
    if container['state']!='VERIFIED':raise RouteError('WORKING_IDENTITY_UNVERIFIED','Не подтверждены фактические W.',reason=container['reason'])
    return identity(dict(manifest=manifest,arrays=[{k:v for k,v in a.items() if k!='locator'} for a in arrays]))


def working_equivalent(directory,before,after,target=None):
    return working_signature(directory,before,target)==working_signature(directory,after,target)


def working_proof(directory,prepared):
    container,arrays=array_receipts(directory,prepared['artifact'],keys=['W_'+t for t in TARGETS])
    if container['state']!='VERIFIED':raise RouteError('WORKING_IDENTITY_UNVERIFIED','Фактические W не проверены.')
    by={a['array']:a for a in arrays};manifests={t:identity(working_manifest(prepared['manifest'],t)) for t in TARGETS}
    return dict(artifact_sha256=prepared['artifact']['sha256'],path=prepared['artifact']['path'],file_identity=container['identity'],
        working_manifest_hashes=manifests,signatures={t:identity(dict(manifest=manifests[t],array={k:v for k,v in by['W_'+t].items() if k!='locator'})) for t in TARGETS})


def _identity_matches(directory,anchor):
    try:
        p=inside(directory,anchor['path']);s=p.stat()
        return anchor['file_identity']==dict(device=s.st_dev,inode=s.st_ino,size_bytes=s.st_size,mtime_ns=s.st_mtime_ns,ctime_ns=s.st_ctime_ns)
    except (OSError,KeyError,RouteError):return False


def compatibility_receipt(directory,before,after):
    """Generated off the UI thread on publication; supports successive V versions."""
    if before is None:return None
    old=working_proof(directory,before);new=working_proof(directory,after);anchors=[old,new]
    previous=before.get('working_equivalence')
    if previous and previous.get('id')==identity({k:v for k,v in previous.items() if k!='id'}):
        anchors.extend(a for a in previous['anchors'] if _identity_matches(directory,a))
    anchors={identity(a):a for a in anchors}
    result=dict(schema='czi-route.working-equivalence/1',current=new,anchors=list(anchors.values()),
        unchanged_targets=[t for t in TARGETS if old['signatures'][t]==new['signatures'][t]],scientific_qualified=False)
    result['id']=identity(result);return result


def assert_compatible_receipt(directory,bound,current,target):
    proof=current.get('working_equivalence')
    if not proof or proof.get('schema')!='czi-route.working-equivalence/1' or proof.get('id')!=identity({k:v for k,v in proof.items() if k!='id'}):
        raise RouteError('WORKING_IDENTITY_RECHECK_REQUIRED','Новая подготовка не имеет проверки независимости W/V; прежняя GT сохранена.')
    now=proof['current']
    if now['artifact_sha256']!=current['artifact']['sha256'] or now['working_manifest_hashes'][target]!=identity(working_manifest(current['manifest'],target)) or not _identity_matches(directory,now):
        raise RouteError('WORKING_IDENTITY_UNVERIFIED','Проверенные W изменились после сохранения свидетельства.')
    wanted=identity(working_manifest(bound['manifest'],target))
    for old in proof['anchors']:
        if (old['artifact_sha256']==bound['artifact']['sha256'] and old['working_manifest_hashes'][target]==wanted
                and old['signatures'][target]==now['signatures'][target] and _identity_matches(directory,old)):return True
    raise RouteError('REFERENCE_INPUT_MISMATCH','Рабочие W или их научные зависимости изменились; прежняя GT сохраняется как история.')


def preparation_change(directory,before,after):
    """Safe classification for publication; unproved identity uses the old guard."""
    if before is None:return 'NEW'
    if before['artifact']['sha256']==after['artifact']['sha256'] and before['manifest']==after['manifest']:return 'IDENTICAL'
    try:return 'PRESENTATION_ONLY' if working_equivalent(directory,before,after) else 'WORKING_CHANGED'
    except (RouteError,KeyError,TypeError):return 'WORKING_NOT_PROVEN'


def publication_record(directory,before,after):
    result=copy.deepcopy(after)
    if before is None:effect='NEW';changed=[]
    elif before['artifact']['sha256']==after['artifact']['sha256'] and before['manifest']==after['manifest']:
        effect='IDENTICAL';changed=[]
        if before.get('working_equivalence'):result['working_equivalence']=before['working_equivalence']
    else:
        try:
            proof=compatibility_receipt(directory,before,after);result['working_equivalence']=proof
            changed=[t for t in TARGETS if t not in proof['unchanged_targets']]
            effect='WORKING_CHANGED' if changed else 'PRESENTATION_ONLY'
        except (RouteError,KeyError,TypeError):effect='WORKING_NOT_PROVEN';changed=list(TARGETS)
    result.update(working_effect=effect,affected_targets=changed)
    return result
