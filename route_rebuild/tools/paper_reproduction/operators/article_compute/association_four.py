"""Describe overlaps of native-aligned, complete objects using the published SRC-021 cutoffs."""
from study_inputs import study_value
from pathlib import Path
from collections import defaultdict,Counter
from concurrent.futures import ProcessPoolExecutor
import csv,gzip,json,sys
import numpy as np
import tifffile
from czi_route.core import TARGETS,atomic_json,file_hash

def read(p):return json.loads(p.read_bytes())
def matrix(left,right,n,m):
    hit=(left>0)&(right>0)
    return np.bincount(left[hit].astype(np.int64)*m+right[hit],minlength=n*m).reshape(n,m)
def second(v):
    return np.partition(v,-2)[-2] if len(v)>1 else 0
def match(mat,i,reverse):
    vec=mat[i];j=int(np.argmax(vec));v=vec[j]
    if v==0:return 'zero',None
    if v<.30:return 'weak',None
    if int(np.argmax(reverse[j]))!=i or v-max(second(vec),second(reverse[j]))<.10:return 'ambiguous',None
    return 'qualified',j
def enclosed(v,n,anchor):
    j=int(np.argmax(v))
    if v[j]==0:return 'zero',None
    if v[j]/n<.50 or anchor!=j:return 'weak',None
    if (v[j]-second(v))/n<.10:return 'ambiguous',None
    return 'qualified',j
def job(args):
    run,animal,s,meta,root,archive,branch=args
    path=root/animal/(s+'.json.gz')
    proofs=list((root/animal).glob(s+'*.receipt.json'))
    if len(proofs)!=1:raise ValueError('Expected one measured-field receipt for '+s)
    receipt=read(proofs[0])
    assert file_hash(path)==receipt['sha256']
    out=run/'association-fields'/branch/animal/(s+'.json');out.parent.mkdir(parents=True,exist_ok=True)
    operator=file_hash(Path(__file__))
    if out.is_file():
        cached=read(out)
        equivalence=run/'receipts/association-operator-equivalence.json'
        proof=read(equivalence) if equivalence.is_file() else {}
        previous=proof.get('source')==cached.get('operator') and proof.get('equivalent_to')==operator
        if cached.get('measurement_sha256')==receipt['sha256'] and (cached.get('operator')==operator or previous):
            return str(out)
    src=[];labels=[];maps=[];sizes=[]
    for t in TARGETS:
        if archive:
            ref=meta[t]['label'];f=Path(ref['path']) if animal!=study_value('association_four.l47c64') else run/'catalog/old-pair'/(ref['sha256']+'.tif')
            assert file_hash(f)==ref['sha256'];lab=tifffile.imread(f);src.append(ref['sha256'])
        else:
            if root.parent.name=='extra-biology':
                u=run/'extra-units'/branch/s/t;proof=read(u/'result.json')['mask_sha256']
            else:
                u=run/'common/units'/meta[t]['key'];proof=read(u/'result.json')['masks_sha256']
            assert file_hash(u/'masks.npz')==proof;src.append(proof)
            with np.load(u/'masks.npz',allow_pickle=False) as f:lab=f['labels3D']
        ids=np.unique(lab);ids=np.union1d(ids,[0]);idx=np.searchsorted(ids,lab).astype(np.int32)
        maps.append({int(k):i for i,k in enumerate(ids)});labels.append(idx);sizes.append(np.bincount(idx.ravel(),minlength=len(ids)))
    with gzip.open(path,'rt') as f:d=json.load(f)
    objs=[{maps[j][o['id']]:o for o in d['channels'][t]['objects']} for j,t in enumerate(TARGETS)]
    assert all(v.shape==labels[0].shape for v in labels)
    th,neu,dapi=labels
    intersections=[matrix(th,neu,len(sizes[0]),len(sizes[1])),matrix(dapi,th,len(sizes[2]),len(sizes[0])),matrix(dapi,neu,len(sizes[2]),len(sizes[1]))]
    tn,dt,dn=intersections;den=sizes[0][:,None]+sizes[1][None,:]-tn
    iou=np.divide(tn,den,out=np.zeros(tn.shape),where=den>0)
    bad=[[k for k,o in ch.items() if 'TRUE' in o['rules'].values()] for ch in objs]
    rows=[]
    for stage,strict,drop in [('all_anchors_all_partners',False,False),('strict_anchors_all_partners',True,False),('strict_anchors_qc_partners',True,True)]:
        sim=iou.copy();a=dt.copy();b=dn.copy()
        if drop:
            sim[bad[0],:]=0;sim[:,bad[1]]=0;a[:,bad[0]]=0;b[:,bad[1]]=0
        for zone in ('whole','inner','edge'):
            keep=[{k for k,o in ch.items() if o['complete'] and o['core'] and (not strict or k not in bad[j])
                   and (zone=='whole' or o['inner']==(zone=='inner'))} for j,ch in enumerate(objs)]
            volume=(d['frames']['whole']['volume_um3'] if zone=='whole' else d['frames']['inner']['volume_um3']
                    if zone=='inner' else d['frames']['whole']['volume_um3']-d['frames']['inner']['volume_um3'])
            metrics=defaultdict(Counter);eligible=defaultdict(int);qualified={}
            for ch,name,mat in [(0,'TH_to_NeuN',sim),(1,'NeuN_to_TH',sim.T)]:
                eligible[name]=len(keep[ch]);qualified[ch]=set()
                for k in keep[ch]:
                    state,j=match(mat,k,mat.T)
                    metrics[name][state]+=1
                    if j is not None:qualified[ch].add(k)
            nper=Counter()
            for k in keep[2]:
                o=objs[2][k];sa=[]
                for ch,mat,name in [(0,a,'DAPI_to_TH'),(1,b,'DAPI_to_NeuN')]:
                    own=maps[ch].get(o['at_anchor'].get(TARGETS[ch]),0)
                    state,partner=enclosed(mat[k],sizes[2][k],own)
                    metrics[name][state]+=1;sa.append(state)
                    if ch==1 and partner is not None:nper[partner]+=1
                comb='zero_both' if sa==['zero','zero'] else 'qualified_both' if sa==['qualified','qualified'] else 'qualified_only_TH' if sa[0]=='qualified' else 'qualified_only_NeuN' if sa[1]=='qualified' else 'neither_qualified_but_overlap'
                metrics['DAPI_both'][comb]+=1
            for name in ['DAPI_to_TH','DAPI_to_NeuN','DAPI_both']:eligible[name]=len(keep[2])
            for k in keep[1]:
                n=nper[k];metrics['NeuN_number_of_DAPI']['0' if n==0 else '1' if n==1 else 'multiple']+=1
                metrics['NeuN_TH_and_one_DAPI']['yes' if k in qualified[1] and n==1 else 'no']+=1
            for name in ('NeuN_number_of_DAPI','NeuN_TH_and_one_DAPI'):eligible[name]=len(keep[1])
            for name,total in eligible.items():
                states=(('zero_both','qualified_both','qualified_only_TH','qualified_only_NeuN','neither_qualified_but_overlap') if name=='DAPI_both'
                        else ('0','1','multiple') if name=='NeuN_number_of_DAPI' else ('yes','no') if name=='NeuN_TH_and_one_DAPI' else ('qualified','weak','ambiguous','zero'))
                assert sum(metrics[name].values())==total
                for st in states:rows.append(dict(animal=animal,scene=s,czi=d['source_sha256'],zone=zone,stage=stage,measure=name,state=st,
                    n=metrics[name][st],denominator=total,volume_um3=volume))
    atomic_json(out,dict(mask_sha256=src,measurement_sha256=receipt['sha256'],operator=operator,rows=rows))
    return str(out)

def main(run,branch='LOCAL',expand=False):
    by=defaultdict(dict)
    cat=read(run/('catalog/catalog.json' if branch=='LOCAL' else 'common/plan.json'))
    for row in (cat if branch=='LOCAL' else cat['roster']):by[row['animal'],row['scene']][row['target']]=row
    base=run/('biology' if branch=='LOCAL' else 'common/biology')
    tasks=[(run,a,s,v,base,branch=='LOCAL',branch) for (a,s),v in by.items()]
    if expand:
        accepted={r['scene'] for r in read(run/'extra-scoring/eligible-fields.json')['fields'] if r['eligible']}
        for v in read(run/'extra-prepared/roster.json')['rows']:
            if v['scene'] not in accepted:continue
            tasks.append((run,study_value('association_four.l117c30'),v['scene'],{},run/'extra-biology'/branch,False,branch))
    aggregate=defaultdict(Counter);hashes={}
    with ProcessPoolExecutor(5) as pool:
        for name in pool.map(job,tasks):
            path=Path(name);hashes[path.parent.name+'/'+path.name]=file_hash(path)
            for r in read(path)['rows']:
                x=aggregate[tuple(r[k] for k in ('animal','zone','stage','measure','state'))]
                x['n']+=r['n'];x['denom']+=r['denominator'];x['volume_um3']+=r['volume_um3'];x['fields']+=1
    out=run/'association-fields'/branch/str(len(tasks));out.mkdir(exist_ok=True)
    with (out/'animals.csv').open('w',newline='') as f:
        w=csv.writer(f);w.writerow(['animal','zone','stage','measure','state','fields','n','n_anchor','volume_um3','fraction','density_mm3'])
        for keys,v in sorted(aggregate.items()):
            w.writerow([*keys,v['fields'],v['n'],v['denom'],v['volume_um3'],v['n']/v['denom'] if v['denom'] else None,v['n']*1e9/v['volume_um3'] if v['volume_um3'] else None])
    atomic_json(out/'receipt.json',dict(fields=len(hashes),masks_and_measurements=hashes,sha256=file_hash(out/'animals.csv'),branch=branch,
                valid_domain='ACQUIRED_CONTEXT_MASK_OVERLAPS_COMPLETE_CORE_ANCHORS',estimates='GEOMETRIC_PARTNERSHIPS'))
if __name__=='__main__':main(Path(sys.argv[1]),sys.argv[2] if len(sys.argv)>2 else 'LOCAL','--expand' in sys.argv)
