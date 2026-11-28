"""Frozen field rosters and independent, addressable mask-filter evidence."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

from . import analysis_input_passport as P, analysis_object_risk as R
from .analysis_contracts import require, sealed, verify_sealed
from .analysis_dataset_math import FILTERS, number, qc_statistics
from .analysis_qc import P16, scene_state
from .core import check_cancel, file_hash

STRICT = 'STRICT_SCALARS'
BROAD = 'BROAD_STRICT'
PROFILES = (*FILTERS, STRICT)
RULES = ('GEOMETRY_FRAGMENTED', 'LOW_AXIAL_SUPPORT', 'LOW_CONTRAST', 'LOW_MARGIN')
RISK = R.profile(RULES)
PROFILE_PROTOCOL = sealed(dict(schema='compass.summary-mask-profile/1', name=STRICT, risk=RISK,
    p16='DROP_P16_BAD', censor='DROP_CONFIRMED_CENSORED',
    margin_rule='VERIFIED_FINITE_MEDIAN_WITHOUT_CP_REASON',
    unknown='RETAIN_WITH_COVERAGE'))


def field_rosters(source, snapshot, files, supplement, units):
    expected = set(source.cohorts['ALL_EXPECTED']['scene_ids'])
    rosters = dict(source.cohorts)
    declared = files.get('review-queue.json')
    queue = None
    if declared and (source.directory/'review-queue.json').is_file():
        raw, _ = P._read_bytes(source.directory/'review-queue.json', 32*1024**2, declared)
        queue = verify_sealed(P._json(raw), 'compass.analysis-af488-review-queue/1')
        require(queue['plan_id']==snapshot['source_plan_id'] and set(queue['roster'])==expected
                and set(queue['required'])<=expected and len(set(queue['required']))==len(queue['required']),
                'SUMMARY_QUEUE_SCOPE','Очередь AF488 относится к другой редакции или составу.')
    combined = {}
    if queue is not None and set(source.scenes)==expected and not queue['blocked']:
        for scene in sorted(expected):
            row = source.scenes[scene]
            u = units.get((scene,'488_soma'))
            audit = supplement.get(u['unit_key']) if u else None
            failed = ('FAIL' in row.get('priority_p16_states', ())
                      or bool(audit and audit['scene_state']=='FAIL'))
            reasons = []
            if scene in queue['required']:
                reasons.append('AF488_REVIEW_QUEUE')
            if failed:
                reasons.append('AF488_P16_FAIL')
            if reasons:
                combined[scene] = reasons
        rosters[BROAD] = sealed(dict(schema='compass.summary-field-roster/1',
            queue_id=queue['id'], queue_sha256=declared, numeric_id=source.passport['numeric_id'],
            scene_ids=sorted(expected-combined.keys()), diagnostic_exclusions=combined))
    return rosters


def _member(z, name, maximum, pin=None):
    entry = z.getinfo(name)
    require(0 < entry.file_size <= maximum and (pin is None or entry.file_size==pin['bytes']),
            'SUMMARY_P16_BYTES','Недопустимый размер части архива P16.')
    data = z.read(entry)
    require(pin is None or sha256(data).hexdigest()==pin['sha256'],
            'SUMMARY_P16_SHA','Контрольная сумма части архива P16 изменилась.')
    return P._json(data)


def open_supplement(path, source, units, *, cancel=None):
    """Verify the November original-field study as a separate revision."""
    if not path:
        return {}, None
    path = Path(path)
    require(path.is_file() and path.stat().st_size<=128*1024**2, 'SUMMARY_P16_ARCHIVE',
            'Укажите архив закреплённой диагностики P16.')
    digest = file_hash(path,cancel)
    with ZipFile(path) as z:
        require(len(z.namelist())==len(set(z.namelist())) and len(z.namelist())<=16384,
                'SUMMARY_P16_ARCHIVE','В архиве P16 обнаружены повторные имена или слишком много файлов.')
        study = verify_sealed(_member(z,'p16-project-verification.json',8*1024**2),
                              'compass-oneoff.original-p16-project-audit/1')
        parent = source.passport
        require(study['primary_commit']['sha256']==parent['commit_sha256']
                and study['state']=='COMPLETE' and study['immutable_primary'] is True
                and study['original_fields'] is True and study['native_profile_claimed'] is False
                and study['optimization_of_thresholds'] is False and study['thresholds']==P16,
                'SUMMARY_P16_SCOPE','Дополнение P16 несовместимо с численным снимком или порогами.')
        train = verify_sealed(_member(z,'p16-train-verification.json',8*1024**2,study['train']),
                              'compass-oneoff.original-p16-train-audit/1')
        require(train['id']==study['train_id'] and train['project_id']==parent['source_project_id']
                and train['case_count']==2 and train['CHECK_read'] is False
                and train['new_inference'] is False and train['mask_changes'] is False
                and train['fit_thresholds'] is False and train['thresholds']==P16,
                'SUMMARY_P16_TRAIN','Дополнение не связано с двумя исходными TRAIN и закреплёнными правилами.')
        expected = {u['unit_key']:u for u in units.values()}
        require(set(expected)==set(study['units']) and len(expected)==study['expected_unit_count'],
                'SUMMARY_P16_ROSTER','В дополнении P16 другой набор поканальных объёмов.')
        reviews = {}
        for key, pin in sorted(study['units'].items()):
            check_cancel(cancel)
            part = verify_sealed(_member(z,f'unit-p16/{key}.json',8*1024**2,pin),
                                 'compass-oneoff.original-p16-unit-audit/1')
            unit, b, report = expected[key],part['binding'],part['report']
            require(report['unit_key']==key and report['scene_id']==unit['scene_id']
                    and report['target']==unit['target'] and b['train_id']==train['id']
                    and b['labels']['sha256']==(unit.get('labels') or {}).get('sha256')
                    and b['upstream']['sha256']==(unit.get('upstream') or {}).get('sha256')
                    and report['variant']['weights_sha256']==unit['model_sha256'],
                    'SUMMARY_P16_UNIT','Дополнение P16 содержит чужие маски или модель.')
            objects = {}
            for obj in part['objects']:
                require(type(obj['id']) is int and 0<obj['id']<2**32 and obj['id'] not in objects
                        and P.is_sha(obj['object_key']) and obj['state'] in ('GOOD','WARN','BAD','UNKNOWN'),
                        'SUMMARY_P16_IDS','Неверный ID или статус объекта в дополнении P16.')
                objects[obj['id']] = obj
            require(len(objects)==report['objects']
                    and report['anchored_P16']['state'] in ('PASS','FAIL','INDETERMINATE','NOT_EVALUATED'),
                    'SUMMARY_P16_ROSTER','Нарушен состав объектов дополнительной диагностики P16.')
            reviews[key] = dict(id=part['id'],sha256=pin['sha256'],objects=objects,
                                scene_state=report['anchored_P16']['state'])
    check_cancel(cancel)
    require(file_hash(path,cancel)==digest,'SUMMARY_P16_SHA','Архив P16 изменился при чтении.')
    return reviews,dict(revision=study['id'],sha256=digest,train_id=train['id'],
                         scope=study['scope'],scene_counts=study['scene_counts'],
                         object_counts=study['object_counts'])


def mask_evidence(by_id, audit=None):
    """Calculate all profiles over the immutable source object addresses."""
    excluded = {profile:{} for profile in PROFILES if profile!='ALL_IDS'}
    known = {name:0 for name in (*RULES,'P16_BAD','CENSORED')}
    used = {}
    anchored = []
    for i, row in by_id.items():
        change = audit['objects'].get(i) if audit else None
        if change:
            require(change['object_key']==row['object_key'],'SUMMARY_P16_IDS',
                    'ID дополнительной диагностики не совпал с исходным объектом.')
        effective = dict(row,P16=change['state'],P16_evidence=change['evidence']) if change else row
        if row.get('anchor_in_core') is True:
            anchored.append(effective['P16'])
        used[i] = effective['P16']
        signals = [s for s in R.evidence(effective) if s['feature_id'] in RULES]
        # Availability of a measured margin is independent of the composite P16 verdict.
        qc = effective.get('P16_evidence') or {}
        margin = qc.get('logit_minus_threshold_median')
        known_margin = (effective.get('observed_complete') is True and qc.get('cp_reason') is None
                        and number(margin) and P.is_sha(qc.get('diagnostics_id')))
        next(s for s in signals if s['feature_id']=='LOW_MARGIN')['state'] = (
            'UNKNOWN' if not known_margin else 'TRUE' if margin<0 else 'FALSE')
        decision = R.exclusion(effective,signals,PROFILE_PROTOCOL)
        for name in known:
            known[name] += name not in decision['unknown']
        if decision['reasons']:
            excluded[STRICT][i] = decision['reasons']
        for profile, reasons in ((FILTERS[1],{'P16_BAD'}),(FILTERS[2],{'P16_BAD','CENSORED'})):
            matches = [reason for reason in decision['reasons'] if reason in reasons]
            if matches:
                excluded[profile][i] = matches
    if audit:
        require(set(audit['objects'])==set(by_id),'SUMMARY_P16_ROSTER',
                'Дополнение P16 и исходная опись содержат разные ID.')
    return excluded,dict(known=known,total=len(by_id),
        native=qc_statistics(row['P16'] for row in by_id.values()),effective=qc_statistics(used.values()),
        anchored=scene_state(anchored,profile_resolved=bool(audit or any(
            (r.get('P16_evidence') or {}).get('profile_id') for r in by_id.values()))),
        supplement=dict(id=audit['id'],sha256=audit['sha256'],state=audit['scene_state']) if audit else None)
