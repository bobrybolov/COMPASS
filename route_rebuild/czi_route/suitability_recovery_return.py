"""Verified return and shutdown gate for one finite suitability repair.

Only stdlib and value-contract modules are used on the receiving Mac.
"""
from pathlib import Path
import argparse,hashlib,json,os,shlex,shutil,sqlite3,subprocess,tarfile,time,unicodedata
from .core import atomic_json,file_hash
from .remote_contracts import read_json,require,relative


def verify_manifest(root,manifest):
    require(manifest['schema']=='czi-route.suitability-recovery-manifest/1' and manifest['completed_units']==manifest['expected_units']>0)
    names=set()
    for name,item in manifest['files'].items():
        relative(name);key=unicodedata.normalize('NFC',name).casefold();require(key not in names);names.add(key)
        path=root/name
        require(not path.is_symlink() and path.is_file() and path.stat().st_size==item['size_bytes'] and file_hash(path)==item['sha256'],
                'RECOVERY_RETURN_INTEGRITY','Не совпал файл восстановления.',file=name)
    require(sum(v['size_bytes'] for v in manifest['files'].values())==manifest['total_bytes'])


def pack(directory):
    root=Path(directory).resolve();manifest=read_json(root/'RESULT_MANIFEST.json');verify_manifest(root,manifest)
    status=read_json(root/'status.json');require(status['state']=='COMPLETE' and status['completed']==manifest['expected_units'] and not status['errors'])
    archive=root.parent/(root.name+'.tar.gz');temp=archive.with_suffix('.writing')
    with tarfile.open(temp,'w:gz',compresslevel=3) as t:
        for name in sorted([*manifest['files'],'RESULT_MANIFEST.json']):t.add(root/name,arcname=name,recursive=False)
    with temp.open('rb') as stream:os.fsync(stream.fileno())
    temp.replace(archive);plan=read_json(root/'plan.json')
    ready=dict(schema='czi-route.suitability-recovery-ready/1',archive=str(archive),archive_sha256=file_hash(archive),
        archive_bytes=archive.stat().st_size,manifest_sha256=file_hash(root/'RESULT_MANIFEST.json'),plan_sha256=manifest['plan_sha256'],
        expected_units=manifest['expected_units'],completed_units=manifest['completed_units'],expected_files=len(manifest['files'])+1,
        total_result_bytes=manifest['total_bytes'],server_identity=plan['server_identity'],parent_batch_id=plan['parent_batch_id'],
        boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),scientific_qualification=False,at=time.time())
    atomic_json(root/'RETURN_READY.json',ready);return ready


def unpack(archive,directory,ready):
    root=Path(directory).resolve();root.mkdir(parents=True,exist_ok=True)
    require(file_hash(archive)==ready['archive_sha256'],'RECOVERY_ARCHIVE_CHANGED','Не совпал архив восстановления.')
    with tarfile.open(archive,'r:gz') as t:
        entries=t.getmembers();names=[m.name for m in entries]
        require(len(names)==len(set(names)) and len(names)==ready['expected_files'])
        require(all(m.isfile() and not m.issym() and not m.islnk() for m in entries))
        marker=t.getmember('RESULT_MANIFEST.json');require(marker.size<=16*1024**2)
        raw=t.extractfile(marker).read();require(hashlib.sha256(raw).hexdigest()==ready['manifest_sha256'])
        manifest=json.loads(raw);require(set(names)==set(manifest['files'])|{'RESULT_MANIFEST.json'})
        require(manifest['plan_sha256']==ready['plan_sha256'] and manifest['expected_units']==ready['expected_units']==ready['completed_units'])
        require(shutil.disk_usage(root).free>=manifest['total_bytes']+1024**3,'DISK_RESERVE','Нет места для полного проверенного возврата.')
        seen=set()
        for member in entries:
            name=relative(member.name);normal=unicodedata.normalize('NFC',name).casefold();require(normal not in seen);seen.add(normal)
            path=root/name;require(path.resolve().is_relative_to(root) and not path.is_symlink())
            path.parent.mkdir(parents=True,exist_ok=True)
            item=manifest['files'].get(name)
            if item and path.is_file() and path.stat().st_size==item['size_bytes'] and file_hash(path)==item['sha256']:continue
            temp=path.with_name('.'+path.name+'.receiving')
            with t.extractfile(member) as source,temp.open('wb') as dest:
                shutil.copyfileobj(source,dest,1024**2);dest.flush();os.fsync(dest.fileno())
            if item:require(temp.stat().st_size==item['size_bytes'] and file_hash(temp)==item['sha256'],'RECOVERY_RETURN_INTEGRITY','Не совпали распакованные байты.',file=name)
            temp.replace(path)
    verify_manifest(root,manifest)
    value=dict(schema='czi-route.suitability-recovery-ack/1',state='FULL_MAC_RETURN_VERIFIED',plan_sha256=ready['plan_sha256'],
        archive_sha256=ready['archive_sha256'],manifest_sha256=ready['manifest_sha256'],completed_units=ready['completed_units'],
        verified_files=ready['expected_files'],verified_bytes=manifest['total_bytes'],server_identity=ready['server_identity'],
        directory=str(root),at=time.time(),scientific_qualification=False)
    atomic_json(root/'RETURN_VERIFIED.json',value);return value


def receive(config,host,remote,directory):
    root=Path(directory).resolve();root.mkdir(parents=True,exist_ok=True);remote=Path(remote)
    ssh=['ssh','-F',str(config),'-T','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=8',host]
    def status(**kw):atomic_json(root/'RECEIVE_STATUS.json',dict(at=time.time(),**kw))
    while True:
        reply=subprocess.run(ssh+['cat -- '+shlex.quote(str(remote/'RETURN_READY.json'))],capture_output=True,timeout=25)
        if reply.returncode==0:break
        status(state='WAITING_FOR_SERVER_RESULT',error=reply.stderr.decode(errors='replace')[-350:]);time.sleep(15)
    ready=json.loads(reply.stdout);require(ready['schema']=='czi-route.suitability-recovery-ready/1')
    atomic_json(root/'RETURN_READY.json',ready);part=root/'result.tar.gz.part'
    require(shutil.disk_usage(root).free>=ready['archive_bytes']+ready['total_result_bytes']+1024**3,'DISK_RESERVE','Нет места для скачивания и проверки результата.')
    failures=0
    while not part.is_file() or part.stat().st_size<ready['archive_bytes']:
        offset=part.stat().st_size if part.exists() else 0
        require(offset<=ready['archive_bytes'])
        status(state='DOWNLOADING',downloaded_bytes=offset,total_bytes=ready['archive_bytes'])
        code="import sys,shutil;f=open(sys.argv[1],'rb');f.seek(int(sys.argv[2]));shutil.copyfileobj(f,sys.stdout.buffer,1024**2)"
        command='python3 -c '+shlex.quote(code)+' '+shlex.quote(ready['archive'])+' '+str(offset)
        with part.open('ab') as out:
            reply=subprocess.run(ssh+[command],stdout=out,stderr=subprocess.PIPE,timeout=3600);out.flush();os.fsync(out.fileno())
        if reply.returncode:
            failures+=1;require(failures<=8,'SSH_RETURN_RETRY_EXHAUSTED','Передача прервана; частичный файл сохранён.');time.sleep(5)
    require(part.stat().st_size==ready['archive_bytes'] and file_hash(part)==ready['archive_sha256'],'RECOVERY_ARCHIVE_CHANGED','Не совпал скачанный архив.')
    archive=root/'result.tar.gz';part.replace(archive);status(state='VERIFYING',downloaded_bytes=ready['archive_bytes'])
    ack=unpack(archive,root/'results',ready)
    code="import sys,json,os,pathlib;p=pathlib.Path(sys.argv[1]);v=json.load(sys.stdin);t=p.with_suffix('.writing');t.write_text(json.dumps(v,sort_keys=True));f=t.open('rb');os.fsync(f.fileno());f.close();t.replace(p)"
    command='python3 -c '+shlex.quote(code)+' '+shlex.quote(str(remote/'MAC_RETURN_ACK.json'))
    reply=subprocess.run(ssh+[command],input=json.dumps(ack).encode(),capture_output=True,timeout=25)
    require(reply.returncode==0,'ACK_NOT_DELIVERED','Локальная проверка завершена, подтверждение серверу ещё не доставлено.')
    status(state='COMPLETE_ACK_DELIVERED',verified_files=ack['verified_files'],completed_units=ack['completed_units'],directory=ack['directory'])
    return ack


def poweroff_gate(directory):
    root=Path(directory).resolve();ready=read_json(root/'RETURN_READY.json');plan=read_json(root/'plan.json')
    while not (root/'MAC_RETURN_ACK.json').is_file():time.sleep(10)
    ack=read_json(root/'MAC_RETURN_ACK.json')
    require(ack['state']=='FULL_MAC_RETURN_VERIFIED' and ack['completed_units']==ready['expected_units']==ready['completed_units'] and ack['verified_files']==ready['expected_files'])
    for key in ['plan_sha256','archive_sha256','manifest_sha256','server_identity']:require(ack[key]==ready[key],'SHUTDOWN_RETURN_BINDING','Подтверждение другого расчёта.')
    require(Path('/proc/sys/kernel/random/boot_id').read_text().strip()==ready['boot_id'],'SHUTDOWN_BOOT_CHANGED','Изменилась загрузка сервера.')
    databases=set(Path('/srv').glob('compass-*/workspace/workspace.sqlite3'))
    databases.add(Path(plan['parent'])/'workspace/workspace.sqlite3')
    for path in databases:
        with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as d:
            require(not d.execute("SELECT 1 FROM jobs WHERE state IN ('RUNNING','LAUNCHING','QUEUED','PAUSING','CANCELLING','OUTCOME_UNKNOWN') LIMIT 1").fetchone(),'SHUTDOWN_ACTIVE_WORK','Есть активная работа сервера.')
    gpu=subprocess.run(['nvidia-smi','--query-compute-apps=pid','--format=csv,noheader,nounits'],capture_output=True,text=True,timeout=15)
    require(gpu.returncode==0 and not gpu.stdout.strip(),'SHUTDOWN_GPU_BUSY','GPU ещё занят.')
    command=['systemd-run','--unit=compass-suitability-verified-poweroff-20261111','--on-active=15s','/usr/bin/systemctl','poweroff']
    reply=subprocess.run(command,capture_output=True,text=True,timeout=15)
    require(reply.returncode==0,'SHUTDOWN_SCHEDULE_FAILED',reply.stderr[-500:])
    atomic_json(root/'POWER_OFF_SCHEDULED.json',dict(state='POWEROFF_SCHEDULED',at=time.time(),delay_seconds=15,
        boot_id=ready['boot_id'],manifest_sha256=ready['manifest_sha256'],completed_units=ack['completed_units'],verified_files=ack['verified_files'],
        server_identity=ready['server_identity'],local_directory=ack['directory'],automatic=True))


def main():
    p=argparse.ArgumentParser();p.add_argument('action',choices=['pack','receive','poweroff']);p.add_argument('--directory',type=Path,required=True)
    p.add_argument('--ssh-config',type=Path);p.add_argument('--host');p.add_argument('--remote-root',type=Path);a=p.parse_args()
    if a.action=='pack':pack(a.directory)
    elif a.action=='poweroff':poweroff_gate(a.directory)
    else:receive(a.ssh_config,a.host,a.remote_root,a.directory)


if __name__=='__main__':main()
