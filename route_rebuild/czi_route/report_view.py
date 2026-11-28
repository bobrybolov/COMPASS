"""A truthful display revision for already frozen full-model HTML reports.

Keep the original report and its receipts byte-for-byte. This derived view only
clarifies counts; metrics, weights, selection and workflow are never changed.
"""
from pathlib import Path

from .core import RouteError, atomic_bytes, atomic_json, file_hash, identity


def full_report_view(directory):
    from .full_route import load_flow, read
    root = Path(directory).resolve()
    flow = load_flow(root, file_hash(root / 'plan.json'))
    if flow['phase'] != 'COMPLETE':
        raise RouteError('REPORT_NOT_COMPLETE', 'Полный цикл ещё не завершён.')
    for name in ['report.json', 'report.html']:
        if file_hash(root / name) != flow['report_hashes'][name]:
            raise RouteError('REPORT_CHANGED', 'Изменился исходный отчёт полного запуска.')
    report = read(root / 'report.json')
    metric = report['application']['metrics']
    predicted, positive = metric['predicted_instances'], metric['positive_instances']
    matched = metric['counts']['AP50']['TP']
    if any(type(v) is not int or v < 0 for v in [predicted, positive, matched]):
        raise RouteError('REPORT_COUNTS', 'Некорректные счётчики объектов в отчёте.')
    original = (root / 'report.html').read_text()
    old = f'найдено {predicted} из {positive} объектов.'
    new = f'Предсказанных объектов: {predicted}; эталонных: {positive}; совпадений по порогу AP50: {matched}.'
    if old not in original:
        return root / 'report.html'
    corrected = original.replace(old, new).encode()
    binding = {'schema': 'czi-route.report-display-revision/1',
               'reason': 'PREDICTED_COUNT_IS_NOT_MATCHED_COUNT',
               'source_report_sha256': file_hash(root / 'report.json'),
               'source_html_sha256': file_hash(root / 'report.html'),
               'renderer_sha256': file_hash(Path(__file__)),
               'metrics_unchanged': True, 'scientific_model_C': False}
    key = identity(binding)
    path = root / ('report-display-' + key + '.html')
    if path.exists():
        if path.read_bytes() != corrected:
            raise RouteError('REPORT_CHANGED', 'Изменилось сохранённое представление отчёта.')
    else:
        atomic_bytes(path, corrected)
    atomic_json(path.with_suffix('.json'), dict(binding, file=path.name, sha256=file_hash(path)))
    return path
