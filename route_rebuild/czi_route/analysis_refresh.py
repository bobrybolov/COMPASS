"""Retain explicit source registrations only across exact unchanged inputs."""
import copy
from .analysis_contracts import sealed


def retain_bindings(previous, current):
    old={(r['scene_id'],r['target'],r['variant']):r for r in previous['units']}
    out=copy.deepcopy(current);all_compatible=True
    for unit in out['units']:
        before=old.get((unit['scene_id'],unit['target'],unit['variant']))
        compatible=before and all(before.get(k)==unit.get(k) for k in ('state','grid','source_file_id','preparation_sha256','upstream','labels','support','received_core_labels','received_core_support'))
        all_compatible=all_compatible and bool(compatible)
        if not compatible:continue
        if not unit.get('native') and before.get('native'):
            for key in ('native','native_channels','native_binding_reason','native_preparation_binding'):
                if key in before:unit[key]=copy.deepcopy(before[key])
            for proof in before.get('source_files',[]):
                if proof not in unit['source_files']:unit['source_files'].append(copy.deepcopy(proof))
            from .analysis_contracts import identity
            unit['key']=identity({k:v for k,v in unit.items() if k!='key'})
    if all_compatible and len(old)==len(out['units']):
        if previous.get('upstream',{}).get('published_history'):
            out['upstream']['published_history']=copy.deepcopy(previous['upstream']['published_history'])
        for proof in previous.get('evidence',[]):
            if proof not in out['evidence']:out['evidence'].append(copy.deepcopy(proof))
        for key in ('native_registration','native_aliases'):
            if key in previous:out[key]=copy.deepcopy(previous[key])
    return sealed({k:v for k,v in out.items() if k!='id'})
