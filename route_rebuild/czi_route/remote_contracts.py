"""Versioned remote execution contracts; no implicit target or numerical defaults."""
from __future__ import annotations
import hashlib,json,re,uuid
from pathlib import Path,PurePosixPath

SCHEMA='compass.remote/1'
OPERATIONS=('SUITABILITY_RANK3','FINETUNE_FIXED_50','FINETUNE_ADAPTIVE','APPLY_PROJECT_3D','EXECUTE_UNITS','FINETUNE_XY_FIXED_100','FINETUNE_XY_ADAPTIVE','CHECK_XY_2D')
OPERATIONS+=('CALIBRATE_XY_3D_PROFILE','SELECT_XY_3D_METHOD','ASSEMBLE_XY_3D','EVALUATE_XY_3D','PREDICT_XY_FOR_ASSEMBLY')
OPERATIONS+=('FINETUNE_EXPERIMENT','CHECK_EXPERIMENT','APPLY_EXPERIMENT','CHECK_EXPERIMENT_3D','ASSEMBLE_EXPERIMENT','CHECK_CHANNEL_DENSITY')
PART_BYTES=16*1024**2
SHA=re.compile(r'^[a-f0-9]{64}$')
ID=re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$')

class RemoteError(Exception):
    def __init__(self,code,message,**details):
        super().__init__(message);self.code,self.message,self.details=code,message,details
    def as_dict(self):return dict(code=self.code,message=self.message,details=self.details)

def require(condition,code='REMOTE_CONTRACT',message='Некорректный контракт удалённого задания.',**details):
    if not condition:raise RemoteError(code,message,**details)

def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
def digest(value):return hashlib.sha256(canonical(value)).hexdigest()
def new_id():return str(uuid.uuid4())
def identifier(value):
    require(isinstance(value,str) and ID.fullmatch(value) is not None);return value
def sha256(value):
    require(isinstance(value,str) and SHA.fullmatch(value) is not None);return value
def relative(value):
    require(isinstance(value,str) and 0<len(value)<1024 and '\\' not in value and all(ord(c)>=32 for c in value))
    p=PurePosixPath(value)
    require(not p.is_absolute() and all(x not in ('','..','.') for x in value.split('/')))
    return str(p)
def fields(value,required,optional=()):
    require(isinstance(value,dict) and set(required)<=set(value) and set(value)<=set(required)|set(optional))
    return value

def transfer_manifest(value):
    fields(value,('schema_version','whole_sha256_kind','files'))
    require(value['schema_version']=='transfer-manifest/1' and value['whole_sha256_kind']=='FILE_BYTES_SHA256')
    require(isinstance(value['files'],list) and len(value['files'])==1)
    f=value['files'][0];fields(f,('file_id','relative_name','size_bytes','sha256','parts'))
    identifier(f['file_id']);sha256(f['sha256']);require(relative(f['relative_name'])==f['relative_name'] and '/' not in f['relative_name'])
    require(type(f['size_bytes']) is int and f['size_bytes']>0 and isinstance(f['parts'],list) and 0<len(f['parts'])<=65536)
    size=0
    for index,part in enumerate(f['parts']):
        fields(part,('part_index','size_bytes','sha256'));sha256(part['sha256'])
        require(type(part['part_index']) is int and part['part_index']==index and type(part['size_bytes']) is int and 0<part['size_bytes']<=PART_BYTES)
        size+=part['size_bytes']
    require(size==f['size_bytes']);return value

def job_spec(value):
    fields(value,('command_id','project_id','operation','profile_id','payload_artifact','wall_seconds','environment_kind','expected_revision'),('operation_context','expected_input_sha256'))
    if 'operation_context' in value:
        from .operation_context import OperationContext
        OperationContext.read(value['operation_context'],changing=True)
    for key in ('command_id','project_id','profile_id'):identifier(value[key])
    sha256(value['payload_artifact'])
    if 'expected_input_sha256' in value:
        sha256(value['expected_input_sha256'])
        require(value.get('operation_context',{}).get('binding')=='KNOWN' and value['operation_context'].get('parameters',{}).get('input_snapshot_sha256')==value['expected_input_sha256'],'OPERATION_INPUT_BINDING','Нужен подтверждённый input context новой операции.')
    require(value['operation'] in OPERATIONS and value['environment_kind'] in ('REAL','SYNTHETIC'))
    require(type(value['wall_seconds']) is int and 10<=value['wall_seconds']<=604800)
    require(type(value['expected_revision']) is int and value['expected_revision']>=0)
    return value

def input_bundle(value):
    fields(value,('schema','files','request'))
    require(value['schema']=='compass.remote-inputs/1' and isinstance(value['files'],dict) and isinstance(value['request'],dict))
    require(len(value['files'])<=10000)
    for name,h in value['files'].items():relative(name);sha256(h)
    return value

def read_json(path):return json.loads(Path(path).read_text())

def make_manifest(path,part_size=PART_BYTES):
    path=Path(path);require(path.is_file() and not path.is_symlink() and 0<part_size<=PART_BYTES)
    parts=[];whole=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(part_size),b''):
            whole.update(block);parts.append(dict(part_index=len(parts),size_bytes=len(block),sha256=hashlib.sha256(block).hexdigest()))
    return transfer_manifest(dict(schema_version='transfer-manifest/1',whole_sha256_kind='FILE_BYTES_SHA256',files=[dict(
        file_id=whole.hexdigest(),relative_name=path.name,size_bytes=path.stat().st_size,sha256=whole.hexdigest(),parts=parts)]))
