"""Independent cross-channel stages, committed by scene; no project-sized arrays."""
from pathlib import Path
import numpy as np
from .analysis_contracts import *
from .analysis_sources import load_unit
from .analysis_cross_channel import compatible,associate,TH_in_NeuN


def execute(root,p,ledger,results,boundary):
    root=Path(root);out=[]
    for group,scene in sorted({(u['analysis_group'],u['scene_id']) for u in p['units']}):
        boundary();original=[u for u in p['units'] if u['analysis_group']==group and u['scene_id']==scene];units=[u for u in original if u['key'] in results];by={u['target']:u for u in units};binding=dict(plan_id=p['id'],unit_commits={u['key']:ledger['units'][u['key']].get('commit_id') for u in original});folder=root/'cross-channel'/identity(dict(group=group,scene=scene))
        if (folder/'commit.json').exists():verify_commit(folder,binding=binding,kind='CROSS');out.append(read(folder/'summary.json'));continue
        from .analysis_reuse import reuse_cross
        cached=reuse_cross(root,p,original,results,folder,binding,boundary)
        if cached is not None:out.append(cached);continue
        folder.mkdir(parents=True,exist_ok=True);summary=dict(analysis_group=group,scene_id=scene,state='UNSUPPORTED',reason='NEUN_SEGMENTATION_NOT_AVAILABLE',tables={})
        if '647_soma' in by and not compatible(units):
            summary.update(reason='REGISTERED_SHARED_GRID_REQUIRED',folder=str(folder.relative_to(root)));summary=sealed(summary);atomic_json(folder/'summary.json',summary);commit(folder,['summary.json'],binding=binding,kind='CROSS');out.append(summary);continue
        if '647_soma' in by:
            soma_unit=by['647_soma'];somas,ss=load_unit(soma_unit);srows=list(iter_rows(root/'units'/soma_unit['key'],results[soma_unit['key']]['objects']));registered=compatible(units)
            union=somas>0;all_masks=len(by)==3;arrays={};supported=True
            for target,u in by.items():
                if target=='647_soma':continue
                a,support=load_unit(u);arrays[target]=a
                if not np.array_equal(support,ss):supported=False
                union|=a>0
            summary.update(state='PARTIAL',reason=None,registration='VERIFIED_SHARED_PREPARATION_GRID' if registered else 'UNKNOWN')
            if 'DAPI_nucleus' in by and registered and supported:
                nu=by['DAPI_nucleus'];nrows=list(iter_rows(root/'units'/nu['key'],results[nu['key']]['objects']));pairs=associate(somas,arrays['DAPI_nucleus'],srows,nrows,registration='VERIFIED_SAME_SOURCE_SCENE_AXES');summary['tables']['associations']=write_rows(folder,'associations',pairs['pairs']);summary['association_states']={s:sum(r['state']==s for r in pairs['pairs']) for s in ('ONE_TO_ONE','MULTIPLE','AMBIGUOUS','UNASSIGNED')};summary['somas_without_nucleus']=pairs['somas_without_nucleus']
            else:summary['association_reason']='NUCLEUS_OR_REGISTERED_COMMON_SUPPORT_MISSING'
            TH=next((u.get('native') for u in original if u['target']=='488_soma' and u.get('native')),None) or soma_unit.get('native_channels',{}).get('488_soma')
            if TH:TH={**TH,'acquisition_family':TH.get('acquisition_family') or p['profiles'].get('acquisition_family')}
            if TH and registered and supported:
                try:signal=TH_in_NeuN(somas,ss,soma_unit['grid'],srows,TH,all_masks=union if all_masks else None,boundary=boundary,positivity=p['profiles'].get('TH_positivity'))
                except (OSError,RouteError) as error:signal=dict(objects=[],state='MISSING',reason=getattr(error,'code',type(error).__name__))
                volumes={r['id']:r['context']['volume_um3'] for r in srows}
                for row in signal['objects']:row['neun_volume_um3']=volumes[row['neun_id']];row['TH_mask_available']='488_soma' in by
                summary['tables']['TH_in_NeuN']=write_rows(folder,'TH-in-NeuN',signal['objects']);summary['TH_signal_state']=signal['state'];summary['TH_signal_reason']=signal.get('reason');summary['TH_signal_numeric']=sum(bool(r['TH_fluorescence'].get('context')) for r in signal['objects'])
            else:summary['TH_signal_reason']='REGISTERED_TH_RAW_OR_COMMON_GEOMETRY_MISSING'
            if 'associations' in summary['tables'] or 'TH_in_NeuN' in summary['tables']:summary['state']='OBSERVED'
        summary['folder']=str(folder.relative_to(root));summary=sealed(summary);atomic_json(folder/'summary.json',summary);files=['summary.json']+[s['file'] for m in summary['tables'].values() for s in m['shards']];proof=commit(folder,files,binding=binding,kind='CROSS');out.append(summary)
    return sealed(dict(rows=out,expected=len(out),numeric=sum(r['state']=='OBSERVED' for r in out),scope='PER_SCENE_CROSS_CHANNEL_NOT_CELL_IDENTITY'))
