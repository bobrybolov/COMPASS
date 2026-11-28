"""Explicit operator commands; no automatic remote start, resume or poweroff."""
import argparse,json,time
from pathlib import Path
from czi_route.core import file_hash,atomic_json
from czi_route.remote_contracts import read_json,require


def verify_native():
    # A sidecar contains these identical helper sources and its own manifest,
    # never a second czi_route or a patch to the installed engine.
    manifest=Path(__file__).with_name('operator-manifest.json')
    if not manifest.exists():
        require(__package__=='czi_route','XV_OPERATOR_NATIVE','Сначала распакуйте immutable operator bundle с manifest; zipimport не является проверенной установкой.')
        return dict(kind='NATIVE_BUILD')
    value=read_json(manifest)
    import czi_route
    base=Path(czi_route.__file__).parent
    from czi_route.server.qualification import code_identity
    require(code_identity() in value['supported_native_sources'],'XV_OPERATOR_NATIVE','Установленная native сборка не входит в проверенный baseline оператора.')
    require(all(file_hash(base/n)==h for n,h in value['native_contracts'].items()),'XV_OPERATOR_NATIVE','Изменились native validators.')
    require(all(file_hash(manifest.parent/n)==h for n,h in value['operator_files'].items()),'XV_OPERATOR_CHANGED','Изменился immutable sidecar.')
    return value


def main():
    p=argparse.ArgumentParser(description='COMPASS: ограниченный конвейер сшивки без нового XY inference')
    p.add_argument('action',choices=('local','server','status','verify-return','archive-analysis','prepare-continuation','reconcile'))
    p.add_argument('--root',type=Path,required=True);p.add_argument('--url');p.add_argument('--token-file',type=Path)
    p.add_argument('--expected-server');p.add_argument('--expected-workspace');p.add_argument('--profile');p.add_argument('--cache',type=Path)
    p.add_argument('--proof',type=Path);p.add_argument('--destination',type=Path);p.add_argument('--owner-deadline-utc',type=float)
    p.add_argument('--continuation',type=Path)
    p.add_argument('--useg-python');p.add_argument('--resume',action='store_true');p.add_argument('--start',action='store_true')
    a=p.parse_args();manifest=verify_native()
    if a.action=='status':print(json.dumps(read_json(a.root/'pipeline-progress.json'),ensure_ascii=False,indent=2));return
    if a.action=='prepare-continuation':
        from .xy_volume_continuation import prepare
        require(a.proof and a.destination and a.owner_deadline_utc,'XV_CONTINUATION_INPUT','Нужны quiescence proof, новый prefix и сохранённый owner deadline.')
        print(json.dumps(prepare(a.root,a.destination,read_json(a.proof),owner_deadline_utc=a.owner_deadline_utc,operator_manifest=manifest),indent=2));return
    if a.action=='verify-return':
        from .xy_volume_execution_context import ExecutionContext
        from .xy_volume_return import verify_returns
        value=verify_returns(a.root,context=ExecutionContext(a.root,use_cache=False),final=True)
        print(json.dumps(dict(state=value['state'],units=len(value['units']),analysis_payload=value['analysis_payload'])));return
    if a.action=='archive-analysis':
        from .xy_volume_archive import export_analysis_archive
        require(a.destination,'XV_ARCHIVE_PATH','Выберите папку через --destination.')
        result=export_analysis_archive(a.root,a.destination)
        print(json.dumps(result,default=str,ensure_ascii=False));return
    if a.action=='local':
        require(a.start,'XV_EXPLICIT_START','Для исполнения нужен явный --start; просмотр ничего не запускает.')
        from .xy_volume_local_pipeline import run
        if a.resume:
            from czi_route.xy_volume_workflow import control
            control(a.root,'RUN')
        value=run(a.root,python=a.useg_python,use_cache=manifest.get('kind')=='NATIVE_BUILD');print(json.dumps(dict(completed=value['completed_units'],expected=value['expected_units'])));return
    require(a.url and a.token_file and a.expected_server and a.expected_workspace,'XV_REMOTE_BINDING','Нужны loopback tunnel, token file и проверенные server/workspace IDs.')
    from .xy_volume_operator_client import OperatorClient
    client=OperatorClient(a.url,a.token_file.read_text().strip(),a.cache or a.root/'operator-client',expected_server=a.expected_server,expected_workspace=a.expected_workspace)
    client.connect();client.bound()
    if a.action=='reconcile':print(json.dumps(client.reconcile_pending(),indent=2));return
    require(a.start and a.profile,'XV_EXPLICIT_START','Нужны явный --start и квалифицированный CPU profile.')
    from .xy_volume_coordinator import run_ready
    from czi_route import xy_volume_workflow as W
    project=client.request('GET','/v1/projects/'+read_json(a.root/'plan.json')['project_id'])
    profile=next((v for v in client.snapshot['profiles'] if v['id']==a.profile),None)
    require(profile and profile.get('qualified') and 'ASSEMBLE_XY_3D' in profile.get('operations',[]),'XV_CPU_NOT_QUALIFIED','Нет квалифицированного CPU profile.')
    if manifest.get('kind')!='NATIVE_BUILD':
        require(a.continuation,'XV_CONTINUATION_INPUT','Для sidecar нужен отдельно подготовленный continuation.')
        saved=read_json(a.continuation);identity=saved['identity']
        require(saved['state']=='PREPARED_NOT_STARTED' and Path(saved['root']).resolve()==a.root.resolve() and saved['plan_sha256']==file_hash(a.root/'plan.json')
                and identity['server_id']==client.expected_server and identity['workspace_id']==client.expected_workspace
                and identity['source_hash']==client.expected_source and identity['boot_id']==client.snapshot['boot_id']
                and time.time()+10<saved['owner_deadline_utc'],'XV_CONTINUATION_BINDING','Сменился исходный run/host/boot/source либо истёк owner deadline.')
        owner=a.root/'pipeline-owner-deadline.json';cap=dict(plan_sha256=saved['plan_sha256'],deadline_utc=saved['owner_deadline_utc'])
        if owner.exists():require(read_json(owner)==cap,'XV_CONTINUATION_DEADLINE','Нельзя молча заменить прежний owner cap.')
        else:atomic_json(owner,cap)
    from czi_route.xy_volume_remote import binding
    binding((client,project,profile),a.root)
    if a.resume:W.control(a.root,'RUN')
    value=run_ready((client,project,profile),a.root,use_cache=manifest.get('kind')=='NATIVE_BUILD')
    print(json.dumps(dict(completed=value['completed_units'],expected=value['expected_units'])))

if __name__=='__main__':main()
