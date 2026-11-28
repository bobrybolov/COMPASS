"""Verify/install an offline isolated sidecar. Never changes the GUI/ML environment."""
import argparse,os,subprocess,sys
from pathlib import Path
from .core import file_hash,atomic_json
from .remote_contracts import read_json,require,relative

def verify(bundle):
    bundle=Path(bundle).resolve();v=read_json(bundle/'bundle.json')
    require(file_hash(bundle/'bundle.json')=='1ac064328b82bebdc836745ffcb3e9cc8aba53193a3b0fe2f8504f786005fd31','USEG_BUNDLE_CHANGED','Пакет отличается от закреплённого CPU lock.')
    require(v['schema']=='compass.useg-cpu-environment/1' and v['source_commit']=='7fbaf96bd4bc2cd68b53ee376370b316a9805f49' and v['python']=='3.12' and v['machine']=='x86_64','USEG_BUNDLE','Нужен закреплённый Linux x86_64 Python3.12 CPU пакет.')
    for n,h in v['files'].items():
        relative(n);p=bundle/n;require(not p.is_symlink() and p.resolve().is_relative_to(bundle) and p.is_file() and file_hash(p)==h,'USEG_BUNDLE_CHANGED','Изменён пакет среды.')
    return v

def install(bundle,destination,python):
    import platform,shutil
    bundle=Path(bundle).resolve();v=verify(bundle);destination=Path(destination).resolve();require(not destination.exists(),'USEG_ENV_EXISTS','Для новой среды нужна отдельная пустая папка.')
    version=subprocess.run([str(python),'-c','import sys;print(str(sys.version_info.major)+"."+str(sys.version_info.minor))'],capture_output=True,text=True,check=True,timeout=20).stdout.strip()
    require(version=='3.12' and platform.machine()=='x86_64' and sys.platform=='linux','USEG_PLATFORM','Укажите Linux Python3.12; системная Python Ubuntu может иметь другую версию.')
    require(shutil.disk_usage(destination.parent).free>=4*1024**3,'USEG_DISK','Для отдельной установки нужно не менее4GiB свободного диска.')
    subprocess.run([str(python),'-m','venv',str(destination)],check=True,timeout=60)
    p=destination/'bin/python';subprocess.run([str(p),'-m','pip','install','--no-index','--require-hashes','--find-links',str(bundle/'wheels'),'-r',str(bundle/'requirements.lock')],check=True,timeout=600)
    subprocess.run([str(p),'-m','pip','check'],check=True,timeout=30)
    files={n:h for n,h in v['files'].items() if n.startswith('source/segment3D/')};files={n.removeprefix('source/'):h for n,h in files.items()}
    atomic_json(destination/'source-pin.json',dict(commit=v['source_commit'],files=files,versions={n.lower().replace('_','-'):ver for n,ver in v['versions'].items()},offline_lock_sha256=file_hash(bundle/'requirements.lock'),offline_bundle_manifest_sha256=file_hash(bundle/'bundle.json')))
    subprocess.run([str(p),'-c','from segment3D import usegment3d,parameters;assert callable(usegment3d.aggregate_2D_to_3D_segmentation_indirect_method)'],check=True,timeout=120,env=dict(os.environ,OMP_NUM_THREADS='2',OPENBLAS_NUM_THREADS='1'))
    return dict(state='INSTALLED_REQUIRES_NUMERICAL_PREFLIGHT',python=str(p),manifest_sha256=file_hash(bundle/'bundle.json'))

def main():
    p=argparse.ArgumentParser();p.add_argument('--bundle',required=True,type=Path);p.add_argument('--destination',type=Path);p.add_argument('--python');a=p.parse_args()
    result=install(a.bundle,a.destination,a.python) if a.destination and a.python else verify(a.bundle);print(__import__('json').dumps(result,indent=2))
if __name__=='__main__':main()
