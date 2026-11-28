"""Small durable control records; no scientific imports on the GUI thread."""
import time
from pathlib import Path

from .analysis_contracts import atomic_json, read, require


def control(root, intent, *, extend_seconds=None):
    root = Path(root)
    require(intent in ('RUN', 'PAUSE', 'CANCEL'), 'SPATIAL_CONTROL', 'Неверное действие.')
    previous = read(root/'control.json')
    require(previous['intent'] != 'CANCEL' or intent == 'CANCEL', 'SPATIAL_CANCELLED',
            'Отменённый запуск не возобновляется.')
    if extend_seconds is not None:
        require(intent == 'RUN' and type(extend_seconds) is int and 0 < extend_seconds <= 604800,
                'SPATIAL_BUDGET', 'Неверное продление.')
        budget = read(root/'budget.json'); budget['seconds'] += extend_seconds
        budget['deadline_utc'] = max(time.time(), budget['deadline_utc'])+extend_seconds
        atomic_json(root/'budget.json', budget)
    atomic_json(root/'control.json', dict(intent=intent))
