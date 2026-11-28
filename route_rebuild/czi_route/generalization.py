"""P12 -> immutable P19 planning snapshots; strictly separate from product C."""
from __future__ import annotations

import os
import shutil
import stat
import uuid
import zipfile
from pathlib import Path
from .core import RouteError, atomic_bytes, atomic_json, file_hash, identity, MODEL_SHA256
from . import experiment as p12
from .research_catalog import make_catalog, validate_catalog_legacy
from .generalization_plan import derive_legacy
from .research_checks import derive_checked, validate_catalog_v2, PROFILE, REASONS_V2
from .generalization_report import report_files, REASONS, STATES

SCHEMA_V1 = 'czi-route.generalization-plan/1'
RELEASE_V1 = 'czi-route.generalization-release/1'
SCHEMA = 'czi-route.generalization-plan/2'
RELEASE = 'czi-route.generalization-release/2'
LIMIT = 256*1024**2
SPEC_FILES = ('generalization_protocol_v0_3.json', 'model_training_provenance_template.json',
              'generalization_metric_dictionary.json', 'chart_catalogue_v0_2.json')


def build_payload(experiment, catalog, seed, rid, created_at, title, *, _version=2):
    if _version not in (1, 2):
        raise ValueError('unsupported research plan version')
    uuid.UUID(rid)
    if not isinstance(title, str) or not title.strip() or len(title) > 500:
        raise RouteError('RESEARCH_TITLE', 'Введите название исследования, не длиннее500символов.')
    catalog = (validate_catalog_legacy if _version == 1 else validate_catalog_v2)(catalog, experiment)
    definition = (derive_legacy if _version == 1 else derive_checked)(catalog, seed)
    charts = [dict(c, binding_state='PARTIAL_PLANNING_ONLY' if c['id'] in ('E21', 'E31') else 'NOT_RUN',
                   reason='PLANNED_MEMBERSHIP_NOT_FITTED_MODEL' if c['id']=='E21' else
                   '42_EXPECTED_CELLS_NO_TRAINING' if c['id']=='E31' else 'NO_QUALIFIED_RESEARCH_PREDICTIONS')
              for c in p12.read(p12.BASE/'chart_catalogue_v0_2.json') if c['id'] in ['E'+str(i) for i in range(21,32)]]
    result = dict(schema=SCHEMA_V1 if _version == 1 else SCHEMA, id=rid, created_at=created_at, title=title.strip(), seed=seed,
                experiment_release_id=experiment['id'], experiment_id=experiment['experiment']['id'],
                experiment_scope=experiment['experiment']['scope'], biological_n_observed=experiment['biological_n_observed'],
                source_fingerprint=experiment['source_fingerprint'], source_manifest_sha256=None,
                catalog=catalog, charts=charts, reason_labels=REASONS if _version == 1 else REASONS_V2, status_labels=STATES,
                specification=dict(protocol='P19', revision='0.3', files_sha256={n:file_hash(p12.BASE/n) for n in SPEC_FILES}),
                metric_dictionary=p12.read(p12.BASE/'generalization_metric_dictionary.json'),
                scientific_qualification=False, scientific_model_C=False, new_human_annotations=0,
                initialization=dict(expected_model='cpsam_v2', expected_base_sha256=MODEL_SHA256,
                                    actual_loaded_sha256=None, loaded=False, fresh_optimizer_required=True),
                barrier=dict(membership_and_recipe_frozen=True, outer_models_frozen=False,
                             CHECK_results_released=False, automatic_launch=False),
                actual_checkpoint_transfer_evidence='NOT_RUN', recipe_version='P19_PLANNING_V1' if _version == 1 else PROFILE,
                **definition)
    if _version == 2:
        result['validation_profile'] = PROFILE
    return result


def review_payload(data):
    """Current metadata audit for display; never rewrites an archived V1 plan."""
    if data['schema'] == SCHEMA:
        return data
    import copy
    view = copy.deepcopy(data)
    view.update(derive_checked(data['catalog'], data['seed']))
    view.update(reason_labels=REASONS_V2, current_review_profile=PROFILE)
    return view


def create_plan(source_release, output, *, mode='REGISTERED_UNKNOWN', catalog=None, seed=20261030,
                title='Исследование переноса', expected_source_manifest=None):
    source_release, output = Path(source_release).resolve(), Path(output).resolve()
    source = p12.validate_release(source_release)
    source_hash = file_hash(source_release/'manifest.json')
    if expected_source_manifest is not None and source_hash != expected_source_manifest:
        raise RouteError('RESEARCH_STALE_SOURCE', 'Выбранный P12 изменился после просмотра.')
    if output == source_release or output.is_relative_to(source_release):
        raise RouteError('RESEARCH_OUTPUT', 'Сохраните исследование вне неизменяемого P12-снимка.')
    for ancestor in source_release.parents:
        if ((ancestor/'experiment.json').is_file() or (ancestor/'manifest.json').is_file()) and output.is_relative_to(ancestor):
            raise RouteError('RESEARCH_OUTPUT', 'Исследование нельзя записать внутрь исходного workspace или снимка.')
    catalog = make_catalog(source, mode) if catalog is None else validate_catalog_v2(catalog, source)
    rid = str(uuid.uuid4())
    data = build_payload(source, catalog, seed, rid, p12.now(), title)
    data['source_manifest_sha256'] = source_hash
    output.mkdir(parents=True, exist_ok=True)
    with p12.writer(output):
        building = output/('.building-'+rid)
        building.mkdir()
        try:
            shutil.copytree(source_release, building/'bound_experiment')
            if file_hash(building/'bound_experiment/manifest.json') != source_hash:
                raise RouteError('RESEARCH_SOURCE_CHANGED', 'P12 изменился во время копирования.')
            for n in SPEC_FILES:
                atomic_bytes(building/'specification'/n, (p12.BASE/n).read_bytes())
            for n,b in report_files(data).items():
                atomic_bytes(building/n,b)
            entries = {str(f.relative_to(building)):dict(sha256=file_hash(f), bytes=f.stat().st_size)
                       for f in sorted(building.rglob('*')) if f.is_file()}
            if sum(v['bytes'] for v in entries.values()) > LIMIT:
                raise RouteError('RESEARCH_BUDGET', 'Исследование превышает256MiB.')
            atomic_json(building/'manifest.json',dict(schema=RELEASE,id=rid,immutable=True,files=entries))
            validate_plan(building)
            final = output/rid
            os.rename(building,final)
            return final
        finally:
            if building.exists():
                shutil.rmtree(building)


def validate_plan(root):
    root = Path(root).resolve()
    try:
        m = p12.read(root/'manifest.json')
        if m['schema'] not in (RELEASE_V1, RELEASE) or m['immutable'] is not True:
            raise ValueError('manifest schema')
        version = 1 if m['schema'] == RELEASE_V1 else 2
        uuid.UUID(m['id'])
        entries = m['files']
        if not isinstance(entries, dict) or len(entries) > 6000 or sum(v['bytes'] for v in entries.values()) > LIMIT:
            raise ValueError('budget')
        if any(f.is_symlink() for f in root.rglob('*')):
            raise ValueError('symlink')
        actual = {str(f.relative_to(root)) for f in root.rglob('*') if f.is_file()}
        if actual != set(entries)|{'manifest.json'}:
            raise ValueError('file universe')
        for n,v in entries.items():
            f = p12.path_in(root,n)
            if type(v['bytes']) is not int or not 0 <= v['bytes'] <= LIMIT or f.stat().st_size != v['bytes'] or file_hash(f) != v['sha256']:
                raise ValueError('changed '+n)
        source = p12.validate_release(root/'bound_experiment')
        data = p12.read(root/'generalization_plan.json')
        if data['schema'] != (SCHEMA_V1 if version == 1 else SCHEMA):
            raise ValueError('plan/release version binding')
        if data['id'] != m['id'] or data['source_manifest_sha256'] != file_hash(root/'bound_experiment/manifest.json'):
            raise ValueError('source/plan identity')
        expected = build_payload(source, data['catalog'], data['seed'], data['id'], data['created_at'], data['title'], _version=version)
        expected['source_manifest_sha256'] = data['source_manifest_sha256']
        if expected != data:
            raise ValueError('semantic plan binding')
        for n,h in data['specification']['files_sha256'].items():
            if file_hash(root/'specification'/n) != h:
                raise ValueError('specification binding')
        for n,b in report_files(expected).items():
            if (root/n).read_bytes() != b:
                raise ValueError('report binding '+n)
        return data
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise RouteError('RESEARCH_PLAN_CHANGED', 'Исследовательский снимок не прошёл проверку согласованности.', detail=str(error)) from error


def export_plan(root, target):
    root, target = Path(root).resolve(), Path(target).resolve()
    validate_plan(root)
    if target.exists() or target.is_relative_to(root):
        raise RouteError('RESEARCH_EXPORT_EXISTS', 'Выберите новое имя вне неизменяемого снимка.')
    from .artifact_paths import protect_destination
    protect_destination(target)
    target.parent.mkdir(parents=True,exist_ok=True)
    temporary = target.with_name('.'+target.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with zipfile.ZipFile(temporary,'w',zipfile.ZIP_DEFLATED) as z:
            for f in sorted(root.rglob('*')):
                if f.is_file():
                    z.write(f,str(f.relative_to(root)))
        os.link(temporary,target)
    finally:
        if temporary.exists():temporary.unlink()
    return dict(path=str(target),sha256=file_hash(target),bytes=target.stat().st_size)


def import_plan(archive, cache):
    archive, cache = Path(archive).resolve(), Path(cache).resolve()
    if archive.stat().st_size > LIMIT:
        raise RouteError('RESEARCH_BUDGET','ZIP превышает256MiB.')
    digest = file_hash(archive)
    cache.mkdir(parents=True,exist_ok=True)
    final = cache/digest
    if final.exists():
        validate_plan(final)
        return final
    building = cache/('.import-'+uuid.uuid4().hex)
    building.mkdir()
    try:
        with zipfile.ZipFile(archive) as z:
            items = z.infolist()
            if len(items)>6001 or len({i.filename for i in items})!=len(items) or sum(i.file_size for i in items)>LIMIT:
                raise RouteError('RESEARCH_BUDGET','Неверный состав ZIP.')
            for item in items:
                if item.is_dir() or stat.S_ISLNK(item.external_attr>>16) or item.flag_bits&1:
                    raise RouteError('RESEARCH_PATH','Ссылки и зашифрованные записи не допускаются.')
                dst = p12.path_in(building,item.filename)
                dst.parent.mkdir(parents=True,exist_ok=True)
                with z.open(item) as src,dst.open('xb') as out:
                    shutil.copyfileobj(src,out,1024*1024)
        validate_plan(building)
        if file_hash(archive)!=digest:
            raise RouteError('RESEARCH_IMPORT_CHANGED','ZIP изменился во время чтения.')
        os.rename(building,final)
        return final
    finally:
        if building.exists():shutil.rmtree(building)
