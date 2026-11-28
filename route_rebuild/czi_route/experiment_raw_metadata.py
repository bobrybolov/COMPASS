"""Scoped CZI settings for M05b. No inferred detector limit or intensity conversion."""
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import importlib.metadata
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from .analysis_contracts import TARGETS, identity, require, sealed
from .core import check_cancel, file_hash
from .czi import source_identity, strip_namespaces

PARSER = 'COMPASS_CZI_ACQUISITION/1'
HEADER = 'compass.raw-czi-header/1'
JOURNAL = 'compass.raw-acquisition-journal/1'
RAW_TRANSFORM = 'CZI_NATIVE_STORED_ADU/1'

# Canonical dimensions. "native" is a recorded instrument setting, not ADU.
UNITS = {
    'um': ('length', '1'), 'nm': ('length', '.001'), 'mm': ('length', '1000'),
    'm': ('length', '1000000'), 's': ('time', '1'), 'ms': ('time', '.001'),
    'us': ('time', '.000001'), 'ns': ('time', '.000000001'), 'mW': ('power', '1'),
    'uW': ('power', '.001'), 'W': ('power', '1000'), 'fraction': ('ratio', '1'),
    '%': ('ratio', '.01'), '1': ('number', '1'), 'native': ('native', '1'),
    'ADU': ('adu', '1'), 'bit': ('bits', '1'), 'Airy': ('airy', '1'),
    'degree': ('angle', '1'), 'V': ('voltage', '1'), 'mV': ('voltage', '.001'),
}

TEXT_FIELDS = (
    'instrument', 'acquisition_mode', 'detector', 'detector_mode', 'filter', 'detection_band',
    'objective', 'immersion', 'average_mode', 'average_method', 'scan_direction',
    'binning', 'laser_id', 'raw_transform', 'processing', 'software',
    'acquisition_id', 'section_id', 'session_id', 'stain_batch', 'series_id', 'stage_frame', 'target_identity',
)
NUMERIC = {
    'gain': '1', 'offset': 'native', 'detector_voltage': 'native', 'storage_bits': 'bit',
    'saturation_limit': 'ADU', 'objective_na': '1', 'magnification': '1',
    'refractive_index': '1', 'pinhole_airy': 'Airy', 'pinhole_native': 'native',
    'wavelength': 'nm', 'laser_power': 'mW', 'laser_transmission': 'fraction',
    'laser_attenuation': 'fraction', 'emission': 'nm', 'excitation': 'nm',
    'dwell': 's', 'exposure': 's', 'averaging': '1', 'zoom_x': '1', 'zoom_y': '1',
    'stage_x': 'um', 'stage_y': 'um', 'stage_z': 'um', 'stage_z_direction': '1', 'stage_rotation': 'degree',
    'optical_section': 'um',
}
TIMES = ('time_start', 'time_end')
FIELDS = (*TEXT_FIELDS, *NUMERIC, *TIMES)
IDENTITY_FIELDS = {'acquisition_id', 'section_id', 'session_id', 'stain_batch', 'series_id',
                   'stage_frame', 'stage_x', 'stage_y', 'stage_z', 'stage_z_direction',
                   'stage_rotation', 'target_identity', *TIMES}
CHANNEL_XML = {
    'acquisition_mode': ('AcquisitionMode', None),
    'detector': ('DetectorSettings/Detector/@Id', None),
    'detector_mode': ('DetectorSettings/AcquisitionMode', None),
    'gain': ('DetectorSettings/DigitalGain', '1'),
    'offset': ('DetectorSettings/Offset', 'native'),
    'detector_voltage': ('DetectorSettings/Voltage', 'native'),
    'storage_bits': ('ComponentBitCount', 'bit'),
    'saturation_limit': ('DetectorSettings/SaturationLimitADU', 'ADU'),
    'processing': ('DetectorSettings/Processing', None),
    'filter': ('FilterSetRef/@Id', None),
    'pinhole_airy': ('PinholeSizeAiry', 'Airy'),
    'pinhole_native': ('PinholeSize', 'native'),
    'dwell': ('LaserScanInfo/PixelTime', 's'),
    'exposure': ('ExposureTime', None),
    'averaging': ('LaserScanInfo/Averaging', '1'),
    'average_mode': ('LaserScanInfo/AveragingMode', None),
    'average_method': ('LaserScanInfo/AveragingMethod', None),
    'scan_direction': ('LaserScanInfo/ScanDirection', None),
    'zoom_x': ('LaserScanInfo/ZoomX', '1'),
    'zoom_y': ('LaserScanInfo/ZoomY', '1'),
    'binning': ('DetectorSettings/Binning', None),
    'emission': ('EmissionWavelength', 'nm'),
    'excitation': ('ExcitationWavelength', 'nm'),
}
LASER_XML = {
    'laser_id': ('LightSource/@Id', None), 'wavelength': ('Wavelength', 'nm'),
    'laser_transmission': ('Transmission', 'fraction'), 'laser_attenuation': ('Attenuation', 'fraction'),
    'laser_power': ('Power', None),
}
SCANNER = ('pinhole_airy', 'dwell', 'averaging', 'average_mode', 'average_method',
           'scan_direction', 'zoom_x', 'zoom_y', 'detector_voltage')
BASE_REQUIRED = ('instrument', 'acquisition_mode', 'detector', 'detector_mode', 'filter',
                 'storage_bits', 'saturation_limit', 'objective', 'objective_na', 'magnification',
                 'immersion', 'gain', 'offset', 'binning', 'wavelength', 'laser_power',
                 'raw_transform', 'processing')


def utc(value):
    match = re.fullmatch(r'(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d)(?:[.,](\d{1,9}))?(Z|[+-]\d\d:\d\d)',
                         value.strip()) if isinstance(value,str) else None
    if not match:
        return None
    try:
        stamp = datetime.fromisoformat(match[1]+match[3].replace('Z','+00:00'))
        return stamp.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')+'.'+(match[2] or '').ljust(9,'0')+'Z'
    except (ValueError, OverflowError):
        return None


def normal(key, value, unit=None):
    """Convert only explicitly specified units and preserve exact canonical decimals."""
    if key in TIMES:
        return utc(value)
    if key in TEXT_FIELDS:
        if not isinstance(value, str):
            return None
        name = value.strip()
        return name if name and (key != 'target_identity' or name in TARGETS) else None
    target = NUMERIC[key]
    if not isinstance(unit, str):
        return None
    source = UNITS.get(unit.strip().replace('µ', 'u').replace('μ', 'u'))
    if not source or source[0] != UNITS[target][0] or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
        if not number.is_finite() or abs(number.adjusted()) > 20:
            return None
        # Basic domains, independent of an instrument-specific admissible range.
        if key in ('storage_bits', 'saturation_limit', 'averaging') and (number <= 0 or number != number.to_integral_value()):
            return None
        result = number * Decimal(source[1]) / Decimal(UNITS[target][1])
        if key in ('laser_transmission', 'laser_attenuation') and not 0 <= result <= 1:
            return None
        if key == 'stage_z_direction' and result not in (-1, 1):
            return None
        if key in ('laser_transmission', 'laser_attenuation'):
            # ZEN encodes these settings as binary floating point. Retain the
            # original token, without using its round-off as a new setting.
            result = Decimal(format(result, '.12g'))
        if key in ('dwell', 'exposure', 'laser_power', 'wavelength', 'objective_na', 'magnification',
                   'pinhole_airy', 'zoom_x', 'zoom_y', 'optical_section') and result <= 0:
            return None
        return format(result.normalize(), 'f') if result else '0'
    except (InvalidOperation, ValueError):
        return None


def evidence(key, value, unit, path, source, *, authority='CZI', resolution=None):
    return dict(value=value, unit=unit, canonical=normal(key, value, unit) if value is not None else None,
                path=path, source=source, authority=authority, resolution=resolution, parser=PARSER)


def _xml(root, field, path, unit, prefix, sha):
    """Read only the scoped element(s) and retain their original attribute/units."""
    attribute = None
    if '/@' in path:
        path, attribute = path.rsplit('/@', 1)
    nodes = root.findall(path) if path else [root]
    for node in nodes:
        value = node.get(attribute) if attribute else node.text
        if value is None and len(node) and not attribute:
            value = ET.tostring(node, encoding='unicode').strip()
        if value is None:
            continue
        given = node.get('Unit') or node.get('unit') or unit
        yield evidence(field, value, given, prefix+'/'+path+('/@'+attribute if attribute else ''), sha)


def _settings(root, paths, prefix, sha):
    return {key: list(_xml(root, key, path, unit, prefix, sha)) for key, (path, unit) in paths.items()}


def _consensus(key, records, *, applicable=True):
    applicable_records = ([r for r in records if not r.get('default')] if
                          any(r.get('scope') == 'COMPLETE_SUBBLOCK' for r in records) else records)
    valid = [r['canonical'] for r in applicable_records if r['canonical'] is not None]
    unique = sorted(set(valid))
    overrides = {r['canonical'] for r in applicable_records
                 if r.get('resolution') == 'OVERRIDE' and r['canonical'] is not None}
    if len(overrides) == 1:
        state, value = 'RESOLVED_WITH_EVIDENCE', next(iter(overrides))
    elif len(overrides) > 1 or len(unique) > 1:
        state, value = 'CONFLICT', None
    elif any(r.get('scope')=='PARTIAL_SUBBLOCK' and r['canonical'] is None for r in applicable_records):
        state, value = 'UNKNOWN', None
    elif len(unique) == 1:
        state, value = 'RECORDED', unique[0]
    elif not applicable:
        state, value = 'NOT_APPLICABLE', None
    else:
        state, value = 'UNKNOWN', None
    return dict(state=state, value=value, unit=NUMERIC.get(key), evidence=records)


def acquisition_fingerprint(family,settings):
    described = {key: row['value'] for key, row in settings.items()
                 if key not in IDENTITY_FIELDS and row['value'] is not None}
    return identity(dict(parser=PARSER, family=family, settings=described))


def resolve_settings(original, supplemental):
    available = {key:[dict(r,canonical=normal(key,r['value'],r['unit']))
                      for r in (*original.get(key,()),*supplemental.get(key,()))] for key in FIELDS}
    mode = _consensus('acquisition_mode', available['acquisition_mode'])['value']
    if mode in ('LaserScanningConfocalMicroscopy', 'PointScanning', 'SCANNING'):
        family, specific, unused = 'SCANNING', SCANNER, {'exposure'}
    elif mode in ('Camera', 'WideField', 'WideFieldMicroscopy', 'CAMERA'):
        family, specific, unused = 'CAMERA', ('exposure',), set(SCANNER)
    else:
        family, specific, unused = 'UNKNOWN', (), set()
    settings = {key: _consensus(key, rows, applicable=key not in unused) for key, rows in available.items()}
    required = BASE_REQUIRED+specific
    missing = [key for key in required if settings[key]['value'] is None and
               not (key == 'filter' and settings['detection_band']['value'] is not None)]
    conflicts = [key for key, row in settings.items() if row['state'] == 'CONFLICT']
    # Acquisition modes may be inspected even if mandatory evidence is absent.
    mode_key = acquisition_fingerprint(family,settings)
    qualified_key = mode_key if family != 'UNKNOWN' and not missing and not (set(conflicts)-IDENTITY_FIELDS) else None
    return dict(settings=settings, family=family, mode_key=mode_key, configuration_key=qualified_key,
                missing=missing, conflicts=conflicts)


def header(path, *, expected=None, cancel=None):
    """Snapshot one requested CZI header and subblock tags, verified by full file SHA."""
    from aicspylibczi import CziFile

    require(importlib.metadata.version('aicspylibczi') == '3.3.1', 'RAW_READER_VERSION',
            'Нужен закреплённый читатель CZI 3.3.1.')
    path = Path(path).expanduser().resolve(strict=True)
    require(path.is_file() and path.suffix.casefold() == '.czi' and not path.name.startswith('._'),
            'RAW_SOURCE_FILE', 'Выберите исходный CZI.')
    before = source_identity(path)
    digest = file_hash(path, cancel)
    require(expected is None or expected == digest, 'RAW_SOURCE_SHA', 'Контрольная сумма CZI отличается.')
    check_cancel(cancel)
    reader = CziFile(str(path))
    root = strip_namespaces(reader.meta)
    metadata_sha = hashlib.sha256(ET.tostring(root, encoding='utf-8')).hexdigest()
    dims = [{k: list(v) for k, v in item.items()} for item in reader.get_dims_shape()]
    blocks = []
    for selectors, raw in reader.read_subblock_metadata(unified_xml=False):
        check_cancel(cancel)
        tags = strip_namespaces(ET.fromstring(raw)).find('./Tags')
        blocks.append([dict((k, int(v)) for k, v in selectors.items()),
                       {node.tag: node.text for node in tags} if tags is not None else {}])
    snapshot = project_header(root, dims, reader.pixel_type, bool(reader.is_mosaic()), blocks, digest, metadata_sha)
    require(before == source_identity(path), 'RAW_SOURCE_CHANGED', 'CZI изменился во время чтения.')
    return sealed(dict(snapshot, path=str(path), bytes=before['size_bytes'], stat=before))


def _experiment_setting(image, instrument, sha):
    base = '/ImageDocument/Metadata/Information'
    settings = defaultdict(list)
    objective = image.find('ObjectiveSettings/ObjectiveRef')
    if objective is not None and instrument is not None:
        matches = [n for n in instrument.findall('Objectives/Objective') if n.get('Id') == objective.get('Id')]
        for node in matches:
            prefix = base+'/Instrument/Objectives/Objective[@Id="'+str(node.get('Id'))+'"]'
            fields = {'objective': ('/@Name', None), 'objective_na': ('LensNA', '1'),
                      'magnification': ('NominalMagnification', '1'), 'immersion': ('Immersion', None),
                      'refractive_index': ('ImmersionRefractiveIndex', '1')}
            for key, (path, unit) in fields.items():
                settings[key].extend(_xml(node, key, path, unit, prefix, sha))
    microscope = image.find('MicroscopeRef')
    if microscope is not None and instrument is not None:
        for node in instrument.findall('Microscopes/Microscope'):
            if node.get('Id') == microscope.get('Id'):
                prefix = base+'/Instrument/Microscopes/Microscope[@Id="'+str(node.get('Id'))+'"]'
                settings['instrument'].extend(_xml(node,'instrument','SerialNumber',None,prefix,sha))
    return dict(settings)


def project_header(root, dims, pixel_type, mosaic, blocks, sha, metadata_sha):
    info = root.find('./Metadata/Information')
    require(info is not None, 'RAW_HEADER_XML', 'В CZI отсутствует раздел Information.')
    image = info.find('Image')
    require(image is not None, 'RAW_HEADER_XML', 'В CZI отсутствует описание изображения.')
    prefix = '/ImageDocument/Metadata/Information/Image'
    common = _experiment_setting(image, info.find('Instrument'), sha)
    common['software'] = list(_xml(info, 'software', 'Application/Version', None, prefix.removesuffix('/Image'), sha))
    common['session_id'] = list(_xml(image, 'session_id', 'Session/@SessionId', None, prefix, sha))
    common['raw_transform'] = [evidence('raw_transform', RAW_TRANSFORM, None, 'CZI binary stored samples', sha)]
    channels = {}
    for n in image.findall('Dimensions/Channels/Channel'):
        cid = n.get('Id', '')
        if cid.startswith('Channel:') and cid[8:].isdigit():
            key = cid[8:]
            require(key not in channels, 'RAW_CHANNEL_HEADER', 'Повторяется физический индекс канала CZI.')
            base = prefix+'/Dimensions/Channels/Channel[@Id="'+cid+'"]'
            data = _settings(n, CHANNEL_XML, base, sha)
            for i, laser in enumerate(n.findall('LightSourcesSettings/LightSourceSettings'), 1):
                paths = _settings(laser, LASER_XML, base+f'/LightSourcesSettings/LightSourceSettings[{i}]', sha)
                for field, rows in paths.items():
                    data.setdefault(field, []).extend(rows)
            data.update(_settings(n, {'detection_band': ('DetectionWavelength/Ranges', None)}, base, sha))
            labels=' '.join(i for i in (n.get('Name'),n.findtext('Fluor')) if i).casefold()
            matches=[target for marker,target in zip(('488','647','dapi'),TARGETS) if marker in labels]
            channels[key] = dict(elements=data, label=n.get('Name'), fluor=n.findtext('Fluor'),
                                 target=matches[0] if len(matches)==1 else None)
    spacing = []
    for axis in 'XYZ':
        node = root.find(f"./Metadata/Scaling/Items/Distance[@Id='{axis}']/Value")
        spacing.append(float(number) if node is not None and (number := normal('stage_x', node.text, 'm')) and float(number)>0 else None)
    scenes = {}
    for node in image.findall('Dimensions/S/Scenes/Scene'):
        key = node.get('Index')
        if key is not None:
            base = prefix+f'/Dimensions/S/Scenes/Scene[@Index="{key}"]'
            scenes[key] = dict(name=node.get('Name'), center_native=node.findtext('CenterPosition'),
                               elements=_settings(node, {'acquisition_id':('RegionId',None)},base,sha))
    block_index = defaultdict(list)
    for coordinates, tags in blocks:
        key = str(coordinates.get('S',0))
        block_index[key].append([coordinates, {x:tags[x] for x in (
            'AcquisitionTime', 'StageXPosition', 'StageYPosition', 'FocusPosition',
            'RoiCenterOffsetX', 'RoiCenterOffsetY', 'RoiRotation', 'DetectorMode',
            'DigitalGain', 'DetectorOffset', 'ExposureTime', 'PixelTime'
        ) if tags.get(x) is not None}])
    return dict(schema=HEADER, source_sha256=sha, metadata_sha256=metadata_sha, parser=PARSER,
                pixel_type=pixel_type, mosaic=mosaic, dimensions=dims, spacing_xyz_um=spacing,
                common=common, channels=channels, scenes=scenes, blocks=dict(block_index))


def axes(header_value, selectors, index):
    matches = []
    for dim in header_value['dimensions']:
        lookup = dict(selectors, C=index)
        if any(axis not in dim or not dim[axis][0] <= value < dim[axis][1] for axis, value in lookup.items()):
            continue
        extra = set(dim)-{'X','Y','Z','C'}-set(selectors)
        if any(dim[k][1]-dim[k][0]!=1 for k in extra):
            continue
        fixed = dict(selectors, **{k:dim[k][0] for k in extra})
        matches.append((dim, fixed))
    return matches[0] if len(matches)==1 else (None, None)


def channel_header(value, selectors, index, source_z):
    dim, fixed = axes(value, selectors, index)
    if dim is None:
        return None
    info = value['channels'].get(str(index))
    if info and 'target' not in info:
        labels=' '.join(i for i in (info.get('label'),info.get('fluor')) if i).casefold()
        matches=[target for marker,target in zip(('488','647','dapi'),TARGETS) if marker in labels]
        info=dict(info,target=matches[0] if len(matches)==1 else None)
    scene = value['scenes'].get(str(fixed.get('S',0)), {})
    sha = value['source_sha256']
    elements = defaultdict(list)
    for container in (value['common'], scene.get('elements', {}), (info or {}).get('elements', {})):
        for field, observations in container.items():
            elements[field].extend(observations)
    # Older captures stored the emission band under the filter name.
    legacy = [r for r in elements['filter'] if r['path'].endswith('/DetectionWavelength/Ranges')]
    if legacy:
        elements['filter'] = [r for r in elements['filter'] if r not in legacy]
        elements['detection_band'].extend(legacy)
    if info and info.get('target'):
        elements['target_identity'].append(evidence('target_identity',info['target'],None,
            f'/Image/Dimensions/Channels/Channel[@Id="Channel:{index}"]/@Name and Fluor',sha))
    planes = defaultdict(list)
    for address, tags in value['blocks'].get(str(fixed.get('S',0)), []):
        if address.get('C',0)==index and all(address.get(k,0)==v for k,v in fixed.items()):
            z = address.get('Z',0)
            planes[z].append(tags)
    acquired = list(range(*dim.get('Z',[0,1])))
    requested = source_z or acquired
    for field, tag, unit in (('detector_mode','DetectorMode',None),('gain','DigitalGain','1'),
                             ('offset','DetectorOffset','native'),('dwell','PixelTime','s'),
                             ('exposure','ExposureTime',None)):
        observed=defaultdict(list)
        complete = True
        for z in requested:
            values=[g[tag] for g in planes.get(z, []) if tag in g]
            complete = complete and len(planes.get(z, [])) == 1 and len(values) == 1 and normal(field,values[0],unit) is not None
            for v in values:
                observed[v].append(z)
        if observed:
            if complete:
                elements[field] = [dict(r, default=True) for r in elements[field]]
            src=f'/METADATA/Tags/{tag}'
            elements[field].extend(dict(evidence(field,v,unit,src+' [Z='+','.join(map(str,z))+']',sha),
                                        scope='COMPLETE_SUBBLOCK' if complete else 'PARTIAL_SUBBLOCK')
                                   for v,z in sorted(observed.items()))
    sample = [planes[z][0] for z in requested if len(planes.get(z, []))==1]
    observed_times = [(z,t['AcquisitionTime']) for z in requested for t in planes.get(z,[]) if t.get('AcquisitionTime')]
    times = [(stamp,z,raw) for z,raw in observed_times if (stamp:=utc(raw))]
    # Partial timing is useful, but only explicit logged/stage bindings can prove recurrence.
    if times:
        for label, (_, z, stamp) in (('time_start',min(times)),('time_end',max(times))):
            elements[label].append(evidence(label,stamp,None,f'/METADATA/Tags/AcquisitionTime [Z={z}]',sha))
    for z,raw in observed_times:
        if not utc(raw):
            elements['time_start'].append(evidence('time_start',raw,None,f'/METADATA/Tags/AcquisitionTime [Z={z}]',sha))
    positions = [{k:t[k] for k in ('StageXPosition','StageYPosition','FocusPosition','RoiRotation',
                                  'RoiCenterOffsetX','RoiCenterOffsetY') if k in t} for t in sample]
    position_groups = {key: sorted({t[key] for t in positions if key in t}) for key in
                       ('StageXPosition','StageYPosition','RoiRotation','RoiCenterOffsetX','RoiCenterOffsetY')}
    return dict(elements=dict(elements), axes=fixed, native_z=acquired, raw_positions=position_groups,
                focus=[t.get('FocusPosition') for t in sample], positions_grid_verified=len(sample)==len(requested),
                time_complete=len(sample)==len(times)==len(requested),
                coverage_by_z={str(z):len(planes.get(z,[])) for z in requested},
                shape_yx=[dim[k][1]-dim[k][0] for k in 'YX'], name=scene.get('name'),
                center_native=scene.get('center_native'), metadata_sha256=value['metadata_sha256'],
                pixel_type=value['pixel_type'], spacing_xyz_um=value['spacing_xyz_um'], mosaic=value['mosaic'],
                header_channel={k:info.get(k) for k in ('label','fluor','target')} if info else None)


def read_journal(path):
    """Explicit journal entries, with file and per-record provenance."""
    from .analysis_contracts import read

    path = Path(path).resolve()
    require(path.is_file() and path.stat().st_size <= 2*1024**2, 'RAW_JOURNAL_SIZE', 'Недоступен журнал или превышен лимит 2 МиБ.')
    digest = file_hash(path)
    value = read(path)
    require(isinstance(value,dict) and value.get('schema') == JOURNAL and isinstance(value.get('entries'),list)
            and file_hash(path)==digest, 'RAW_JOURNAL_SCHEMA',
            'Файл журнала изменился или имеет неподдерживаемый формат.')
    rows = []
    for i, row in enumerate(value.get('entries', []), 1):
        require(isinstance(row,dict),'RAW_JOURNAL_ENTRY',f'Некорректная запись журнала {i}.')
        scope, key = row.get('scope'), row.get('setting')
        allowed = {'PROJECT':'project_id', 'FILE':'file_sha256', 'FIELD':'field_id', 'CHANNEL':'field_id',
                   'SESSION':'session_id', 'SECTION':'section_id'}
        require(scope in allowed and isinstance(row.get('project_id'),str) and row['project_id']
                and isinstance(row.get(allowed[scope]),str) and row[allowed[scope]] and key in FIELDS
                and isinstance(row.get('reference'),str) and row['reference'].strip(),
                'RAW_JOURNAL_ENTRY', f'Запись журнала {i} требует область, настройку и адрес доказательства.')
        require(scope!='CHANNEL' or row.get('target') in TARGETS, 'RAW_JOURNAL_ENTRY', 'Укажите канал записи.')
        require(scope=='CHANNEL' or 'target' not in row, 'RAW_JOURNAL_ENTRY',
                'Поканальная запись требует области CHANNEL.')
        direct = {'session_id': ('FILE','FIELD','CHANNEL'), 'section_id': ('FILE','FIELD','CHANNEL'),
                  'acquisition_id': ('FIELD','CHANNEL'), 'target_identity': ('CHANNEL',),
                  **{k: ('FIELD','CHANNEL') for k in (*TIMES,'stage_x','stage_y','stage_z','stage_rotation')}}
        require(key not in direct or scope in direct[key],
                'RAW_JOURNAL_ENTRY','Выберите область, соответствующую уровню доказательства.')
        resolution = row.get('resolution')
        require(resolution in (None,'OVERRIDE') and (resolution is None or
                (scope=='CHANNEL' and isinstance(row.get('reason'),str) and row['reason'].strip())),
                'RAW_JOURNAL_OVERRIDE','Переопределение требует конкретный канал, причину и ссылку.')
        item = evidence(key,row.get('value'),row.get('unit'),
                        f'{path.name} · запись {i} · {row["reference"]}',digest,
                        authority='JOURNAL',resolution=resolution)
        require(item['canonical'] is not None,'RAW_JOURNAL_VALUE',f'Недопустимо значение записи {i}.')
        rows.append(dict(scope=scope, project_id=row['project_id'], anchor=row[allowed[scope]],
                         target=row.get('target'), setting=key, evidence=dict(item, reason=row.get('reason'))))
    return dict(sha256=digest, name=path.name, rows=rows)


def journal_index(journals):
    result=defaultdict(list)
    for j in journals:
        for r in j['rows']:
            result[r['project_id'],r['scope'],r['anchor']].append(r)
    return result


def journal_settings(row, czi, index):
    result = defaultdict(list)
    pid=row['project_id']
    anchor = {'PROJECT':row['project_id'], 'FILE':row.get('source_sha256'),
              'FIELD':row['field_id'], 'CHANNEL':row['field_id']}
    for scope,key in anchor.items():
        for item in index.get((pid,scope,key),()):
            if item['target'] in (None,row['target']):
                result[item['setting']].append(item['evidence'])
    for scope, field in (('SESSION','session_id'),('SECTION','section_id')):
        selected = _consensus(field,list(czi.get(field,[]))+result[field])['value']
        for item in index.get((pid,scope,selected),()):
            result[item['setting']].append(item['evidence'])
    return dict(result)
