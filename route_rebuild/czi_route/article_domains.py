"""F03 numerical addendum. Publish only a complete, addressed field book."""
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from . import article_intake as intake, experiment_comparison as E
from .analysis_contracts import require, sealed
from .article_domain_field import field
from .article_domain_math import Exposure, FORMULA
from .article_domain_sources import Inputs, optional_inputs
from .article_intake_io import Store, member, loads
from .core import canonical, file_hash, identity

SCHEMA='compass.article-domains/1'
FOLDER='article-domains'


def write_entry(z,name,data):
    info=ZipInfo(name,(1980,1,1,0,0,0))
    info.compress_type=ZIP_DEFLATED
    info.external_attr=0o600<<16
    z.writestr(info,canonical(data))


def implementation():
    import numpy
    import scipy
    modules=('article_domain_geometry','article_domain_math','article_domain_field','article_domain_sources',
             'article_domains','analysis_field_geometry','analysis_domains','experiment_check_geometry',
             'analysis_dataset_math','experiment_measurement_math','measurement_guard')
    return dict(source=identity({n:file_hash(Path(__file__).with_name(n+'.py')) for n in modules}),
                numpy=numpy.__version__,scipy=scipy.__version__)


def register(root, ref, *, expected, input_path=None, depth_model=True, boundary=lambda:None,
             progress=lambda n,total,label:None):
    root=Path(root)
    require(not (root/'PORTABLE.json').exists(),'EXPERIMENT_READ_ONLY_REPLICA')
    base,state=E.inspection_context(root)
    require(tuple(expected)==E.revisions(base,state),'ARTICLE_REVISION')
    src=intake.open_result(root,ref,boundary=boundary,comparison=state)
    guard,tissues,footprints=optional_inputs(input_path,src,state,root)
    model=bool(depth_model)
    sources=[{k:v for k,v in item.items() if k!='_path'} for _,item in sorted(tissues.items())]
    opts=dict(supplement=src['id'],formula=FORMULA,implementation=implementation(),guard=guard['id'] if guard else None,
              tissue_sources=sources,footprints=sorted(footprints,key=lambda f:(f['project_id'],f['scene'])),constant_occupancy=model)
    for previous in state.get('article_domain_results',{}).values():
        if previous['recipe']==identity(opts):
            return previous,open_result(root,previous,comparison=state)
    inputs=Inputs(root,src,boundary)
    require(set(tissues)<={(u['project_id'],u['scene']) for v in inputs.units.values() for u in v.values()},
            'ANALYSIS_TISSUE_BINDING')
    from .article_domain_sources import sampling
    placements=sampling(inputs.units,footprints)
    fields=sorted(inputs.units)
    folder=intake.staging(root)
    folder.mkdir(exist_ok=True,parents=True)
    with TemporaryDirectory(dir=folder,prefix='.field-book-') as tmp:
        book=Path(tmp)/'fields.zip'
        index=[]
        stats=defaultdict(Exposure)
        counts=defaultdict(int)
        field_numbers=defaultdict(int)
        with ZipFile(book,'w',allowZip64=True) as out:
            for n,address in enumerate(fields):
                boundary()
                f=field(inputs,address,guard,tissues,model)
                f['sampling']=placements[address]
                a,s=address
                name=f'fields/{n:06d}.json'
                write_entry(out,name,f)
                index.append(dict(animal=a,scene=s,project=f['project'],source=f['source'],selectors=f['selectors'],
                                  file=name,mask_targets=f['mask_targets'],sampling=f['sampling']['status']))
                field_numbers[a]+=1
                stats[a].add(f)
                counts['compared_rows']+=f['compared']
                counts['differences']+=len(f['differences'])
                counts['legacy_units']+=len(f['legacy'])
                counts['pair_fields']+=int(any(p['rows'] is not None for p in f['pairs']))
                counts['pair_rows_core']+=sum(len(p['rows'] or []) for p in f['pairs'] if p['region']=='D')
                progress(n+1,len(fields),a+' / '+s)
            summary={a:g.finish(field_numbers[a]) for a,g in sorted(stats.items())}
            write_entry(out,'projects.json',summary)
            write_entry(out,'project-pairs.json',{a:g.pairs(field_numbers[a]) for a,g in sorted(stats.items())})
            write_entry(out,'index.json',index)
        boundary()
        store=Store(root,boundary)
        store.add(book.parent,book.name)
        if guard:
            store.data('guard.json',guard)
        for item in tissues.values():
            if '_path' in item:
                name='tissue/'+item['sha256']
                if name not in store.files:
                    p=item['_path']
                    with p.open('rb') as stream:
                        store.put(name,stream,p.stat().st_size,item['sha256'])
        payload=sealed(dict(schema=SCHEMA,experiment_id=src['experiment_id'],supplement=src['id'],recipe=opts,
             fields=len(index),projects=src['projects'],counts=dict(counts),files=store.files,
             sampling='SUM_OF_FIELD_EXPOSURES',scientific_qualification=False))
        boundary()
        def attach(current,draft):
            require(current['experiment_id']==payload['experiment_id'] and
                    draft['article_supplements'].get(src['id'])==ref,'ARTICLE_REFERENCE')
            new=E.store(root,FOLDER,payload)
            new.update(supplement=src['id'],recipe=identity(opts))
            draft.setdefault('article_domain_results',{})[payload['id']]=new
            draft.setdefault('article_domain_heads',{})[src['id']]=payload['id']
        updated=E.update(root,expected,attach)
        return updated['article_domain_results'][payload['id']],payload


def open_result(root,ref,*,comparison=None,verify_files=True):
    require(ref['file']==FOLDER+'/'+ref['id']+'.json','ARTICLE_REFERENCE')
    if comparison is None:
        _,comparison=E.inspection_context(root)
    v=E.load(root,ref,SCHEMA)
    require(comparison.get('article_domain_results',{}).get(v['id'])==ref and
            ref['supplement']==v['supplement'] and v['supplement'] in comparison['article_supplements'] and
            v['experiment_id']==comparison['experiment_id'] and ref['recipe']==identity(v['recipe']),
            'ARTICLE_REFERENCE')
    if verify_files:
        for f in v['files'].values():
            require(f['file']=='objects/'+f['sha256'],'ARTICLE_REFERENCE')
            p=member(root,f['file'])
            require(p.is_file() and p.stat().st_size==f['bytes'] and file_hash(p)==f['sha256'],'EXPERIMENT_EXPORT_BYTES')
    return v


class Reader:
    def __init__(self,root,result):
        self.root=Path(root)
        self.result=result
        self.path=member(root,result['files']['fields.zip']['file'])
        self.index=self.read('index.json')
        self.projects=self.read('projects.json')
        with ZipFile(self.path) as book:
            self.pairs=loads(book.read('project-pairs.json')) if 'project-pairs.json' in book.namelist() else {}
        self.by_field={(r['animal'],r['scene']):r for r in self.index}
        require(len(self.by_field)==len(self.index)==result['fields'],'ARTICLE_FIELD_RECORD')

    def read(self,name):
        with ZipFile(self.path) as book:
            with book.open(name) as stream:
                return loads(stream.read())

    def field(self,a,s):
        entry=self.by_field[a,s]
        value=self.read(entry['file'])
        require((value['animal'],value['scene'],value['source'],value['selectors'])==
                (a,s,entry['source'],entry['selectors']),'ARTICLE_FIELD_RECORD')
        return value

    def mask(self,address,target):
        from .article_intake_io import document
        from .article_intake_artifacts import arrays
        _,state=E.inspection_context(self.root)
        ref=state['article_supplements'][self.result['supplement']]
        src=intake.open_result(self.root,ref,files=False,comparison=state)
        ledger=member(self.root,src['files'][src['ledger']]['file'])
        require(file_hash(ledger)==src['files'][src['ledger']]['sha256'],'EXPERIMENT_EXPORT_BYTES')
        u=next(u for u in document(ledger) if (u['animal'],u['scene'],u['target'])==(*address,target))
        sha=u['available'].get('3D')
        require(sha is not None,'ARTICLE_MASK_MISSING')
        name,r=next((k,v) for k,v in src['files'].items() if v['sha256']==sha)
        p=member(self.root,r['file'])
        require(file_hash(p)==sha,'EXPERIMENT_EXPORT_BYTES')
        return arrays(p,name,'3D',u),u['grid']
