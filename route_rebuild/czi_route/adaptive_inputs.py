"""Package the validated two-TRAIN closure plus frozen 3D profile."""
from pathlib import Path
from .remote_contracts import read_json
from .adaptive_data import preflight
from .real_training_data import checked_file

def training_inputs(input_path,checkpoint,seed,profile_path):
    path=Path(input_path).resolve();profile_path=Path(profile_path).resolve();profile=read_json(profile_path)
    value=preflight(path,profile)
    files={'train/input_manifest.json':path,'weights/cpsam_v2':Path(checkpoint),'adaptive/profile.json':profile_path}
    for descriptor in value['files'].values():files['train/'+descriptor['file']]=checked_file(path.parent,descriptor)
    return files,dict(input_manifest='train/input_manifest.json',base_checkpoint='weights/cpsam_v2',seed=seed,validation_profile='adaptive/profile.json')
