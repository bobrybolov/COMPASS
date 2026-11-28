"""Hash-pinned P07/P08 0.4; older P08 remains an immutable separate mode."""
from __future__ import annotations

import json
from pathlib import Path

from .core import RouteError, file_hash, identity


def protocols():
    root = Path(__file__).with_name('spec')
    manifest = json.loads((root / 'REAL_TRAIN_SOURCE_MANIFEST.json').read_text())
    result = {}
    for key, row in manifest['protocols'].items():
        path = (root / row['path']).resolve()
        if not path.is_relative_to(root.resolve()) or file_hash(path) != row['sha256']:
            raise RouteError('REAL_TRAIN_PROTOCOL_CHANGED', 'Изменился закреплённый P07/P08 0.4.')
        value = json.loads(path.read_text())
        if value['revision'] != '0.4':
            raise RouteError('REAL_TRAIN_PROTOCOL_VERSION', 'Нужна явная редакция P07/P08 0.4.')
        result[key] = value
    return result


def protocol_identity():
    return identity(protocols())


def checkpoint_due(update, recipe):
    """Use the run's frozen checkpoint cadence, independent of resume offset."""
    training = recipe['training']
    runtime = recipe['runtime']
    if type(update) is not int or not 1 <= update <= training['updates_per_target']:
        return False
    return bool((runtime['first_update_checkpoint'] and update == 1)
                or update % runtime['checkpoint_every_updates'] == 0
                or update == training['updates_per_target'])
