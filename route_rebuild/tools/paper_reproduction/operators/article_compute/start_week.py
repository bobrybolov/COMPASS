from study_inputs import study_value
import json
from pathlib import Path
INTAKE=Path(study_value('start_week.l3c12'))


def read(path):
    return json.loads(path.read_bytes())

def need(condition, message):
    if not condition:
        raise RuntimeError(message)
