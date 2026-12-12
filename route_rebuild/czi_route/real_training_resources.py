"""Explicit resource-only 0.30 continuation; scientific plan bytes stay frozen.

The measured resume used 3.65 GiB RSS and hit the old 2 GiB swap guard with
2.96 GiB still available. Admit 3 GiB swap and a larger system reserve.
No model/precision/gradient/data/dose/optimizer behavior changes here.
"""
from pathlib import Path
import json
from .core import RouteError,file_hash,atomic_json
GIB=1024**3

def contract():
 root=Path(__file__).resolve().parent
 value=json.loads((root/'spec/REAL_TRAIN_RUNTIME_COMPATIBILITY.json').read_text())
 actual=(file_hash(root/'real_training.py'),file_hash(Path(__file__)))
 current=(value['new_supervisor_sha256'],value['resource_helper_sha256'])
 revision=root/'spec/REAL_TRAIN_ROUTE_COMPATIBILITY_V1.json'
 if actual!=current and revision.is_file():
  pin=json.loads(revision.read_text())
  if pin['schema']=='compass.fixed50-supervisor-adapter/1' and pin['prior_contract_sha256']==file_hash(root/'spec/REAL_TRAIN_RUNTIME_COMPATIBILITY.json'):
   current=(pin['supervisor_sha256'],pin['resource_helper_sha256'])
 if value['schema']!='czi-route.training-resource-compatibility/1' or actual!=current:
  raise RouteError('TRAIN_RESOURCE_CODE_CHANGED','Не совпал закреплённый код ресурсного продолжения.')
 return value

def code_matches(old,new):
 if old==new:return True
 value=contract()
 root=Path(__file__).resolve().parent
 # Preserve the original resource-only migration; the L03 adapter changes
 # launch/control/budget only, not the bound training/data modules.
 actual=file_hash(root/'real_training.py')
 return (set(old)==set(new) and old.get('real_training.py') in (value['old_supervisor_sha256'],value['new_supervisor_sha256'])
  and new.get('real_training.py')==actual
  and all(old[n]==new[n] for n in old if n!='real_training.py'))

def execution_limits(directory,plan):
 cfg=contract();original=dict(plan['resources']);effective=dict(original)
 effective['swap_limit_bytes']=3*GIB
 effective['minimum_available_bytes']=512*1024**2
 value=dict(schema='czi-route.training-resource-profile/1',version='0.30.0',
  plan_sha256=file_hash(Path(directory)/'plan.json'),original_resources=original,effective_resources=effective,
  numerical_method_changed=False,compatibility=cfg)
 path=Path(directory)/'execution_resources/0.30.0.json'
 if path.exists():
  if json.loads(path.read_text())!=value:raise RouteError('TRAIN_RESOURCE_PROFILE_CHANGED','Изменился зафиксированный ресурсный профиль.')
 else:atomic_json(path,value)
 return effective,value
