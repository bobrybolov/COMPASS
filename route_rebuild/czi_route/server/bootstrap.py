"""Offline, hash-pinned releases. An existing/live environment is never upgraded."""
from __future__ import annotations
import argparse,email,hashlib,json,os,platform,re,shutil,subprocess,sys,time,uuid,zipfile
from pathlib import Path
from ..core import atomic_json,file_hash
from ..remote_contracts import digest,read_json,relative,require

SCHEMA='compass.compute-bundle/1'

def bundle_identity(manifest):return digest({k:v for k,v in manifest.items() if k!='created_at'})

def lock_rows(path):
    rows={}
    pattern=r'([A-Za-z0-9_.-]+)==([^ ]+) ((?:--hash=sha256:[a-f0-9]{64})(?: --hash=sha256:[a-f0-9]{64})*)'
    for line in Path(path).read_text().splitlines():
        if not line.strip() or line.lstrip().startswith('#'):continue
        match=re.fullmatch(pattern,line.strip());require(match is not None,'BUNDLE_LOCK_FORMAT','Нужен полный lock с версиями и SHA каждого wheel.')
        name,version,hashes=match.groups();name=name.lower().replace('_','-')
        require(name not in rows,'BUNDLE_LOCK_FORMAT','Повтор distribution в lock.')
        rows[name]=dict(version=version,hashes=re.findall(r'sha256:([a-f0-9]{64})',hashes))
    require(rows,'BUNDLE_LOCK_FORMAT','Пустой lock не является готовой средой.');return rows

def wheel_metadata(path):
    with zipfile.ZipFile(path) as wheel:
        # Vendored libraries (notably setuptools) have nested .dist-info trees.
        # The distribution's own metadata lives at the wheel root.
        names=[n for n in wheel.namelist() if n.endswith('.dist-info/METADATA') and len(n.split('/'))==2]
        require(len(names)==1,'BUNDLE_WHEEL','Неверная структура wheel.')
        info=email.message_from_bytes(wheel.read(names[0]))
    return info['Name'].lower().replace('_','-'),info['Version']

def create(output,app_wheel,backend_lock,gpu_lock,wheelhouse):
    output=Path(output);require(not output.exists(),'BUNDLE_EXISTS','Готовый bundle не перезаписывается.')
    locks={'backend':Path(backend_lock),'gpu':Path(gpu_lock)};rows={k:lock_rows(p) for k,p in locks.items()}
    app_name,app_version=wheel_metadata(app_wheel);app_sha=file_hash(app_wheel)
    require(app_name=='czi-route-rebuild','BUNDLE_WHEEL','Нужен wheel приложения COMPASS.')
    for kind,items in rows.items():
        wanted=items.get(app_name)
        require(wanted is None or wanted['version']==app_version and app_sha in wanted['hashes'],
                'BUNDLE_APPLICATION_LOCK','Строка приложения в lock относится к другому wheel.',environment=kind)
    wheels=[Path(app_wheel),*Path(wheelhouse).glob('*.whl')];selected={};covered={k:set() for k in locks}
    for path in wheels:
        name,version=wheel_metadata(path);checksum=file_hash(path)
        for kind in rows:
            wanted=rows[kind].get(name)
            if wanted and wanted['version']==version and checksum in wanted['hashes']:
                selected[path.name]=path;covered[kind].add(name)
    for kind in rows:require(set(rows[kind])==covered[kind],'BUNDLE_WHEELS_MISSING','Не все закреплённые wheels доступны offline.',environment=kind,missing=sorted(set(rows[kind])-covered[kind]))
    temp=output.with_name('.building-'+uuid.uuid4().hex);temp.mkdir(parents=True)
    mapping={}
    def copy(source,name):
        target=temp/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,target)
        mapping[name]=dict(sha256=file_hash(target),size_bytes=target.stat().st_size)
    for kind,path in locks.items():copy(path,'locks/'+kind+'.lock')
    for name,path in selected.items():copy(path,'wheels/'+name)
    copy(app_wheel,'application/'+Path(app_wheel).name)
    manifest=dict(schema=SCHEMA,platform=dict(OS='ubuntu',version='26.04',machine='x86_64',python_minor='3.12'),
                  app_wheel='application/'+Path(app_wheel).name,locks={k:'locks/'+k+'.lock' for k in locks},files=mapping,
                  installation='NEW_RELEASE_ONLY_NO_NETWORK_NO_DEPS_UPGRADE',created_at=time.time())
    atomic_json(temp/'manifest.json',manifest);verify(temp);os.rename(temp,output);return manifest

def verify(root):
    root=Path(root).resolve();manifest=read_json(root/'manifest.json')
    require(manifest['schema']==SCHEMA and manifest['platform']==dict(OS='ubuntu',version='26.04',machine='x86_64',python_minor='3.12'),'BUNDLE_PLATFORM','Неизвестный bundle/platform.')
    for name,item in manifest['files'].items():
        path=root/relative(name)
        require(path.resolve().is_relative_to(root) and path.is_file() and not path.is_symlink() and path.stat().st_size==item['size_bytes'] and file_hash(path)==item['sha256'],'BUNDLE_INTEGRITY','Bundle повреждён.',file=name)
    require(manifest['app_wheel'] in manifest['files'] and set(manifest['locks'])=={'backend','gpu'})
    for name in manifest['locks'].values():require(name in manifest['files']);lock_rows(root/name)
    return manifest

def inspect(bundle):
    manifest=verify(bundle)
    from .preflight import platform_inventory
    from .resources import gpu_inventory
    facts=platform_inventory()
    try:cards=gpu_inventory();reason=None
    except Exception as error:cards=[];reason=getattr(error,'code',type(error).__name__)
    return dict(bundle_sha256=bundle_identity(manifest),platform=facts,GPUs=cards,GPU_reason=reason,
                bytes_in_bundle=sum(v['size_bytes'] for v in manifest['files'].values()),qualification='NOT_RUN',training_started=False)

def install(bundle,releases,python,*,timeout=900):
    manifest=verify(bundle);bundle=Path(bundle).resolve();releases=Path(releases).resolve();releases.mkdir(parents=True,exist_ok=True)
    from .preflight import platform_inventory
    facts=platform_inventory();require(facts['OS'].get('ID')=='ubuntu' and facts['OS'].get('VERSION_ID')=='26.04' and facts['machine']=='x86_64','BUNDLE_PLATFORM','Нужна целевая Ubuntu 26.04 amd64.')
    version=subprocess.run([str(python),'-I','-c','import sys;print("%d.%d"%sys.version_info[:2])'],capture_output=True,text=True,check=True,timeout=10).stdout.strip()
    require(version=='3.12','BUNDLE_PYTHON','Нужен отдельный CPython 3.12.')
    key=bundle_identity(manifest);target=releases/key;receipt=target/'release.json'
    if receipt.exists():
        value=read_json(receipt);verify_installed(target,bundle,manifest);return dict(value,reused=True)
    require(not target.exists(),'BUNDLE_INCOMPLETE_RELEASE','Незавершённый release требует сверки, не установки поверх.')
    # Venv shebangs and activation files must be constructed at their final path.
    # A release is unusable until the final atomic release.json commit exists.
    target.mkdir();temp=target;started=time.monotonic()
    log=temp/'installation.log'
    try:
        with log.open('w') as stream:
            for kind,lock in manifest['locks'].items():
                remaining=max(1,int(timeout-(time.monotonic()-started)))
                envdir=temp/kind
                subprocess.run([str(python),'-I','-m','venv',str(envdir)],check=True,stdout=stream,stderr=subprocess.STDOUT,timeout=min(60,remaining))
                exe=envdir/'bin/python'
                env=dict(os.environ,PYTHONNOUSERSITE='1',PIP_NO_INDEX='1',PIP_DISABLE_PIP_VERSION_CHECK='1')
                for args in (['--require-hashes','--find-links',str(bundle/'wheels'),'-r',str(bundle/lock)],['--no-deps',str(bundle/manifest['app_wheel'])]):
                    remaining=max(1,int(timeout-(time.monotonic()-started)))
                    subprocess.run([str(exe),'-I','-m','pip','install','--no-index',*args],check=True,env=env,stdout=stream,stderr=subprocess.STDOUT,timeout=remaining)
        verify_installed(temp,bundle,manifest)
        value=dict(schema='compass.compute-release/1',bundle_sha256=key,backend_python=str(target/'backend/bin/python'),gpu_python=str(target/'gpu/bin/python'),seconds=time.monotonic()-started,qualification='NOT_RUN',training_started=False)
        atomic_json(temp/'release.json',value)
        return value
    except BaseException as error:
        atomic_json(temp/'failed.json',dict(error=repr(error),state='INCOMPLETE_NOT_ACTIVE'));raise

def verify_installed(release,bundle,manifest):
    release=Path(release);bundle=Path(bundle)
    with zipfile.ZipFile(bundle/manifest['app_wheel']) as wheel:
        members=[n for n in wheel.namelist() if n.startswith('czi_route/') and not n.endswith('/')]
        for kind in ('backend','gpu'):
            site=release/kind/'lib/python3.12/site-packages'
            require(all((site/n).is_file() and hashlib.sha256((site/n).read_bytes()).hexdigest()==hashlib.sha256(wheel.read(n)).hexdigest() for n in members),'RELEASE_INTEGRITY','Установленный package отличается от wheel.')
            installed={}
            for path in site.glob('*.dist-info/METADATA'):
                info=email.message_from_bytes(path.read_bytes());installed[info['Name'].lower().replace('_','-')]=info['Version']
            expected=lock_rows(bundle/manifest['locks'][kind])
            require(all(installed.get(n)==r['version'] for n,r in expected.items()),'RELEASE_INTEGRITY','Установленные версии отличаются от lock.')
            require(set(installed)<=set(expected)|{'pip','setuptools','wheel','czi-route-rebuild'},'RELEASE_INTEGRITY','В release появились незакреплённые distributions.')
    return True

def main():
    p=argparse.ArgumentParser(description='Prepare immutable COMPASS environments before GPU rental')
    sub=p.add_subparsers(dest='action',required=True)
    build=sub.add_parser('create');build.add_argument('--output',type=Path,required=True);build.add_argument('--wheel',type=Path,required=True);build.add_argument('--backend-lock',type=Path,required=True);build.add_argument('--gpu-lock',type=Path,required=True);build.add_argument('--wheelhouse',type=Path,required=True)
    for action in ('verify','inspect','install'):
        s=sub.add_parser(action);s.add_argument('--bundle',type=Path,required=True)
        if action=='install':s.add_argument('--releases',type=Path,required=True);s.add_argument('--python',type=Path,required=True);s.add_argument('--seconds',type=int,default=900)
    a=p.parse_args()
    if a.action=='create':result=create(a.output,a.wheel,a.backend_lock,a.gpu_lock,a.wheelhouse)
    elif a.action=='verify':result=dict(state='VERIFIED',manifest=verify(a.bundle))
    elif a.action=='inspect':result=inspect(a.bundle)
    else:
        require(60<=a.seconds<=1800);result=install(a.bundle,a.releases,a.python,timeout=a.seconds)
    print(json.dumps(result,indent=2,ensure_ascii=False));return 0

if __name__=='__main__':raise SystemExit(main())
