"""Exact frozen contributions, with verified legacy recovery and bounded mask reads."""
from contextlib import ExitStack
from pathlib import Path
import math
import numpy as np

from . import experiment_analysis_binding as B, experiment_comparison_metrics as Legacy
from .analysis_contracts import check_binding, identity, require, RouteError
from .analysis_dataset_math import number
from .analysis_scenario_metrics import _raw_fields, SCALABLE
from . import experiment_measurement_math as N


class Evidence:
    def __init__(self,path,binding,*,locators=None):
        self.path=path;self.binding=binding;self.cache={};self.recovery={};self.stack=ExitStack();self.legacy=None;self.compact={}
        self.locators=locators or {}

    def close(self):self.stack.close()

    def table(self,name,namespace='DATASET'):
        key=namespace,name
        if key in self.cache:return self.cache[key]
        mapped=self.binding.get('contribution_tables',{}).get(namespace,{}).get(name)
        rows=[]
        if mapped:rows=list(B.rows(self.path,self.binding,mapped))
        else:
            # Legacy scalar closures keep their identity. Read the exact original
            # numerical archive when it is still present; no NN or mutable latest.
            if self.legacy is None:
                sources=self.binding['sources']
                try:
                    from .experiment_read_process import local_hint

                    def location(key):
                        hint=self.locators.get(key) or (sources.get(key) or {}).get('locator')
                        return local_hint(hint) if hint else None

                    dataset=location('dataset')
                    require(dataset is not None,'MEASUREMENT_SOURCE_MISSING','У сводки отсутствует адрес исходных измерений.')
                    inputs=self.stack.enter_context(B.source_paths(dataset,scenarios=location('scenarios')))
                    verified=B.verified(*inputs,verify_files=False)
                    require(B.numeric_refs({k:v for k,v in verified[-1].items() if k!='publication'})==
                            B.numeric_refs({k:v for k,v in sources.items() if k!='publication'}),
                            'MEASUREMENT_SOURCE_CHANGED','Исходный numerical commit изменился.')
                    self.legacy=verified
                except (OSError,RouteError,KeyError):self.legacy=False
            if self.legacy:
                d,s,sc,ss,_=self.legacy;folder,snap,reader=(d,s,B.D.rows) if namespace=='DATASET' else (sc,ss,B.S.rows)
                if snap and name in snap['tables']:rows=list(reader(folder,snap,name))
            self.recovery[key]='EXACT_COMMITTED_SOURCE' if rows else 'NOT_RECOMPUTED_SOURCE_OR_ID_EVIDENCE_UNAVAILABLE'
        self.cache[key]=rows
        return rows

    def supports(self,q,found):
        def compact(name):
            if name not in self.compact:self.compact[name]=list(B.rows(self.path,self.binding,name))
            return self.compact[name]
        rows,expected=Legacy._rows(self.path,self.binding,{**q,'depth':'OBSERVED_CORE'},found,reader=compact)
        ns='SCENARIOS' if found else 'DATASET';name='SCENARIO_SUPPORTS' if found else 'SUPPORTS'
        original={r['support_key']:r for r in self.table(name,ns)}
        # _rows selects the exact scenario even if its saved depth is 40.
        result=[]
        for small in rows:
            r={**small,**original.get(small['support_key'],{})}
            if not r.get('scenario_id'):r.update(_raw_fields(r))
            r['raw_range_ADU']=small.get('raw_range_ADU')
            stats=(r.get('digital_statistics') or {}).get('WHOLE') or {}
            if r['raw_range_ADU'] is None and number(stats.get('minimum')) and number(stats.get('maximum')):
                r['raw_range_ADU']=[stats['minimum'],stats['maximum']]
            r['detector_saturation_fraction']=stats.get('detector_saturation_fraction')
            r['digital_endpoint_fraction']=stats.get('digital_endpoint_fraction')
            if r['depth']!='OBSERVED_CORE':
                scale=r.get('scale') or {};k=N.parent_scale(scale.get('A_um2'),scale.get('V_parent_um3'))['k']
                if k is None or not N.close(k,scale.get('k',-1)):
                    r.update({n:None for n in SCALABLE});r.update(state='UNSUPPORTED',reason='PARENT_SCALE_UNAVAILABLE_OR_CHANGED')
                else:
                    for n in SCALABLE:
                        if number(r.get(n)):r[n]/=k
                    r['depth_recovery']='INVERSE_VERIFIED_PARENT_SCALE_ONCE'
                r['depth']='OBSERVED_CORE'
            result.append(r)
        return result,expected

    def objects(self,q,expected):
        from .analysis_dataset_math import kept
        rows=[r for r in self.table('OBJECTS') if r['scene_id'] in expected and r['target'] in q['target'].split('/')
              and (not q.get('variant') or r['variant']==q['variant'])
              and (not q.get('family') or r['acquisition_family']==q['family'])]
        if q.get('scenario'):
            # Arbitrary risk recipes need their committed retained object roster.
            cases=self.table('SCENARIO_OBJECTS','SCENARIOS')
            if not cases:return None
            case=next((k for k,v in self.binding['recipes'].items() if B.scenario_semantics(v['recipe'])==q['scenario']),None)
            retained={r['object_key'] for r in cases if r.get('scenario_id')==case and r.get('included') is True}
            return [r for r in rows if r['object_key'] in retained]
        return [r for r in rows if kept(r,q['filter']) and (r.get('domains',{}).get(q['domain']) or {}).get('V_um3',0)>0]

    def provenance(self):
        return {(r['scene_id'],r['target']):r for r in self.table('MODEL_PROVENANCE')}

    def pair_frames(self,a,b):
        p=self.provenance();units=[p.get((r['scene_id'],r['target'])) for r in (a,b)]
        if not all(u and u.get('grid') for u in units):return False,'PHYSICAL_FRAME_UNKNOWN'
        from .analysis_cross_channel import compatible
        return (True,None) if compatible(units) else (False,'PHYSICAL_FRAME_MISMATCH')

    def window(self,row):
        """Recover exact CORE/common CORE, never substitute a bounding box for holes."""
        from .analysis_spatial_geometry import Window
        from .analysis_dataset_units import core_frame
        from tifffile import imread as load_array
        units=self.provenance();unit=units.get((row['scene_id'],row['target']))
        require(unit and row['domain'] in ('CORE','COMMON_CORE'), 'MEASUREMENT_WINDOW',
                'Нет точного контракта геометрии этой области; bounding box не подставляется.')
        support=load_array(check_binding(unit['support'])).astype(bool)
        grid=unit['grid'];members=[unit]
        if row['domain']=='COMMON_CORE':
            members=[units.get((row['scene_id'],t)) for t in Legacy.TARGETS]
            from .analysis_cross_channel import compatible
            require(all(members) and compatible(members),'MEASUREMENT_FRAME','Нет общего зарегистрированного frame.')
            support=np.logical_and.reduce([load_array(check_binding(u['support'])).astype(bool) for u in members])
        support=support.copy()
        for i,z in enumerate(grid['context_source_z']):
            if z not in grid['core_source_z']:support[i]=False
        window=Window.from_grid(support,grid,core_frame(grid,support.shape))
        require(number(row['V']) and N.close(window.volume,row['V']), 'MEASUREMENT_WINDOW',
                'Опора масок и frozen numerical volume не совпадают.')
        return window,support,unit

    def intersection(self,a,b,q):
        from tifffile import imread as load_array
        from .analysis_spatial_geometry import physical_mask_volume
        from .analysis_dataset_units import core_frame
        try:
            window,support,ua=self.window(a);_,sb,ub=self.window(b)
            require(np.array_equal(support,sb),'MEASUREMENT_WINDOW','Опоры пары различаются.')
            la=load_array(check_binding(ua['labels']));lb=load_array(check_binding(ub['labels']))
            # Retained original IDs, including each channel's object-risk filter.
            objects=self.objects(q,{a['scene_id']})
            require(objects is not None,'MEASUREMENT_IDS','Нет retained ID для восстановления пересечения.')
            masks=[]
            for unit,labels,row in ((ua,la,a),(ub,lb,b)):
                ids=[o['id'] for o in objects if o['target']==unit['target']]
                mask=np.isin(labels,ids)
                v=physical_mask_volume(mask.astype('uint32'),support,unit['grid'],core_frame(unit['grid'],mask.shape),[1])
                require(N.close(v,row['Vm']),'MEASUREMENT_MASK_VOLUME','Retained маски не совпали с frozen Vm.')
                masks.append(mask)
            inter=(masks[0]&masks[1]).astype('uint32')
            return physical_mask_volume(inter,support,ua['grid'],core_frame(ua['grid'],inter.shape),[1]),'RECOVERED_EXACT_MASK_INTERSECTION'
        except (OSError,RouteError,KeyError):return None,'NOT_RECOMPUTED_EXACT_MASK_OR_DOMAIN_EVIDENCE_UNAVAILABLE'
