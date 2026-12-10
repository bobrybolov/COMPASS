"""Explicit historical-measurement adapter for AQ01 regression and readback.

A published article field is not a live PROJECT descriptor. Its gzip bytes,
field receipt and full roster are checked, and a compatible model/assembly
witness must be supplied. A compact contrast without its median/MAD must be
proved by the original committed numerical snapshot. Never accept it solely
on the strength of a P16 flag or the existence of a finite C.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import gzip
import hashlib
import json
import math
from pathlib import Path

from .analysis_contracts import check_binding, read, require, verify_sealed
from .core import identity, TARGETS
from .analysis_anatomical_qc_contracts import (
    sha, nonempty, number, typed_binding, volume_voxels, compatible_grid, grid_facts,
    normalize_release, ordered_bindings, make_scope,
)
from .analysis_anatomical_qc import evidence, source_address, photometry, object_record


def _loads(data):
    return json.loads(data,parse_constant=lambda x:(_ for _ in ()).throw(ValueError(x)))


class ArchiveRoster:
    """Read the exact published LOCAL or BASE roster, independent of any model code."""
    def __init__(self,path,expected_sha256):
        self.binding=typed_binding(path,'ARCHIVED_FIELD_ROSTER',expected_sha256=expected_sha256)
        require(sha(expected_sha256),'ANATOMICAL_QC_ARCHIVE','Не закреплён SHA архивного roster.')
        self.value=read(path)
        rows=self.value.get('field_files')
        require(isinstance(rows,list) and self.value.get('fields')==len(rows)
                and self.value.get('branch') in ('LOCAL','BASE')
                and self.value.get('CHECK_used_for_selection') is False
                and all(nonempty(r.get('animal')) and nonempty(r.get('scene')) and sha(r.get('sha256'))
                        for r in rows),
                'ANATOMICAL_QC_ARCHIVE','Неизвестный или неполный архив измерений.')
        self._plans={}
        self.rows={(r['animal'],r['scene']):r['sha256'] for r in rows}
        require(len(self.rows)==len(rows),'ANATOMICAL_QC_ARCHIVE','Повтор архивного поля.')

    def fields(self,animal):
        return sorted(s for a,s in self.rows if a==animal)

    def read_field(self,animal,scene,path,receipt_path,*,receipt_sha256):
        require((animal,scene) in self.rows and sha(receipt_sha256),
                'ANATOMICAL_QC_ARCHIVE','Поле/квитанция не закреплены архивом.')
        b=typed_binding(path,'ARCHIVED_FIELD_MEASUREMENTS',
                        expected_sha256=self.rows[animal,scene],media_type='application/gzip')
        r=typed_binding(receipt_path,'ARCHIVED_FIELD_RECEIPT',expected_sha256=receipt_sha256)
        with gzip.open(path,'rb') as f:
            data=f.read(64*1024**2+1)
        require(len(data)<=64*1024**2,'ANATOMICAL_QC_ARCHIVE','Размер одного архивного поля превышает лимит.')
        d=_loads(data);proof=read(receipt_path);branch=self.value['branch']
        allowed_sets=(None,'EXTRA_LOCAL') if branch=='LOCAL' else ('COMMON_BASE','EXTRA_BASE')
        require(d.get('schema')=='compass.article-local-field/1' and d.get('model_set') in allowed_sets
                and d.get('animal')==animal and d.get('scene')==scene and
                proof.get('sha256')==b['sha256'] and proof.get('animal')==animal and proof.get('scene')==scene
                and isinstance(d.get('channels'),dict) and set(d['channels'])==set(TARGETS)
                and proof.get('counts')=={t:len(ch['objects']) for t,ch in d['channels'].items()}
                and proof.get('binding',{}).get('units')=={t:ch['unit'] for t,ch in d['channels'].items()}
                and sha(proof['binding'].get('program')),
                'ANATOMICAL_QC_ARCHIVE','Архивное поле не соответствует проверенной квитанции.')
        check_binding(b);check_binding(r)
        return d,proof,[b,r]


    def scope(self,animal,project_id,target,units,release):
        """The historical replay's generation is distinct from live Analysis."""
        rows=sorted(deepcopy(list(units)),key=lambda r:r['scene_id'])
        require([r['scene_id'] for r in rows]==self.fields(animal),
                'ANATOMICAL_QC_ARCHIVE','Нужен полный архивный roster.')
        generation=identity(dict(archive=self.binding['sha256'],project=project_id,target=target,
                                release=release,units=rows))
        return make_scope(project_id=project_id,plan_id=self.binding['sha256'],generation_id=generation,
            target=target,roster=rows,release=release,environment_kind='REAL',
            source_kind='ARCHIVED_ARTICLE_REPLAY',source_binding=self.binding)

    def checked_plan(self,binding,schema):
        check_binding(binding)
        if binding['sha256'] not in self._plans:
            plan=verify_sealed(read(binding['path']),schema)
            rows={(r['animal'],r['scene'],r['target']):r for r in plan['roster']}
            require(len(rows)==len(plan['roster']),'ANATOMICAL_QC_ARCHIVE','Повтор plan roster.')
            self._plans[binding['sha256']]=(plan,rows)
        plan,rows=self._plans[binding['sha256']]
        require(plan['schema']==schema,'ANATOMICAL_QC_ARCHIVE','Другой тип archive plan.')
        return plan,rows


class SnapshotWitness:
    """Verify exact snapshot and addressed table shards, retaining only needed rows.

    The callback receives a manifest shard and returns (bytes, typed container
    binding). It may read a recovered content-addressed file or a ZIP member;
    the exact uncompressed SHA and size are checked independently here.
    """
    def __init__(self,manifest_bytes,manifest_binding,expected_sha256,read_shard,*,objects=False,boundary=lambda:None):
        require(sha(expected_sha256) and hashlib.sha256(manifest_bytes).hexdigest()==expected_sha256,
                'ANATOMICAL_QC_ARCHIVE','Изменён snapshot witness.')
        self.manifest=verify_sealed(_loads(manifest_bytes),'compass.dataset-analysis-snapshot/1')
        self.binding=dict(manifest_binding,role='ARCHIVED_SNAPSHOT_MANIFEST',member_sha256=expected_sha256)
        self.provenance={};self.objects=defaultdict(dict);self.refs=defaultdict(list);self.raw={};self.has_objects=objects
        require(self.manifest.get('biological_n')==1,'ANATOMICAL_QC_ARCHIVE','Snapshot другого масштаба.')
        for table in ('MODEL_PROVENANCE','OBJECTS') if objects else ('MODEL_PROVENANCE',):
            manifest=self.manifest['tables'][table];total=0
            for shard in manifest['shards']:
                boundary();data,binding=read_shard(shard)
                require(len(data)==shard['bytes'] and hashlib.sha256(data).hexdigest()==shard['sha256'],
                        'ANATOMICAL_QC_ARCHIVE','Изменён shard исходного Analysis.',file=shard['file'])
                part=data.splitlines();require(len(part)==shard['rows'],'ANATOMICAL_QC_ARCHIVE','Число строк shard изменилось.')
                total+=len(part);keys=set()
                for line in part:
                    row=_loads(line);key=(row.get('scene_id'),row.get('target'))
                    require(nonempty(key[0]) and key[1] in TARGETS,'ANATOMICAL_QC_ARCHIVE','Чужая строка snapshot.')
                    keys.add(key)
                    if table=='MODEL_PROVENANCE':
                        require(key not in self.provenance and row.get('project_id')==self.manifest['project_id']
                                and row.get('generation_id')==self.manifest['generation_id'],
                                'ANATOMICAL_QC_ARCHIVE','Повтор или чужая модельная строка.')
                        self.provenance[key]=row
                    else:
                        require(type(row.get('id')) is int and row['id'] not in self.objects[key],
                                'ANATOMICAL_QC_ARCHIVE','Повтор архивного объекта.')
                        # Keep only the fields that substantiate exact geometry
                        # and native photometry. Do not load GT, CHECK or W.
                        self.objects[key][row['id']]={k:row.get(k) for k in
                            ('id','object_key','scene_id','target','source_unit_key','observed_complete','context','fluorescence')}
                for key in sorted(keys):
                    self.refs[key].append(dict(binding,role='ARCHIVED_'+table+'_SHARD',
                                   member_sha256=shard['sha256'],member_bytes=shard['bytes']))
            require(total==manifest['rows'],'ANATOMICAL_QC_ARCHIVE','Неполная таблица snapshot.')

    def rows_for(self,scene,target):
        key=scene,target
        return self.objects.get(key,{})

    def bindings_for(self,scene,target):
        return ordered_bindings([self.binding,*self.refs.get((scene,target),[])])

    def checked_unit(self,scene,target):
        r=self.provenance.get((scene,target))
        require(r and r.get('role')=='PROJECT' and r.get('project_id')==self.manifest['project_id'],
                'ANATOMICAL_QC_ARCHIVE','Нет PROJECT unit в исходном snapshot.')
        native=r.get('native') or {}
        return dict(project_id=r['project_id'],scene_id=scene,target=target,
            unit_key=r['unit_key'],source_sha256=(native.get('file') or {}).get('sha256'),
            selectors=(native.get('scene') or {}).get('selectors'),grid=r['grid'],
            labels_sha256=(r.get('labels') or {}).get('sha256'),
            release=normalize_release(dict(mode=r['mode'],route=r['route'],method=r['method'],
                model_sha256=r.get('model_sha256'),assembly_profile_sha256=r.get('profile_sha256'),
                inference_profile_sha256=r.get('inference_profile_sha256'))),
            bindings=self.bindings_for(scene,target))


    def add_unit_raw(self,scene,target,result_binding,commit_binding):
        """Recover the whole-CORE native record by the exact snapshot unit commit.

        Only result/commit JSON are needed. The snapshot already pins this
        commit and the objects are separately hash-verified table shards.
        This does not declare absent binary files newly available.
        """
        u=self.checked_unit(scene,target)
        rb=dict(result_binding,role='ARCHIVED_ANALYSIS_UNIT_RESULT')
        cb=dict(commit_binding,role='ARCHIVED_ANALYSIS_UNIT_COMMIT')
        result=read(check_binding(rb));commit=verify_sealed(read(check_binding(cb)),'compass.analysis-commit/1')
        pins=[row for row in self.manifest.get('unit_commits',[]) if row.get('scene_id')==scene]
        require(len(pins)==1 and pins[0]['binding']['measurement_id']==self.manifest['measurement_id']
                and pins[0]['binding']['commits'].get(u['unit_key'])==commit['id']
                and commit['kind']=='UNIT' and commit['binding']==dict(plan_id=self.manifest['source_plan_id'],unit_key=u['unit_key'])
                and commit['files'].get('result.json')==rb['sha256'] and result['plan_id']==self.manifest['source_plan_id']
                and result['unit_key']==u['unit_key'] and result['no_mask_changes'] is True,
                'ANATOMICAL_QC_ARCHIVE','RAW-диапазон вне закреплённого UNIT commit.')
        src=result['source_unit']
        require(all(src.get(key)==u[key] for key in ('project_id','scene_id','target','grid'))
                and src['key']==u['unit_key'] and src.get('role')=='PROJECT'
                and src.get('generation_id')==self.manifest['generation_id']
                and (src.get('labels') or {}).get('sha256')==u['labels_sha256']
                and ((src.get('native') or {}).get('file') or {}).get('sha256')==u['source_sha256'],
                'ANATOMICAL_QC_ARCHIVE','RAW другой сцены, маски или поколения.')
        # Also preserve the exact measurement denominator of the UNIT result.
        self.raw[scene,target]=dict(raw=result['raw'],volume=result['geometry']['V_full_um3'],
                                    bindings=[rb,cb])

    def measure_native_range(self,scene,target,path,*,boundary=lambda:None):
        """Address only an unavailable whole-CORE range on the original CZI.

        No labels, W, model, or CHECK are read. This reader is allowed only
        for the exact registered full rectangle of the historic snapshot;
        relocation is proved by content SHA, not the basename of the CZI.
        """
        import numpy as np
        from .analysis_native import NativeReader,Transfer,Stats
        from .analysis_anatomical_qc_inputs import _native
        from .czi import source_identity

        unit=self.checked_unit(scene,target);r=self.provenance[scene,target];grid=unit['grid']
        require(r.get('observed_support_authority') in
                ('UPSTREAM_RECTANGULAR_ACQUIRED','EXACT_SHA_RECOVERED_NATIVE_RECTANGLE'),
                'ANATOMICAL_QC_ARCHIVE','Для неполной опоры требуется точный support.')
        n=deepcopy(r['native']);original=n.get('file') or {}
        b=typed_binding(path,'REMEASURED_NATIVE_RAW',expected_sha256=unit['source_sha256'],
                        media_type='application/x-zeiss-czi')
        require(n.get('kind')=='ORIGINAL_CZI' and original.get('bytes')==b['bytes'],
                'ANATOMICAL_QC_ARCHIVE','Перемещённый native источник другого формата или размера.')
        n['file']={k:b[k] for k in ('path','bytes','sha256')}
        n['file_record'].update(path=b['path'],identity=source_identity(Path(b['path'])))
        addr=source_address(unit['source_sha256'],unit['selectors'])
        valid,why=_native(dict(native=n,target=target,grid=grid,scene_id=scene),addr)
        require(valid is not None,'ANATOMICAL_QC_ARCHIVE','Нет зарегистрированного native RAW.',reason=why)
        facts=grid_facts(grid);shape=(len(grid['context_source_z']),*grid['shape_yx'])
        require(math.prod(shape)<=134217728,'ANATOMICAL_QC_ARCHIVE','Сетка вне RAM-бюджета.')
        volume=facts['core_voxels_max']*facts['voxel_um3']
        with NativeReader(n) as reader:
            transfer=Transfer(grid,shape,reader);w=transfer.weights(np.ones(shape[1:],float));stats=Stats(dense=True)
            for z in grid['core_source_z']:
                boundary();stats.add(reader.plane(z),w,z)
            whole=stats.result(reader.voxel_volume,reader.unit)
        check_binding(b)
        require(math.isclose(whole['V_um3'],volume,rel_tol=1e-9,abs_tol=1e-8),
                'ANATOMICAL_QC_ARCHIVE','Native диапазон измерен на другой опоре.')
        self.raw[scene,target]=dict(volume=volume,bindings=[b],authority='VERIFIED_NATIVE_SOURCE',
            raw=dict(state='OBSERVED',source_identity=addr['sha256'],source_Z_interpolated=False,
                      raw_interpolated=False,unit=n['unit'],whole_core=whole))
        return self.range_for(scene,target,addr['sha256'],volume)[0]

    def range_for(self,scene,target,source_sha,volume):
        record=self.raw.get((scene,target))
        if not record:return None,[]
        for b in record['bindings']:check_binding(b)
        raw=record['raw'];whole=raw.get('whole_core') or {}
        valid=(raw.get('state')=='OBSERVED' and raw.get('source_identity')==source_sha
             and raw.get('source_Z_interpolated') is False and raw.get('raw_interpolated') is False
             and number(whole.get('V_um3')) and math.isclose(record['volume'],volume,rel_tol=1e-9,abs_tol=1e-8)
             and math.isclose(whole['V_um3'],volume,rel_tol=1e-9,abs_tol=1e-8)
             and number(whole.get('P10')) and number(whole.get('P95')) and whole['P95']>=whole['P10']
             and nonempty(whole.get('unit')) and whole['unit']==raw.get('unit'))
        return (dict(P10=float(whole['P10']),P95=float(whole['P95']),unit=whole['unit'],
                    source_sha256=source_sha,authority=record.get('authority','VERIFIED_COMMITTED_NATIVE')) if valid else None),record['bindings']


def _one(bindings,role,*,target=None):
    rows=[b for b in bindings if b['role']==role and (target is None or b.get('target')==target)]
    require(len(rows)==1,'ANATOMICAL_QC_ARCHIVE','Нет однозначной archive authority.',role=role,target=target)
    return rows[0]


def _verify_direct_unit(roster,d,proof,witness,target):
    """Read the actual BASE/extra-unit provenance, not an asserted release.

    Archive adapters do not admit new datasets. Their inputs are already
    pinned by the publication/recovery inventory; additionally reconcile
    the source plan, mask hash, model and recipe for the exact unit.
    """
    from .analysis_sources import _xy_grid
    bindings=witness['bindings'];ch=d['channels'][target];branch=roster.value['branch']
    mask=_one(bindings,'ARCHIVED_ACCEPTED_MASKS')
    require(mask['sha256']==ch['labels'],'ANATOMICAL_QC_ARCHIVE','Другая архивная маска.')
    base,_=roster.checked_plan(_one(bindings,'COMMON_BASE_PLAN'),'article.common-base-plan/1')
    inf=identity(base['inference_profile'])
    require(base.get('CHECK_used_for_selection') is False,
            'ANATOMICAL_QC_ARCHIVE','CHECK не выбирает профиль.')
    if d.get('model_set') in ('EXTRA_LOCAL','EXTRA_BASE'):
        p,index=roster.checked_plan(_one(bindings,'ARCHIVED_EXTRA_PLAN'),'article.extra-biology-plan/1')
        require(p['project_id']==witness['project_id'] and p['common_plan_id']==base['id']
                and p['guard_id']==proof['binding']['guard'],
                'ANATOMICAL_QC_ARCHIVE','Чужая extra generation.')
        # The archived producer used a per-field, per-variant plan composed
        # of all three actual unit receipts. Recreate that precise ID.
        unit_proofs={};chosen=None
        for t in TARGETS:
            b=_one(bindings,'ARCHIVED_EXTRA_UNIT_RESULT',target=t);rr=read(check_binding(b))
            row=index[d['animal'],d['scene'],t];catalog=row['catalog'];other=d['channels'][t]
            require(rr['branch']==branch and rr['scene']==d['scene'] and rr['target']==t
                    and rr['source_sha256']==catalog['source_sha']==d['source_sha256']
                    and catalog['selector']==d['selectors'] and rr['grid']==row['grid']
                    and _xy_grid(rr['grid'])==d['grid']
                    and rr['image_sha256']==row['image_sha256'] and rr['preparation_sha256']==row['preparation_sha256']
                    and rr['inference']==inf and rr['mask_sha256']==other['labels']
                    and other['unit']==branch+'/'+row['key']
                    and rr['mode']==other['mode'] and rr['method']==other['method'] and rr['weights_sha256']==other['weights'],
                    'ANATOMICAL_QC_ARCHIVE','Не совпал extra-unit с исходным W/маской/сценой.')
            if branch=='BASE':
                require(rr['weights_sha256']==base['weights_sha256'] and rr['method']=='G0'
                        and rr['mode']=='BASE' and rr['profile_sha256']==base['assembly_recipe_sha256'],
                        'ANATOMICAL_QC_ARCHIVE','Чужой BASE extra выпуск.')
            else:
                model=p['models'][t];profile=p['profiles'][t]
                require(rr['weights_sha256']==model['checkpoint_sha256'] and rr['mode']==model['mode']
                        and rr['method']==profile['method'] and rr['profile_sha256']==profile['profile_sha256'],
                        'ANATOMICAL_QC_ARCHIVE','Чужой LOCAL extra выпуск.')
            unit_proofs[t]=dict(result_sha256=b['sha256'],mask_sha256=rr['mask_sha256'],
                logit_statistics_sha256=rr['logit_statistics_sha256'],weights_sha256=rr['weights_sha256'],
                mode=rr['mode'],method=rr['method'],assembly_profile_sha256=rr['profile_sha256'],image_sha256=rr['image_sha256'])
            if t==target:chosen=rr
        require(identity(dict(plan=p['id'],variant=branch,units=unit_proofs))==proof['binding']['plan'],
                'ANATOMICAL_QC_ARCHIVE','Изменена per-field extra receipt.')
        if branch=='LOCAL':
            u=read(check_binding(_one(bindings,'ARCHIVED_EXTRA_LOCAL_UNIT')))
            pb=_one(bindings,'ARCHIVED_EXTRA_LOCAL_PROFILE');profile=read(check_binding(pb))
            require(u['project_id']==witness['project_id'] and u['scene_id']==d['scene']
                    and u['target']==target and u['role']=='PROJECT' and u['state']=='COMPLETE'
                    and u['method']==chosen['method'] and u['mode']==chosen['mode']
                    and u['grid']==chosen['grid'] and u['files']['profile.json']==chosen['profile_sha256']==pb['sha256']
                    and u['binding']['profile_sha256']==identity(profile) and profile['method']==chosen['method'],
                    'ANATOMICAL_QC_ARCHIVE','Не подтверждён точный метод/профиль extra LOCAL.')
            assembly=u['binding']['profile_sha256']
        else:assembly=base['assembly_recipe_sha256']
    else:
        require(branch=='BASE','ANATOMICAL_QC_ARCHIVE','Для исходного LOCAL нужен SnapshotWitness.')
        _,index=roster.checked_plan(_one(bindings,'COMMON_BASE_PLAN'),'article.common-base-plan/1')
        row=index[d['animal'],d['scene'],target];catalog=row['catalog'];b=_one(bindings,'ARCHIVED_BASE_UNIT_RESULT')
        rr=read(check_binding(b))
        require(rr['schema']=='article.common-base-field/1' and rr['plan_id']==base['id']==proof['binding']['plan']
                and row['project_id']==witness['project_id'] and row['key']==rr['key']==ch['unit']
                and rr['scene']==d['scene'] and rr['target']==target and rr['animal']==d['animal']
                and catalog['source_sha']==d['source_sha256'] and catalog['selector']==d['selectors']
                and rr['grid']==row['grid'] and _xy_grid(rr['grid'])==d['grid']
                and rr['image_sha256']==row['image_sha256'] and rr['preparation_sha256']==row['preparation_sha256']
                and rr['weights_sha256']==ch['weights']==base['weights_sha256'] and rr['masks_sha256']==ch['labels']
                and rr['inference_profile_sha256']==inf and rr['assembly']['method']==ch['method']=='G0'
                and rr['assembly']['recipe_sha256']==base['assembly_recipe_sha256'],
                'ANATOMICAL_QC_ARCHIVE','Не совпал исходный BASE unit.')
        assembly=base['assembly_recipe_sha256']
    expected=dict(mode=ch['mode'],model_sha256=ch['weights'],route='SLICE_2D_STITCH_ANISOTROPIC',
                  method=ch['method'],assembly_profile_sha256=assembly,inference_profile_sha256=inf)
    require(witness['release']==expected,'ANATOMICAL_QC_ARCHIVE','Архивный release не выведен из закреплённой unit.')


def _native_verified(ch,source_sha):
    proof=ch.get('native_verification') or {}
    raw=ch.get('raw') or {}
    return proof.get('state')=='VERIFIED_EXACT_SHA_NATIVE_CZI' and \
        (proof.get('file') or {}).get('sha256')==source_sha and \
        raw.get('source_identity')==source_sha


def _historical_photo(obj,row,source_sha,unit_key,acquisition,*,archived_native_verified):
    """Reconcile a compact archive with the original full native object row."""
    require(row.get('object_key')==obj['key'] and row.get('source_unit_key')==unit_key
            and row.get('observed_complete')==obj['complete'],
            'ANATOMICAL_QC_ARCHIVE','Исторический объект другого исходного ID.')
    c=row['context'];fl=row.get('fluorescence') or {};raw=fl.get('context') or {}
    orig=fl.get('background') or {};recorded=obj['background']
    require(c['anchor_xyz_um']==obj['point'] and c['occupied_source_z']==obj['z']
            and math.isclose(c['volume_um3'],obj['volume_um3'],rel_tol=1e-11,abs_tol=1e-9),
            'ANATOMICAL_QC_ARCHIVE','Архивный объект изменил физическую геометрию.')
    available=(fl.get('source_identity')==source_sha and number(raw.get('V_um3'))
               and math.isclose(raw['V_um3'],obj['volume_um3'],rel_tol=1e-9,abs_tol=1e-8)
               and nonempty(fl.get('unit')) and raw.get('unit')==fl['unit']
               and raw.get('state') in ('OBSERVED','OBSERVED_UNCALIBRATED')
               and fl.get('context_scope')==('COMPLETE_OBSERVED_MASK' if obj['complete'] else 'OBSERVED_FRAGMENT_ONLY'))
    if available:
        require(raw.get('digital_endpoint_fraction')==obj.get('digital_endpoint_fraction'),
                'ANATOMICAL_QC_ARCHIVE','Архивная доля digital endpoints изменилась.')
        if 'MAD' in recorded:
            require(archived_native_verified,'ANATOMICAL_QC_ARCHIVE','Нет exact native witness для повторно измеренного фона.')
            # The article operator may have remeasured the local background,
            # but it retained the exact native mask median from the unit.
            bg=recorded
        else:
            bg=orig
            if recorded.get('state')=='OBSERVED':
                require(bg.get('state')=='OBSERVED' and bg.get('median')==recorded.get('median'),
                    'ANATOMICAL_QC_ARCHIVE','Нет доказательства исходного фона.')
    else:
        bg=None
    return photometry(raw if available else None,bg,eligible_geometry=obj['core'] and obj['complete'],
        authority='VERIFIED_COMMITTED_NATIVE' if available else None,
        source_sha256=source_sha if available else None,unit=fl.get('unit'),acquisition_family=acquisition,
        archived_contrast=obj.get('contrast'),reason='ARCHIVED_NATIVE_OBJECT_PROVENANCE_UNAVAILABLE')


def archived_field_evidence(scope,profile,roster,animal,scene,path,receipt_path,*,
                            receipt_sha256,unit_witness,snapshot=None,acquisition_family=None,
                            producer_binding=None):
    """Convert one exact historic field. This is an explicitly admitted replay,
    never an automatic live Analysis import.

    unit_witness is taken from the verified original MODEL_PROVENANCE or the
    accepted extra/common unit manifest; it identifies the assembly and input.
    A scalar without a stored mask median is accepted only with explicit
    positive MAD and exact native-CZI producer proof. Compact historical
    records lacking MAD require SnapshotWitness.
    """
    require(scope==roster.scope(animal,scope['project_id'],scope['target'],scope['roster'],scope['release']),
            'ANATOMICAL_QC_ARCHIVE','Выберите полный исходный архивный roster.')
    d,proof,bindings=roster.read_field(animal,scene,path,receipt_path,receipt_sha256=receipt_sha256)
    target=scope['target'];ch=d['channels'][target];grid=d['grid'];source=source_address(d['source_sha256'],d['selectors'])
    require(unit_witness.get('project_id')==scope['project_id'] and unit_witness.get('scene_id')==scene
            and unit_witness.get('target')==target and unit_witness.get('unit_key')==ch['unit']
            and unit_witness.get('source_sha256')==d['source_sha256'] and unit_witness.get('selectors')==d['selectors']
            and unit_witness.get('grid')==grid and unit_witness.get('labels_sha256')==ch['labels']
            and unit_witness.get('release')==scope['release']
            and (ch['mode'],ch['method'],ch['weights'])==(scope['release']['mode'],
                scope['release']['method'],scope['release']['model_sha256']) and unit_witness.get('bindings'),
            'ANATOMICAL_QC_ARCHIVE','Архивный выпуск/сетка/маска не совпали с подтверждённой единицей.')
    bindings.extend(unit_witness['bindings'])
    for b in unit_witness['bindings']:check_binding(b)
    ff=compatible_grid(profile,grid);whole=ch['volumes']['whole']
    obs=volume_voxels(whole['volume_um3'],grid,maximum=ff['core_voxels_max'],positive=True)
    require(obs==ff['core_voxels_max'],'ANATOMICAL_QC_ARCHIVE','Для неполной опоры нужен исходный support, а не только объём.')
    areas={int(k): volume_voxels(v,grid,maximum=obs,positive=True) for k,v in whole['mask_um3'].items()}
    require(len(areas)==len(whole['mask_um3']) and set(areas)<={o['id'] for o in ch['objects']},
            'ANATOMICAL_QC_ARCHIVE','Не согласован полный roster CORE-масок.')
    occ=sum(areas.values());geom=dict(observed_voxels=obs,foreground_voxels=occ,support_profile=dict(kind='FULL_RECTANGULAR'))
    hist=snapshot.rows_for(scene,target) if snapshot else {}
    if snapshot:
        expected=snapshot.checked_unit(scene,target)
        require(all(unit_witness.get(k)==expected[k] for k in expected if k!='bindings')
                and (not snapshot.has_objects or set(hist)=={o['id'] for o in ch['objects']}),
                'ANATOMICAL_QC_ARCHIVE','Исторический roster или исходная unit отличается.')
        bindings.extend(snapshot.bindings_for(scene,target))
    else:_verify_direct_unit(roster,d,proof,unit_witness,target)
    native_ok=_native_verified(ch,source['sha256'])
    # Older remeasurement saved exact file SHA directly rather than /state/file.
    # It is accepted only alongside the original committed numerical snapshot.
    old_native=(ch.get('native_verification') or {})
    old_native_ok=bool(snapshot and old_native.get('sha256')==source['sha256']
                        and (ch.get('raw') or {}).get('source_identity')==source['sha256'])
    if producer_binding is not None:
        require(producer_binding['sha256']==proof['binding']['program'],
                'ANATOMICAL_QC_ARCHIVE','Другой producer закреплённой photometry.')
        check_binding(producer_binding);bindings.append(producer_binding)
    native_unit=(ch.get('raw') or {}).get('unit') or ((ch.get('raw') or {}).get('whole_core') or {}).get('unit')
    # Old compact records use the original fully bound snapshot unit.
    # A missing explicit archive unit is not silently promoted to ADU.
    objects=[]
    for o in ch['objects']:
        oid=o['id'];eligible=o['core'] and o['complete']
        if hist:
            photo=_historical_photo(o,hist[oid],source['sha256'],ch['unit'],acquisition_family,
                                    archived_native_verified=native_ok or old_native_ok)
        elif native_ok and producer_binding is not None:
            photo=photometry(dict(median=None,q_raw_J_over_V=o.get('q_raw'),
                                digital_endpoint_fraction=o.get('digital_endpoint_fraction')),o.get('background'),
                eligible_geometry=eligible,authority='VERIFIED_ARCHIVED_NATIVE_FORMULA',
                source_sha256=source['sha256'],archived_contrast=o.get('contrast'),unit=native_unit,
                acquisition_family=acquisition_family)
        else:
            photo=photometry(None,None,eligible_geometry=eligible,reason='ARCHIVED_NATIVE_WITNESS_UNAVAILABLE',
                              acquisition_family=acquisition_family)
        v=volume_voxels(o['volume_um3'],grid,maximum=ff['context_voxels_max'],positive=True)
        flags=[]
        if not o['complete']:flags.append('OBSERVED_BOUNDARY_OR_INVALID_SUPPORT')
        # The historic compact row stores an independent within-ID flag but
        # not the component fraction. It is never substituted for crowding.
        if o.get('rules',{}).get('GEOMETRY_FRAGMENTED')=='TRUE':flags.append('ARCHIVED_FRAGMENTED_ID')
        objects.append(object_record(id=oid,key=o['key'],anchor_xyz_um=o['point'],
            anchor_in_core=o['core'],observed_complete=o['complete'],context_voxels=v,
            core_voxels=areas.get(oid,0),occupied_source_z=o['z'],photo=photo,flags=flags))
    range_=dict(reason='ARCHIVED_NATIVE_RANGE_UNAVAILABLE')
    raw=(ch.get('raw') or {}).get('whole_core') or {}
    if (native_ok and producer_binding is not None or old_native_ok) and number(raw.get('V_um3')) and math.isclose(raw['V_um3'],whole['volume_um3'],rel_tol=1e-9,abs_tol=1e-8):
        if number(raw.get('P10')) and number(raw.get('P95')) and raw['P95']>=raw['P10'] and native_unit:
            range_=dict(P10=float(raw['P10']),P95=float(raw['P95']),unit=native_unit,
                        source_sha256=source['sha256'],authority='VERIFIED_ARCHIVED_NATIVE_FORMULA')
    if snapshot and 'P10' not in range_:
        recovered,refs=snapshot.range_for(scene,target,source['sha256'],whole['volume_um3'])
        bindings.extend(refs)
        if recovered:range_=recovered
    return evidence(scope,profile,scene_id=scene,unit_key=ch['unit'],source=source,grid=grid,
        geometry=geom,objects=objects,bindings=bindings,acquisition_family=acquisition_family,
        geometry_authority='ARCHIVED_REGISTERED_FULL_CORE_REPLAY',
        raw_authority='COMMITTED_OBJECT_WITNESS' if hist else 'ARCHIVED_NATIVE_FORMULA' if native_ok and producer_binding else 'NOT_AVAILABLE',
        raw_range=range_)
