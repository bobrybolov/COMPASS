"""Authenticated loopback-only control plane. Heavy work never runs in HTTP tasks."""
from __future__ import annotations
from contextlib import asynccontextmanager
import hmac,json,os,secrets
from pathlib import Path
from fastapi import FastAPI,Request
from fastapi.responses import JSONResponse,StreamingResponse
from starlette.concurrency import run_in_threadpool
from ..remote_contracts import SCHEMA,PART_BYTES,RemoteError,fields,read_json,require
from .store import Store
from .scheduler import Scheduler

def create_app(root,*,token=None,test_fixtures=False,pairing_port=None):
    from .storage import workspace_storage
    root=Path(root).resolve();storage=workspace_storage(root,require_disk=not test_fixtures)
    root.mkdir(parents=True,exist_ok=True)
    token_file=root/'access.token'
    if token is None:
        if not token_file.exists():
            fd=os.open(token_file,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
            with os.fdopen(fd,'w') as f:f.write(secrets.token_urlsafe(40))
        token=token_file.read_text().strip()
    require(isinstance(token,str) and len(token)>=24,'SERVER_TOKEN','Нужен защищённый access token.')
    @asynccontextmanager
    async def lifespan(app):
        store=Store(root,test_fixtures=test_fixtures);scheduler=Scheduler(store)
        from .qualification import code_identity
        store.source_hash=code_identity()
        app.state.store=store;app.state.scheduler=scheduler;scheduler.start()
        try:
            if pairing_port is not None and token_file.is_file():
                from .pairing import publish
                publish(root,store.identity,pairing_port)
            yield
        finally:scheduler.close();store.close()
    app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
    @app.middleware('http')
    async def authentication(request,call_next):
        supplied=request.headers.get('authorization','').removeprefix('Bearer ')
        if not hmac.compare_digest(supplied,token):return JSONResponse(dict(error=dict(code='AUTH_REQUIRED',message='Нет доступа к серверу.')),status_code=401)
        if request.url.path!='/v1/identity':
            s=app.state.store
            bindings=[('x-compass-server-id',s.identity['server_id'],'SERVER_IDENTITY_CHANGED'),('x-compass-workspace-id',s.identity['workspace_id'],'WORKSPACE_CHANGED'),('x-compass-source-hash',s.source_hash,'SOURCE_BUILD_MISMATCH')]
            if request.method in ('POST','PUT'):bindings.append(('x-compass-service-instance',s.instance,'SERVER_INSTANCE_CHANGED'))
            for name,expected,code in bindings:
                supplied=request.headers.get(name)
                if (request.method in ('POST','PUT') or supplied is not None) and supplied!=expected:
                    return JSONResponse(dict(error=dict(code=code,message='Изменилась привязка сервера. Проверьте соединение и исходную команду.')),status_code=409)
        try:length=int(request.headers.get('content-length','0'))
        except ValueError:length=PART_BYTES+1
        if length>PART_BYTES:return JSONResponse(dict(error=dict(code='REQUEST_TOO_LARGE',message='Запрос слишком велик.')),status_code=413)
        return await call_next(request)
    @app.exception_handler(RemoteError)
    async def remote_error(request,error):return JSONResponse(dict(error=error.as_dict()),status_code=409)
    async def body(request):
        raw=await bounded_body(request)
        def nonfinite(value):raise ValueError('nonfinite JSON')
        try:return json.loads(raw,parse_constant=nonfinite)
        except (ValueError,UnicodeError):raise RemoteError('INVALID_JSON','Некорректный JSON.')
    async def bounded_body(request):
        raw=bytearray()
        async for chunk in request.stream():
            require(len(raw)+len(chunk)<=PART_BYTES,'REQUEST_TOO_LARGE','Запрос слишком велик.');raw.extend(chunk)
        return bytes(raw)
    def store():return app.state.store
    @app.get('/v1/identity')
    def identity():
        s=store()
        from .qualification import code_identity
        from .. import __version__
        return dict(schema=SCHEMA,**s.identity,service_instance_id=s.instance,boot_id=s.boot,application_build=__version__,source_hash=s.source_hash,
                    capabilities=['SUITABILITY_RANK3','COMPACT_LOG_NOMINATIONS_V1','FINETUNE_FIXED_50','TRANSFER_PARTS','DURABLE_JOBS','EXPERIMENT_LEARNING_V1','EXPERIMENT_LEARNING_V2','EXPERIMENT_APPLICATION_V2','APPLICATION_CAPACITY_V1','PROJECT_METADATA_V1','ARTIFACT_REFS_V1','XY_VOLUME_PIPELINE_V1','CPU_SLOT_LEASES_V1']+__import__('czi_route.batch_contracts',fromlist=['CAPABILITIES']).CAPABILITIES,test_server=s.test_fixtures,
                    profiles=s.public_profiles(),single_writer=True,storage=storage)
    @app.get('/v1/application-capacity')
    def application_capacity():
        from .resources import application_capacity as capacity
        return capacity(store(),root)
    @app.post('/v1/projects')
    async def import_project(request:Request):return await run_in_threadpool(store().import_project,await body(request))
    @app.get('/v1/projects')
    def projects():
        with store().db() as c:ids=[r[0] for r in c.execute('SELECT id FROM projects ORDER BY id')]
        return [store().project(i) for i in ids]
    @app.get('/v1/commands/{id_}')
    def command(id_:str):
        from ..remote_contracts import identifier
        identifier(id_)
        with store().db() as c:row=c.execute('SELECT response FROM commands WHERE id=?',(id_,)).fetchone()
        return dict(found=row is not None,response=json.loads(row[0]) if row else None)
    @app.get('/v1/projects/{project}')
    def project(project:str):return store().project(project)
    @app.get('/v2/projects/{project}/metadata')
    def project_metadata(project:str):return store().project_metadata(project)
    @app.post('/v2/projects/{project}/input-bundles')
    async def project_input_refs(project:str,request:Request):return await run_in_threadpool(store().input_refs,project,await body(request))
    @app.post('/v1/transfers')
    async def create_transfer(request:Request):return await run_in_threadpool(store().create_transfer,await body(request))
    @app.get('/v1/transfers/{id_}')
    def transfer(id_:str):return store().transfer(id_)
    @app.put('/v1/transfers/{id_}/parts/{index}')
    async def part(id_:str,index:int,request:Request):
        raw=await bounded_body(request)
        return await run_in_threadpool(store().put_part,id_,index,raw)
    @app.post('/v1/transfers/{id_}/finalize')
    async def finalize(id_:str,request:Request):return await run_in_threadpool(store().finalize_transfer,id_,await body(request))
    @app.get('/v1/projects/{project}/artifacts/{id_}')
    def artifact(project:str,id_:str,offset:int=0,length:int=PART_BYTES):
        require(offset>=0 and 0<length<=PART_BYTES)
        value=store().artifact(project,id_);require(offset<=value['size_bytes'])
        def chunks():
            with value['path'].open('rb') as stream:stream.seek(offset);yield stream.read(length)
        return StreamingResponse(chunks(),media_type='application/octet-stream',headers={'X-Artifact-SHA256':id_,'X-Artifact-Size':str(value['size_bytes'])})
    @app.get('/v1/projects/{project}/jobs')
    def jobs(project:str,include_unit_jobs:bool=True):return store().list_jobs(project,include_unit_jobs=include_unit_jobs)
    @app.post('/v1/jobs')
    async def create_job(request:Request):
        from .qualification import code_identity
        require(code_identity()==store().source_hash,'SOURCE_BUILD_MISMATCH','Код сервера изменился после запуска.')
        return await run_in_threadpool(store().create_job,await body(request))
    @app.get('/v1/jobs/{id_}')
    def job(id_:str):return store().job(id_)
    @app.get('/v1/jobs/{id_}/progress')
    def job_progress(id_:str):
        from .progress import snapshot
        return snapshot(store(),id_,kind='JOB')
    @app.post('/v1/jobs/{id_}/intent')
    async def intent(id_:str,request:Request):return await run_in_threadpool(store().intent,id_,await body(request))
    @app.post('/v1/jobs/{id_}/learning-budget')
    async def learning_budget(id_:str,request:Request):return await run_in_threadpool(store().learning_budget,id_,await body(request))
    @app.get('/v1/projects/{project}/events')
    def events(project:str,after:int=0):return store().events(project,after)
    @app.post('/v2/objects/missing')
    async def missing(request:Request):return await run_in_threadpool(store().missing_objects,await body(request))
    @app.post('/v2/batches')
    async def create_batch(request:Request):
        from .qualification import code_identity
        require(code_identity()==store().source_hash,'SOURCE_BUILD_MISMATCH','Код сервера изменился после запуска.')
        return await run_in_threadpool(app.state.scheduler.batches.create,await body(request))
    @app.get('/v2/projects/{project}/batches')
    def batches(project:str,compact:bool=False):return app.state.scheduler.batches.list(project,compact=compact)
    @app.get('/v2/batches/{id_}')
    def batch(id_:str,view:str='full'):return app.state.scheduler.batches.get(id_,view=view)
    @app.get('/v2/batches/{id_}/outputs')
    def batch_outputs(id_:str,after:int=-1,limit:int=32):return app.state.scheduler.batches.outputs(id_,after=after,limit=limit)
    @app.get('/v2/batches/{id_}/progress')
    def batch_progress(id_:str,after:int=-1,limit:int=32):
        from .progress import snapshot
        return snapshot(store(),id_,after=after,limit=limit)
    @app.get('/v2/batches/{id_}/pipeline-progress')
    def pipeline_progress(id_:str):
        from .progress import snapshot
        value=snapshot(store(),id_,limit=1)
        require(value['operation']=='ASSEMBLE_XY_3D','XV_PROGRESS_SCOPE','Этот batch не является сшивкой.')
        return dict(value['pipeline'],id=id_,server_id=store().identity['server_id'],workspace_id=store().identity['workspace_id'],source_hash=store().source_hash)
    @app.post('/v2/batches/{id_}/intent')
    async def batch_intent(id_:str,request:Request):return await run_in_threadpool(app.state.scheduler.batches.control,id_,await body(request))
    @app.post('/v2/handoffs/export')
    async def handoff_export(request:Request):
        from .handoff import export
        return await run_in_threadpool(export,store(),await body(request))
    @app.post('/v2/handoffs/prepare')
    async def handoff_prepare(request:Request):
        from .handoff import prepare_import
        return await run_in_threadpool(prepare_import,store(),await body(request))
    @app.post('/v2/handoffs/finalize')
    async def handoff_finalize(request:Request):
        from .handoff import finalize_import
        return await run_in_threadpool(finalize_import,store(),await body(request))
    return app
