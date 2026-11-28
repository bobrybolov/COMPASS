"""Inventory real section maps and the evidence needed for a tissue-only denominator."""
from study_inputs import study_value
from pathlib import Path
import argparse,csv,gzip,json,zipfile
from collections import Counter
from xml.etree import ElementTree as ET
from window_publish import table,checksum,read,WEEKS

def main(run,paper):
    archive=Path(study_value('tissue_inventory.l9c17'))
    rowset=list(csv.DictReader((run/'article-tables/animal-domains.csv').open()))
    rows=[];details=[]
    for animal in WEEKS:
        name=animal if animal!=study_value('tissue_inventory.l13c31') else study_value('tissue_inventory.l13c47')
        store=archive/'abba'/animal
        files=list(store.glob('mapping*/**/mapped_rois.csv'))
        for f in files:
            with f.open() as stream:r=list(csv.DictReader(stream))
            assert r and {'Name','ROI_WKT','Bin'}<=set(r[0])
            details.append(dict(animal=animal,kind='MAPPED_FIELD_FOOTPRINTS_AND_SAMPLING_BINS',
                path=str(f),sha256=checksum(f),rows=len(r),registration_to_native_z='NO_TISSUE_CLASS_OR_Z_ASSIGNMENT'))
        abba=archive/(name+'.abba')
        with zipfile.ZipFile(abba) as z:
            cfg=json.loads(z.read('state.json'))
            assert 'slices_state_list' in cfg
            details.append(dict(animal=animal,kind='ATLAS_SLICE_REGISTRATION',path=str(abba),sha256=checksum(abba),
                rows=len(cfg['slices_state_list']),registration_to_native_z='NO_REGISTERED_TISSUE_MASK_PER_63X_Z'))
        tissue=[x for x in rowset if x['animal']==animal and x['domain']=='TISSUE']
        g=[x for x in rowset if x['animal']==animal and x['domain']=='GEOMETRIC']
        assert tissue and g and all(r['fields_observed']=='0' and not r['density_mm3'] for r in tissue)
        original=archive/'Originals'/animal
        panoramas=[p for p in original.glob('**/*') if p.is_file() and 'pano' in p.name.lower() and p.suffix.lower()=='.czi' and not p.name.startswith('._')]
        rows.append(dict(animal=animal,registered_fields=max(int(x['fields_observed']) for x in g),
                    fields_with_bound_tissue_mask=0,panorama_CZI=len(panoramas),mapped_ROI_tables=len(files),
                    z_spread_authority='MISSING',tissue_density=None,reason='NO_NATIVE_TISSUE_VERSUS_VOID_SUPPORT',
                    same_subset_geometry_vs_tissue='NO_PAIRED_FIELDS'))
    export=Path(study_value('tissue_inventory.l36c16'))
    for f in sorted(export.glob(study_value('tissue_inventory.l37c32'))):
        if f.name in ('FILES.json','EXTERNAL_PACKAGE_BINDING.json','ZIP_VERIFICATION.json'):
            details.append(dict(animal=study_value('tissue_inventory.l39c39'),kind='LOW_MAGNIFICATION_REGISTRATION_OR_IMAGE_PACKAGE',
               path=str(f),sha256=checksum(f),rows=None,registration_to_native_z='NO_FROZEN_63X_TISSUE_VOLUME_OR_RULE_TO_EXTEND_IN_Z'))
    out=paper/'07_tables/data/four_tissue_support';out.mkdir(exist_ok=True,parents=True)
    table(out/'coverage.csv',rows);table(out/'spatial-archives.csv',details)
    (out/'receipt.json').write_text(json.dumps(dict(registered=study_value('tissue_inventory.l43c63'),tissue_observed=0,inspected=len(details),
          areas_measured='GEOMETRIC_CORE_AND_MASK_SUPPORT',files={p.name:checksum(p) for p in out.glob('*.csv')}),indent=2)+'\n')
def expand(run,paper,scoring):
    base=paper/'07_tables/data/four_tissue_support'
    old=read(base/'receipt.json')
    assert all(checksum(base/k)==v for k,v in old['files'].items())
    result=read(scoring/'complete.json')
    fields=scoring/'eligible-fields.json'
    assert checksum(fields)==result['eligible_fields_sha256']
    roster={r['scene']:r for r in read(fields)['fields'] if r['eligible']}
    baseline={(r['animal'],r['scene']) for r in read(run/'catalog/catalog.json')}
    assert len(baseline)==old['registered'] and all((study_value('tissue_inventory.l54c53'),s) not in baseline for s in roster)
    items=[]
    for p in sorted((run/'extra-czi').glob('*.intake.json')):
        admitted=read(p)
        f=admitted['file']
        assert {c['target'] for c in f['channels']}=={'488_soma','647_soma','DAPI_nucleus'} and len(f['channels'])==3
        for scene in admitted['scenes']:
            s=scene['id']
            if s not in roster:continue
            assert scene['source_sha256']==f['content_sha256']==roster[s]['source'] and not scene['errors']
            items.append(dict(scene=s,source_sha256=f['content_sha256'],S=scene['selectors']['S'],
                              native_z=len(scene['source_z']),intake_sha256=checksum(p),
                              native_channels=len(f['channels']),tissue_support='NO_BOUND_NATIVE_TISSUE_MASK',
                              registration_scope='SAME_ANIMAL_AND_SPATIAL_ARCHIVES_AS_ORIGINAL_159_FIELDS'))
    assert len(items)==len({i['scene'] for i in items})==len(roster)
    total=old['registered']+len(items)
    out=paper/'07_tables/data'/('four_tissue_support_'+str(total));out.mkdir(exist_ok=True)
    with (base/'coverage.csv').open() as stream:rows=list(csv.DictReader(stream))
    for r in rows:
        if r['animal']==study_value('tissue_inventory.l73c24'):r['registered_fields']=int(r['registered_fields'])+len(items)
    assert sum(int(r['registered_fields']) for r in rows)==total
    table(out/'coverage.csv',rows);table(out/'additional-fields.csv',items)
    (out/'receipt.json').write_text(json.dumps(dict(registered=total,tissue_observed=old['tissue_observed'],
            original_spatial_audit_sha256=checksum(base/'receipt.json'),extra_eligibility_sha256=checksum(fields),
            files={n:checksum(out/n) for n in ('coverage.csv','additional-fields.csv')}),indent=2)+'\n')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);p.add_argument('paper',type=Path);p.add_argument('--scoring',type=Path)
    a=p.parse_args()
    if a.scoring:expand(a.run,a.paper,a.scoring)
    else:main(a.run,a.paper)
