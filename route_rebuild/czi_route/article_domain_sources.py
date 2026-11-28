"""Resolve verified F02 files and historical definitions without guessing observation support."""
from collections import defaultdict
import gzip
from pathlib import Path

import numpy as np
import tifffile

from . import analysis_field_geometry as F
from .analysis_contracts import require, verify_sealed
from .analysis_field_inputs import _archived_rectangle
from .article_intake_artifacts import arrays
from .article_intake_io import document, loads, member
from .article_intake_tables import CHANNEL, table_rows
from .article_domain_math import row, key
from .article_domain_geometry import depth
from .core import file_hash, identity


def native_registrations(root, files, boundary=lambda:None):
    registrations = {}
    for name,ref in files.items():
        if '/tables/model_provenance-' in name:
            boundary()
            with member(root,ref['file']).open('rb') as stream:
                for line in stream:
                    row=loads(line)
                    key,native=row['unit_key'],row['native']
                    require(key not in registrations or registrations[key]==native,'ARTICLE_REFERENCE')
                    registrations[key]=native
    return registrations


def verified_rectangle(unit, native):
    if unit.get('support'):
        return False
    return _archived_rectangle(dict(scene_id=unit['scene'],grid=unit['grid'],
                                    observed_support_authority=unit['authority'],native=native))


class Inputs:
    def __init__(self, root, result, boundary=lambda:None):
        self.root=Path(root)
        self.result=result
        self.files=result['files']
        self.names={v['sha256']:k for k,v in self.files.items()}
        self.units=defaultdict(dict)
        self.tables=defaultdict(list)
        self.old_fields={}
        self.saved=defaultdict(list)
        self.native=native_registrations(root,self.files,boundary)
        self.native_core={}
        self.native_ids=defaultdict(list)
        self.native_object_tables=set()
        for u in document(self.path(result['ledger'])):
            self.units[u['animal'],u['scene']][u['target']]=u
        by_unit={u['unit']:(addr,t) for addr, part in self.units.items() for t,u in part.items()}
        for project in result['projects'].values():
            prefix='datasets/'+project['numeric_id']+'/'
            snap=document(self.path(prefix+'snapshot.json'))
            for kind in ('SUPPORTS','OBJECTS'):
                parts=snap['tables'].get(kind,{}).get('shards',[])
                if not parts or any(prefix+'tables/'+s['file'] not in self.files for s in parts):
                    continue
                if kind=='OBJECTS':
                    self.native_object_tables.add(project['numeric_id'])
                for shard in parts:
                    with self.path(prefix+'tables/'+shard['file']).open('rb') as stream:
                        for i,line in enumerate(stream):
                            if not i%1024:
                                boundary()
                            r=loads(line)
                            unit=r.get('unit_key') if kind=='SUPPORTS' else r.get('source_unit_key')
                            if unit not in by_unit:
                                continue
                            addr,t=by_unit[unit]
                            if kind=='SUPPORTS' and (r.get('domain'),r.get('filter'),r.get('depth'))==('CORE','ALL_IDS','OBSERVED_CORE'):
                                require(r['scene_id']==addr[1] and r['target']==t and unit not in self.native_core,'ARTICLE_REFERENCE')
                                self.native_core[unit]=r
                            if kind=='OBJECTS' and r.get('context',{}).get('anchor_xyz_um') is not None:
                                require(r['scene_id']==addr[1] and r['target']==t,'ARTICLE_REFERENCE')
                                self.native_ids[unit].append(dict(id=r['id'],anchor=r['context']['anchor_xyz_um'],
                                    centroid=r['context'].get('centroid_xyz_um'),complete=r['observed_complete'],source_key=r['object_key']))
        if result['tables']:
            for i,r in enumerate(table_rows(self.path('article-tables/field-domains.csv.gz'),'field-domains.csv.gz')):
                if not i%2048:
                    boundary()
                if r['qc']=='ALL_IDS' and r['donor_qc']=='ALL_IDS' and r['min_z']=='3':
                    self.tables[r['animal'],r['scene']].append(r)
        if result['archive']:
            self.old_pins=document(self.path('catalog/old-pair/sources.json'))['record']['source_pins']
            for r in document(self.path('catalog/old-pair/fields.json')):
                self.old_fields[r['animal'],r['scene'],r['target']]=r
            with gzip.open(self.path('catalog/old-pair/objects.jsonl.gz'),'rt') as stream:
                for i,line in enumerate(stream):
                    if not i%1024:
                        boundary()
                    r=loads(line)
                    self.saved[r['animal'],r['scene'],r['target']].append(dict(id=r['object_id'],
                        anchor=r['point'],centroid=None,complete=r['observed_complete'],source_key=r['key']))

    def path(self,name):
        return member(self.root,self.files[name]['file'])

    def array(self,u,role):
        sha=u['available'].get(role)
        if sha is None:
            return None
        name=self.names[sha]
        data=arrays(self.path(name),name,role,u)
        if role=='SUPPORT':
            return data.astype(bool,copy=False)
        require(data.dtype.itemsize<=4 or int(data.max())<=0xffffffff,'FIELD_LABELS')
        return data.astype(np.uint32,copy=False)

    def channel(self,u,*,read_labels=True):
        g=u['grid']
        unit=dict(target=u['target'],unit_key=u['unit'],scene_id=u['scene'],grid=g,
                  source_file_id=u['source_sha'],project_id=u['project_id'],generation_id=u['snapshot'],
                  observed_support_authority=u['authority'],native=self.native[u['unit']])
        support=self.array(u,'SUPPORT')
        if support is None and verified_rectangle(u,unit['native']):
            support=np.ones((len(g['context_source_z']),*g['shape_yx']),bool)
        labels=self.array(u,'3D') if read_labels else None
        c=F.Channel(unit,support,labels)
        F._validate(c)
        return c

    def evidence(self,k):
        units=self.units[k]
        first=next(iter(units.values()))
        require(all(u['grid']==first['grid'] and u['source_sha']==first['source_sha'] and
                    u['selector']==first['selector'] and u['capture']==first['capture']
                    for u in units.values()),'PHYSICAL_FRAME_MISMATCH')
        names={u.get('field_record') for u in units.values()}
        require(len(names)==1,'ARTICLE_FIELD_RECORD')
        name=names.pop()
        record=document(self.path(name),compressed=True) if name else None
        if record and not (record.get('frames') and all(c.get('volumes') and
                            all({'core','point','complete','id'}<=o.keys() for o in c['objects'])
                            for c in record['channels'].values())):
            record=None
        old={t:self.old_fields.get((*k,t)) for t in units}
        saved={}
        for t in units:
            if record:
                saved[t]=[dict(id=o['id'],anchor=o['point'],centroid=None,complete=o['complete'],
                               source_key=o.get('key')) for o in record['channels'][t]['objects']]
            elif old[t]:
                saved[t]=self.saved.get((*k,t),[])
            elif units[t]['snapshot'] in self.native_object_tables:
                saved[t]=self.native_ids.get(units[t]['unit'],[])
        return record,old,saved


def native_tissue(value,result,root):
    """Use the existing Analysis tissue profile without rewriting its historical address."""
    verify_sealed(value,'compass.analysis-tissue/1')
    require(value.get('authority') and value.get('uncertainty') is not None and
            value['kind'] in ('MAP','WHOLE_DOMAIN_TISSUE'),'ANALYSIS_TISSUE_AUTHORITY')
    ledger=document(member(root,result['files'][result['ledger']]['file']))
    selected={}
    for u in ledger:
        project=result['projects'][u['animal']]
        if value['project_id'] in (project['project_id'],project['source_project_id']):
            selected[u['scene']]=u
    require(selected and set(value['scenes'])<=set(selected),'ANALYSIS_TISSUE_BINDING')
    out={}
    for scene,u in selected.items():
        group=value['scenes'].get(scene)
        if value['kind']=='MAP' and group is None:
            continue
        item=dict(project_id=u['project_id'],scene=scene,source_sha=u['source_sha'],selector=u['selector'],
                  grid_sha256=identity(u['grid']),authority=value['authority'],uncertainty=value['uncertainty'],
                  profile_id=value['id'],kind=value['kind'])
        if group:
            reg=group.get('registration') or {}
            require(reg.get('source_file_id')==u['source_sha'] and reg.get('grid')==u['grid'] and
                    group['grid_sha256']==item['grid_sha256'],'ANALYSIS_TISSUE_BINDING')
            mask=group['mask']
            p=Path(mask['path'])
            require(p.is_file() and file_hash(p)==mask['sha256'],'ANALYSIS_TISSUE_BINDING')
            item.update(_path=p,sha256=mask['sha256'],kind='MAP_ZYX')
        out[item['project_id'],scene]=item
    return out

def optional_inputs(path, result, comparison, root):
    """An existing frozen P10 or a scoped bundle of tissue maps and a frozen P10."""
    from . import experiment_comparison as E
    from .experiment_p10 import validate_profile
    expected=(result.get('tables') or {}).get('guard')
    guard_ids=set(result.get('guards',[]))
    if expected:
        guard_ids.add(expected)
    require(len(guard_ids)<=1,'ARTICLE_GUARD_CHANGED')
    expected=next(iter(guard_ids),None)
    guard=None
    tissues={}
    footprints=[]
    if path:
        path=Path(path)
        value=document(path)
        if value.get('schema')=='compass.guard-reference/1':
            guard=value
        elif value.get('schema')=='compass.analysis-tissue/1':
            tissues=native_tissue(value,result,root)
        else:
            verify_sealed(value,'compass.article-domain-inputs/1')
            require(value['supplement']==result['id'],'ARTICLE_DOMAIN_INPUTS')
            guard=value.get('guard')
            footprints=value.get('footprints',[])
            for t in value.get('tissues',[]):
                address=t['project_id'],t['scene']
                require(address not in tissues and t['authority'] and t['uncertainty'] is not None,
                        'ANALYSIS_TISSUE_AUTHORITY')
                item=dict(t)
                if t['kind']!='WHOLE_DOMAIN_TISSUE':
                    p=member(path.parent,t['file'])
                    require(t['kind'] in ('MAP_ZYX','CONTOUR_YX') and file_hash(p)==t['sha256'],
                            'ANALYSIS_TISSUE_BINDING')
                    item['_path']=p
                tissues[address]=item
    if guard is None and 'common-profile-verified.json' in result['files']:
        g=result['files']['common-profile-verified.json']
        p=member(root,g['file'])
        require(file_hash(p)==g['sha256'],'EXPERIMENT_EXPORT_BYTES')
        candidate=document(p)
        if candidate.get('schema')=='compass.guard-reference/1' and candidate.get('automatic_method'):
            guard=candidate
    if guard is None:
        for ref in comparison.get('common_p10',{}).values():
            if ref['id']==expected or expected is None and len(comparison['common_p10'])==1:
                guard=E.load(root,ref,'compass.guard-reference/1')
                break
    if guard is None and expected:
        for ref in comparison.get('article_domain_results',{}).values():
            if ref['supplement']!=result['id']:
                continue
            previous=E.load(root,ref,'compass.article-domains/1')
            if previous['recipe']['guard']==expected and 'guard.json' in previous['files']:
                g=previous['files']['guard.json']
                p=member(root,g['file'])
                require(file_hash(p)==g['sha256'],'EXPERIMENT_EXPORT_BYTES')
                guard=document(p)
                break
    if guard:
        environments={document(member(root,result['files']['datasets/'+p['numeric_id']+'/snapshot.json']['file']))['environment']
                      for p in result['projects'].values()}
        require(environments=={guard['environment_kind']},'COMMON_P10_REFERENCE')
        validate_profile(guard,result['experiment_id'],guard['environment_kind'])
        require(expected is None or guard['id']==expected,'ARTICLE_GUARD_CHANGED')
    return guard,tissues,footprints


def tissue_map(item,u):
    if not item:
        return None
    g=u['grid']
    shape=(len(g['context_source_z']),*g['shape_yx'])
    require(item['project_id']==u['project_id'] and item['scene']==u['scene'] and
            item['source_sha']==u['source_sha'] and item['selector']==u['selector'] and
            item['grid_sha256']==identity(g),'ANALYSIS_TISSUE_BINDING')
    if item['kind']=='WHOLE_DOMAIN_TISSUE':
        return np.ones(shape,bool)
    path=item['_path']
    require(file_hash(path)==item['sha256'],'ANALYSIS_TISSUE_BINDING')
    with tifffile.TiffFile(path) as f:
        require(len(f.series)==1,'ANALYSIS_TISSUE_BINDING')
        series=f.series[0]
        is_2d=item['kind']=='CONTOUR_YX'
        require(series.axes==('YX' if is_2d else 'ZYX') and
                series.shape==(shape[1:] if is_2d else shape) and series.dtype.kind in 'bui',
                'ANALYSIS_TISSUE_BINDING')
        data=series.asarray()
    require(np.isin(data,[0,1]).all(),'ANALYSIS_TISSUE_BINDING')
    if is_2d:
        require(item.get('transfer')=='CONSTANT_REGISTERED_CONTOUR' and item.get('z_evidence') and
                item.get('source_z')==g['context_source_z'],'TISSUE_Z_MODEL_REQUIRED')
        return np.broadcast_to(data.astype(bool),shape)
    return data.astype(bool,copy=False)


def archived_rows(lines,grid,depth_model):
    result={}
    h=depth(grid)
    for a in lines:
        domain={'GEOMETRIC':'GEOMETRY','DONOR_MASK':'DONOR_UNION','DONOR_FRAME':'DONOR_FRAME',
                'TISSUE':'TISSUE'}[a['domain']]
        z={'whole':'D','inner':'I','edge':'E'}[a['zone']]
        def num(k,typ=float):
            return typ(a[k]) if a[k]!='' else None
        n,v,c=num('N',int),num('V_um3'),num('complete_objects',int)
        factor=num('factor40')
        if domain!='DONOR_FRAME':
            require(np.isclose(factor,40/h,rtol=1e-10),'ARTICLE_DEPTH')
        for region,k in [(z,num('independent_frame_factor40') if domain=='DONOR_FRAME' else factor)]+([('I_FRAME',num('independent_frame_factor40'))]
                                      if z=='I' and domain=='GEOMETRY' else []):
            r=row(CHANNEL[a['channel']],region,domain,n,v,c,40/k if k else None,
                  source='F02_FIELD_TABLE',reason=a['state'],depth_model=depth_model)
            result[key(r)]=r
    return result
def sampling(units, footprints):
    """Flag duplicate physical sampling only within a registered animal/section frame."""
    grouped=defaultdict(list)
    result={k:dict(status='SPATIAL_PLACEMENT_UNKNOWN',overlaps=[]) for k in units}
    lookup={(next(iter(v.values()))['project_id'],k[1]):k for k,v in units.items()}
    seen=set()
    for f in footprints:
        k=lookup.get((f['project_id'],f['scene']))
        require(k is not None and k not in seen,'ARTICLE_FIELD_PLACEMENT')
        seen.add(k)
        u=next(iter(units[k].values()))
        xy=np.array(f['bounds_xy_um'],dtype=float)
        g=u['grid']
        require(f['source_sha']==u['source_sha'] and f['selector']==u['selector'] and
                f['grid_sha256']==identity(g) and f['section'] and f['frame_id'] and f['authority'] and
                xy.shape==(2,2) and np.isfinite(xy).all() and np.all(xy[1]>xy[0]) and
                np.allclose(xy[1]-xy[0],np.array(g['shape_yx'][::-1])*g['spacing_zyx_um'][2:0:-1],
                            rtol=1e-8,atol=1e-8),'ARTICLE_FIELD_PLACEMENT')
        grouped[k[0],f['section'],f['frame_id']].append((k,xy))
        result[k]['status']='NO_OVERLAP_AMONG_REGISTERED_FIELDS'
    for group in grouped.values():
        for i,(k,a) in enumerate(group):
            for other,b in group[:i]:
                area=float(np.prod(np.maximum(0,np.minimum(a[1],b[1])-np.maximum(a[0],b[0]))))
                if area>0:
                    for src,dst in ((k,other),(other,k)):
                        result[src]['status']='OVERLAPPING_FOOTPRINTS'
                        result[src]['overlaps'].append(dict(scene=dst[1],area_um2=area))
    return result
