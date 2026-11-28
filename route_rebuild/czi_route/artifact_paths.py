"""Destination guards shared by artifact writers, independent of numerics."""
from __future__ import annotations

import json
from pathlib import Path
from .core import RouteError


def protect_destination(path):
    """Do not add files to any immutable release or another grouped run.

    Mutable P12 workspace/exports stays allowed. Its immutable releases carry
    manifest.json; P11 uses report_release.json. This does not rewrite inputs.
    """
    path = Path(path).resolve()
    for ancestor in (path.parent, *path.parent.parents):
        protected = any((ancestor/n).is_file() for n in ('manifest.json', 'report_release.json', 'grouped_import.json','eval_plan.json'))
        plan = ancestor/'plan.json'
        if not protected and plan.is_file() and plan.stat().st_size <= 1024**2:
            try:
                protected = json.loads(plan.read_text()).get('schema') == 'czi-route.grouped-training/1'
            except (OSError, ValueError, AttributeError):
                pass
        if protected:
            raise RouteError('ARTIFACT_DESTINATION_IMMUTABLE',
                'Выберите отдельный каталог: выбранное место находится внутри сохранённого снимка или исследовательского запуска.',
                protected_directory=str(ancestor))
    return path
