"""Prepare W from the same rc3 P05 operator for the two passport CZI."""
from study_inputs import study_value
from pathlib import Path
import argparse
import sys,time
from types import SimpleNamespace

from czi_route.core import TARGETS,atomic_json,file_hash
from czi_route.geometry import physical_grid
from czi_route.czi import assert_source
from intake import read,SOURCE
from czi_route.server.qualification import code_identity
import window_evidence as windows

PROJECT=study_value('extra_prepare.l14c8')
ORIGINAL=Path(study_value('extra_prepare.l15c14'))

def main(run):
    from czi_route.server.qualification import code_identity
    if code_identity()!=SOURCE:raise ValueError('COMPASS revision changed')
    from continue_week import scene_inputs
    from preprepare_week import release_staging
    job=SimpleNamespace(pid=PROJECT,deadline=read(run/'receipts/lease.json')['unix_deadline']-180)
    catalog=read(run/'catalog/catalog.json')
    roster=[];stage=run/'extra-prepared';stage.mkdir(exist_ok=True)
    for name,(sha,expected) in windows.EXTRA.items():
        intake=run/'extra-czi'/((name if '_63x' in name else name.replace('.czi','_63x.czi'))+'.intake.json')
        path=run/study_value('extra_prepare.l27c17')/(sha+'.json')
        while not path.with_suffix('.receipt.json').exists():
            if time.time()+study_value('extra_prepare.l29c27')>=job.deadline: raise TimeoutError('Lease')
            time.sleep(15)
        receipt=read(path.with_suffix('.receipt.json'))
        if file_hash(path)!=receipt['sha256'] or receipt['scenes']!=expected:raise ValueError('Incomplete extra Z selection')
        wfields=read(path)['rows'];package=read(intake);file=package['file']
        assert_source(file)
        if file['content_sha256']!=sha or file_hash(Path(file['path']))!=sha or any(c['source_sha']==sha for c in catalog):raise ValueError('Duplicate or changed source')
        scenes={s['id']:s for s in package['scenes']}
        for item in wfields:
            if item['status']!='OBSERVED':continue
            s=scenes[item['scene']];sid=s['id']; y,x=s['shape_yx']
            sx,sy,dz=s['spacing_xyz_um']
            spacing=[dz,*physical_grid((y,x),(sy,sx))['target_spacing_yx_um']]
            z=item['window']['chosen']
            window=dict(schema='czi-route.window/1',scene_key=sid,source_sha256=sha,source_z=z,
                        processing_source_z=[v for v in s['source_z'] if z[0]-2<=v<=z[-1]+2],
                        full_observed_context_z=s['source_z'],method=item['window']['method'],
                        state=item['window']['state'],scientific_qualification=False)
            records=[dict(kind=k,id=key,value=v) for k,key,v in [('file',file['id'],file),('scene',sid,s),('window',sid,window)]]
            snapshot=dict(project_id=PROJECT,biological_n=1,records=records)
            index={(r['kind'],r['id']):r['value'] for r in records}
            if time.time()+study_value('extra_prepare.l50c27')>job.deadline:raise TimeoutError('Lease')
            scene_inputs(job,snapshot,index,sid,stage,spacing)
            release_staging(stage,sid)
            prepared=stage/'preparation-evidence'/(sid+'.verified.json')
            roster.append(dict(scene=sid,source=sha,selectors=s['selectors'],core_z=z,observed_z=s['source_z'],
                        work=str(stage/'W'/sid),proof_sha256=file_hash(prepared),source_file=name,
                        intake=str(intake),spacing=spacing,window_sha256=receipt['sha256']))
            atomic_json(stage/'progress.json',dict(completed=len(roster),scene=sid))
            print(sid,flush=True)
    if len({(r['source'],str(sorted(r['selectors'].items()))) for r in roster})!=len(roster):
        raise ValueError('Duplicate physical addresses')
    atomic_json(stage/'roster.json',dict(project_id=PROJECT,rows=roster,fields=len(roster),existing=study_value('extra_prepare.l61c100')))
if __name__=='__main__':main(Path(sys.argv[1]))
