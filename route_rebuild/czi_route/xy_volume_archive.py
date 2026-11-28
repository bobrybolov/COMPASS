"""Portable Analysis export of committed XY results and their exact model inputs."""
import fcntl
import os
import shutil
from pathlib import Path

from .analysis_contracts import sealed
from .analysis_received import NATIVE_SCHEMA as SCHEMA
from .core import file_hash
from .remote_contracts import identifier,read_json,relative,require,sha256
from .remote_receive import safe_path
from .xy_volume_acceptance import analysis_payload,durable_json,strict_unit,sync
from .xy_volume_return import payload_coverage,strict_report
from .xy_volume_runtime import checked

def _copy(source,dest,sha,temporary):
    dest.parent.mkdir(parents=True,exist_ok=True)
    try:
        with source.open('rb') as data,temporary.open('xb') as stream:
            shutil.copyfileobj(data,stream,1024**2)
            stream.flush()
            os.fsync(stream.fileno())
        require(file_hash(temporary)==sha,'XV_ARCHIVE_CHANGED','Источник изменился при копировании.',file=str(source))
        temporary.replace(dest)
        sync(dest.parent)
    finally:
        temporary.unlink(missing_ok=True)


def export_analysis_archive(root,destination,*,progress=lambda **kw:None):
    """Publish the index last. An interrupted copy can resume the same snapshot."""
    from .server.qualification import code_identity

    root=Path(root).resolve()
    report=strict_report(root,True)
    scope=report['scope'].lower()
    require(scope in ('project','check'),'XV_ARCHIVE_SCOPE','Неизвестная область отчёта для Analysis.')
    require(report['completed_units']>0,'XV_ARCHIVE_EMPTY','Для экспорта нужен хотя бы один принятый объём.')
    files={};sources={};payloads={}

    def add(name,h,*,directory=root,prefix=scope):
        path=safe_path(directory,name)
        require(path.is_file(),'XV_ARCHIVE_CHANGED','Нет файла принятого результата.',file=name)
        archive_name=prefix+'/'+name
        files[archive_name]=dict(remote=archive_name,sha256=sha256(h),bytes=path.stat().st_size)
        sources[archive_name]=path

    def add_report(directory,prefix,value):
        commit_path=safe_path(directory,'report-commit.json')
        commit_sha=file_hash(commit_path)
        commit=read_json(commit_path)
        require(commit.get('schema')=='compass.xy-volume-report-commit/1'
                and set(commit['files'])=={'report.json','report.csv','report-summary.csv','report.html'},
                'XV_ARCHIVE_CHANGED','Некорректный commit отчёта.')
        report_sha=commit['files']['report.json']
        require(read_json(checked(directory,'report.json',report_sha))==value,
                'XV_ARCHIVE_CHANGED','Отчёт обновился. Повторите экспорт.')
        for n,h in commit['files'].items():add(n,h,directory=directory,prefix=prefix)
        add('report-commit.json',commit_sha,directory=directory,prefix=prefix)
        plan_sha=value['plan_sha256']
        plan=read_json(checked(directory,'plan.json',plan_sha))
        commit_path=safe_path(directory,'plan-commit.json')
        commit_sha=file_hash(commit_path)
        require(read_json(commit_path)==dict(sha256=plan_sha),'XV_ARCHIVE_CHANGED','План обновился. Повторите экспорт.')
        add('plan.json',plan_sha,directory=directory,prefix=prefix)
        add('plan-commit.json',commit_sha,directory=directory,prefix=prefix)
        return plan

    plan=add_report(root,scope,report)
    if report['model_origin']:
        add('model-origin.json',plan['model_origin_sha256'])
        for n,h in report['model_origin']['files'].items():add(n,h)
    if plan.get('assembly_selection'):
        from .xy_volume_selection import read_set
        ref=plan['assembly_selection'];path=checked(root,ref['file'],ref['sha256']);selection=read_set(path)
        add(ref['file'],ref['sha256'])

        def add_commit(path):
            add(str(path.relative_to(root)),file_hash(path))

        add_commit(path.parent/'selected-set-commit.json')
        for chosen in selection['selected'].values():
            profile=path.parent/relative(chosen['profile_file'])
            method_report=path.parent/relative(chosen['selection_file'])
            add(str(profile.relative_to(root)),chosen['profile_sha256'])
            add(str(method_report.relative_to(root)),chosen['selection_sha256'])
            add_commit(method_report.parent/'method-report-commit.json')
        auto=root.parent/'auto-report.json'
        if scope=='project' and root.name=='project' and auto.is_file() and (auto.parent/'auto-report-commit.json').is_file():
            project_sha=files['project/report.json']['sha256']
            if read_json(auto)['project']['sha256']==project_sha:
                from .xy_volume_auto import read_report
                from .xy_volume_workflow import read_report as volume_report

                result=read_report(auto)
                require(result['project']['file']=='project/report.json' and result['project']['sha256']==project_sha
                        and result['selected_set']['sha256']==ref['sha256']
                        and result['check']['file']=='check/report.json',
                        'XV_ARCHIVE_CHANGED','Итог автоматического маршрута относится к другому PROJECT или CHECK.')
                check_root=auto.parent/'check'
                check=volume_report(check_root/'report.json')
                check_plan=add_report(check_root,'check',check)
                require(files['check/report.json']['sha256']==result['check']['sha256']
                        and check_plan.get('assembly_selection',{}).get('sha256')==ref['sha256'],
                        'XV_ARCHIVE_CHANGED','CHECK относится к другой редакции выбора сборки.')
                if result.get('xy_check_abc'):
                    abc=result['xy_check_abc']
                    require(abc['file']=='xy-check-abc.json','XV_ARCHIVE_CHANGED','Неизвестный путь отчёта XY A/B/C.')
                    add(abc['file'],abc['sha256'],directory=auto.parent,prefix='check')
    for row in report['rows']:
        if not row.get('unit') or row['state']=='PARTIAL_SOLUTION':continue
        name=relative(row['unit']);folder=Path(name).parent
        unit_path=checked(root,name,row['unit_sha256'])
        # strict_report already verified the arrays. Reuse only matching file
        # identities and still hash every exported byte against the frozen roster.
        unit=strict_unit(unit_path,reuse_verification=True)
        payloads[row['key']]=analysis_payload(unit_path,unit)
        add(name,row['unit_sha256'])
        add(str(folder/'commit.json'),file_hash(unit_path.parent/'commit.json'))
        for n,h in unit['files'].items():add(str(folder/n),h)
    binding=root/'remote-binding.json'
    remote=binding.is_file()
    source_hash=read_json(binding)['source_hash'] if remote else code_identity()
    coverage=payload_coverage(report['rows'],payloads)
    value=sealed(dict(schema=SCHEMA,primary_scope=scope,project_id=report['project_id'],source_hash=sha256(source_hash),
                      source_hash_role='BOUND_SERVER' if remote else 'EXPORTER_BUILD',files=files,
                      complete=report['completed_units']==report['expected_units'],native_full_offline_reopen=True,
                      payloads=payloads,analysis_payload=coverage,total_bytes=sum(v['bytes'] for v in files.values())))

    parent=Path(destination).resolve()
    archive=parent/f"{identifier(report['project_id'])}-{scope}-{value['id'][:16]}"
    require(not archive.is_symlink(),'XV_ARCHIVE_PATH','Каталог архива является ссылкой.')
    # Include any newly created ancestors in the durability barrier.
    outer_dirs=[parent]
    while not outer_dirs[-1].is_dir():outer_dirs.append(outer_dirs[-1].parent)
    archive.mkdir(parents=True,exist_ok=True)
    with safe_path(archive,'archive.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:require(False,'XV_ARCHIVE_BUSY','Этот архив уже сохраняется.')
        marker=safe_path(archive,'RETURN_INDEX.json')
        # Keep interrupted bytes out of strict native input directories.
        temporary=safe_path(archive,'.archive-payload.part')
        temporary.unlink(missing_ok=True)
        committed=marker.exists()
        if committed:require(read_json(marker)==value,'XV_ARCHIVE_CHANGED','Обнаружен другой индекс архива.')
        needed=sum(v['bytes'] for n,v in files.items() if not safe_path(archive,n).exists())
        require(shutil.disk_usage(archive).free>=needed,'XV_ARCHIVE_DISK','Недостаточно места для W, масок и логитов.',required_bytes=needed)
        copied=0;directories=set()
        for n,v in files.items():
            target=safe_path(archive,n);h=v['sha256']
            if target.exists() or committed:checked(archive,n,h)
            else:_copy(sources[n],target,h,temporary)
            require(target.stat().st_size==v['bytes'],'XV_ARCHIVE_CHANGED','Изменился размер файла архива.',file=n)
            directories.update(p for p in target.parents if p.is_relative_to(archive))
            copied+=v['bytes'];progress(completed=copied,total=value['total_bytes'])
        if not committed:
            for directory in sorted(directories,key=lambda p:(-len(p.parts),str(p))):sync(directory)
            for directory in outer_dirs:sync(directory)
            durable_json(marker,value)
    return dict(index=marker,analysis_payload=coverage,complete=value['complete'])
