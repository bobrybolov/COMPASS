"""Read-only environment and declared-resource facts; no model construction."""
import json,os,subprocess
from pathlib import Path
from .core import MODEL_SHA256
from .remote_contracts import require

def memory():
    path=Path('/proc/meminfo')
    if not path.is_file():return dict(available=None,swap_free=None)
    values={row.split(':')[0]:int(row.split()[1])*1024 for row in path.read_text().splitlines() if len(row.split())>=2}
    return dict(available=values.get('MemAvailable'),swap_free=values.get('SwapFree'))

def probe_cpu(python,checkpoint):
    from .server.qualification import code_identity
    source=Path(__file__).resolve().parent.parent
    code="import sys,json;sys.path.insert(0,sys.argv[1]);from czi_route.full_cellpose import runtime_check;from czi_route.core import file_hash,MODEL_SHA256;assert file_hash(__import__('pathlib').Path(sys.argv[2]))==MODEL_SHA256;print(json.dumps(runtime_check()))"
    run=subprocess.run([str(python),'-B','-c',code,str(source),str(checkpoint)],env=dict(os.environ,PYTHONNOUSERSITE='1',OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='2'),capture_output=True,text=True,timeout=60)
    require(run.returncode==0,'XY_CPU_ENVIRONMENT','Среда не прошла проверку закреплённого Cellpose.',reason=run.stderr[-2000:])
    return dict(runtime=json.loads(run.stdout),python=str(Path(python).resolve()),checkpoint=str(Path(checkpoint).resolve()),base_sha256=MODEL_SHA256,source_hash=code_identity(),memory=memory(),full_model_executed=False)

def probe_matches(value,python,checkpoint):
    if not value:return False
    from .server.qualification import code_identity
    return value['python']==str(Path(python).resolve()) and value['checkpoint']==str(Path(checkpoint).resolve()) and value['source_hash']==code_identity()

def human_bytes(value):return 'не измерено' if value is None else f'{value/1024**3:.1f} ГиБ'
