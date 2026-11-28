"""Compare exact shell membership and complete native measurements to the rc3 operator."""
from study_inputs import study_value
from pathlib import Path
import sys,time
import numpy as np
import czi_route.measurement_background as reference
from czi_route.core import TARGETS, atomic_json,file_hash
from czi_route.analysis_native import NativeReader, Transfer
from article_distances import shell_distances
from article_background import measure_background
import biology_fields as f

def verify(run):
    f.initialize(run)
    test=[]
    rng=np.random.default_rng(42)
    for ratio in (1.,2.,study_value('verify_background.l16c24')/512,1.253):
        pitch=np.array([2.5,.09,.091]); half=pitch*np.array([1.,ratio,ratio])/2
        for _ in range(4):
            filled=rng.random((3,study_value('verify_background.l19c33'),study_value('verify_background.l19c36')))<.27
            origin=np.array([.153,1.1,-2.585])
            c=origin+(np.argwhere(filled)+.5)*(2*half)
            first=np.array([-2,-3,-3]);last=np.array([4,14,16])
            where=np.indices(tuple(last-first+1)).reshape(3,-1).T
            q=origin+(first+where+.5)*pitch
            true=reference.distance_to_cuboids(q,c,half)
            rin=float(true[len(true)//3]);rout=float(true.max()*.8)
            candidate=shell_distances(c,half,pitch,origin,first,last,rin,rout,reference.distance_to_cuboids).ravel()
            if not np.array_equal((true>=rin)&(true<rout),(candidate>=rin)&(candidate<rout)):
                raise ValueError('Shell membership changes')
            test.append(dict(ratio=ratio,midpoints=len(true)))
    samples=[]
    for dim in (512,1024,study_value('verify_background.l32c25')):
        sc=next(s for s,d in f.WEEKS[study_value('verify_background.l33c37')].items() if d[TARGETS[0]]['native']['scene']['shape_yx'][0]==dim)
        g=f.WEEKS[study_value('verify_background.l34c18')][sc]
        ar={t:f.analysis_sources.load_unit(u) for t,u in g.items()};union=np.logical_or.reduce([v[0]>0 for v in ar.values()])
        for t,u in g.items():
            _,objects=f.analysis.read_unit(f.STUDIES[study_value('verify_background.l37c53')][0],u,objects=True)
            if not objects:continue
            labels,support=ar[t];native,_=f.bound_native(u['native'])
            with NativeReader(native) as reader:
                transfer=Transfer(u['grid'],labels.shape,reader)
                for o in sorted(objects,key=lambda o:o['context']['volume_um3'])[:2]:
                    args=labels,support,u['grid'],o,reader,transfer,union
                    start=time.monotonic();old=reference.measure_background(*args);middle=time.monotonic()
                    new=measure_background(*args);end=time.monotonic()
                    if old!=new:raise ValueError((dim,t,o['id'],old,new))
                    samples.append(dict(shape=dim,scene=sc,target=t,id=o['id'],state=new['state'],coverage=new.get('coverage'),
                                        old_seconds=middle-start,new_seconds=end-middle))
    names=('article_distances.py','article_background.py','biology_fields.py')
    value=dict(state='VERIFIED_IDENTICAL_TEST_MEMBERSHIP_AND_NATIVE_STATISTICS',samples=samples,synthetic=test,
               original=file_hash(Path(reference.__file__)),sources={n:file_hash(run/n) for n in names})
    atomic_json(run/'receipts/background-parity.json',value)
if __name__=='__main__':verify(Path(sys.argv[1]))
