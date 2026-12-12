"""Addressed chart inputs from M03 and its committed Dataset tables."""
from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256
import math
from pathlib import Path

from . import analysis_summary as S, analysis_field_geometry as G, analysis_input_passport as P
from . import experiment_measurement_registry as R, experiment_measurement_math as M
from .analysis_contracts import inside, require, sealed, verify_sealed
from .analysis_dataset_math import COUNTS, FILTERS, TOL, number, ratio, sample
from .analysis_scenario_metrics import _raw_fields, filtered, SCALABLE
from .core import check_cancel, identity

SCHEMA = 'compass.animal-analytic-measurement/1'
VOLUMES = ('V','MASK_V','FREE_V','MASK_FRACTION')
GEOMETRY = (*VOLUMES,'N','DENSITY')
PAIR = (*R.PAIR,'ANCHOR_FRACTION_IN_DONOR')
SIGNAL = tuple(k for k in R.METRICS if k.startswith(('RAW_','NET_','OBJECT_RAW_')))
MORPH = ('MORPH_MEDIAN','MORPH_FRAGMENT_MEDIAN')
SPATIAL = ('NN_MEDIAN','SPATIAL_K','SPATIAL_g','SPATIAL_F','SPATIAL_G')
LINKS = ('TH_RAW_IN_NEUN','TH_POS_IN_NEUN','NEUN_DAPI_LINK_SHARE','NEUN_DAPI_VOLUME_RATIO')
CLUSTERS = ('CLUSTER_SHARE','CLUSTER_COVERAGE','CLUSTER_DENSITY')
DIAGNOSTICS = ('CHECK_BASE_FT_AP50','WINDOW_Q_GAIN','ABC_COUNT_DELTA')
LOCAL_SPATIAL = ('ANCHOR_XY','AXIAL_DENSITY')
NATIVE_SIGNAL = (*SIGNAL,'TH_RAW_IN_NEUN','RAW_DISTRIBUTION')
SIGNAL_GEOMETRIC = ('RAW_SUPPORT_VOLUME','RAW_MASK_VOLUME','RAW_SUPPORT_COVERAGE','NET_VOLUME_COVERAGE')
WHOLE_NATIVE = ('RAW_WHOLE','RAW_WHOLE_MEAN','RAW_SUPPORT_VOLUME','RAW_SUPPORT_COVERAGE','RAW_DISTRIBUTION')
RAW_INTEGRALS = ('RAW_WHOLE','RAW_MASK','RAW_COMPLEMENT','NET_MASK')
COUNTS_SENSITIVE = ('N','DENSITY','RATIO_N','RATIO_N_RESIDUAL','DELTA_N')
FORM_SECTIONS = {
    'Геометрия': GEOMETRY, 'Флуоресценция': (*SIGNAL,'RAW_DISTRIBUTION','OBJECT_RAW_CONTRAST'), 'Межканальные': (*PAIR,*LINKS),
    'Морфология': MORPH, 'Пространство и Z': (*LOCAL_SPATIAL,*SPATIAL,*[m for m in R.TECHNICAL if m.startswith('Z_')]),
    'Кластеры': CLUSTERS, 'Диагностика': (*[m for m in R.TECHNICAL if m.startswith('P16_')],*DIAGNOSTICS),
}
METRICS = tuple(dict.fromkeys((*GEOMETRY,*SIGNAL,*PAIR,*MORPH,*SPATIAL,*LINKS,*CLUSTERS,*R.TECHNICAL,*DIAGNOSTICS,*LOCAL_SPATIAL,'RAW_DISTRIBUTION','OBJECT_RAW_CONTRAST')))
FEATURES = ('volume_um3','equivalent_diameter_um','axis_ratio_L1_L2','axis_ratio_L2_L3',
            'bbox_extent','bbox_X_um','bbox_Y_um','bbox_Z_um','acquired_Z','surface_um2','sphericity',
            'axis_L1_um','axis_L2_um','axis_L3_um','mesh_volume_um3')
SECTION_SENSITIVE = frozenset((*VOLUMES,'N','DENSITY',*PAIR,*CLUSTERS))
DOMAINS = dict(WHOLE='COMMON_CORE', INNER='GUARD', OUTER='EDGE')
NAMES = dict(zip(G.TARGETS,('TH','NeuN','DAPI')))
ADDITIONS = {
    'FREE_V':('мкм³','Σ(V − Vмасок) на одних полях'),
    'ANCHOR_XY':('мкм','Исходные физические координаты якорей в наблюдаемой CORE'),
    'RAW_DISTRIBUTION':('ADU','Объёмно-взвешенная эмпирическая функция native RAW'),
    'OBJECT_RAW_CONTRAST':('1','Медиана (median RAW объекта − median фона) / (1,4826 × MAD фона)'),
    'AXIAL_DENSITY':('обнаружения/мм³','10⁹ × Σ якорей / Σ объёмов наблюдаемого слоя'),
    'ANCHOR_FRACTION_IN_DONOR':('1','Σ якорей цели внутри донора / Σ проверенных якорей цели'),
    'MORPH_FRAGMENT_MEDIAN':('признак','Медиана наблюдаемых фрагментов, один отсчёт на исходный ID'),
    'SPATIAL_G':('1','Σ пригодных якорей с соседом в радиусе / Σ пригодных якорей'),
    'TH_RAW_IN_NEUN':('ADU','ΣJ TH внутри индивидуальных масок NeuN / Σ объём с доступным RAW'),
    'TH_POS_IN_NEUN':('1','Число положительных NeuN / число проверенных NeuN'),
    'NEUN_DAPI_LINK_SHARE':('1','Число ядер с однозначной связью / число проверенных ядер'),
    'NEUN_DAPI_VOLUME_RATIO':('1','Медиана отношения объёмов полных однозначных пар'),
    'CLUSTER_COVERAGE':('1','Число назначенных / число допущенных замороженным профилем'),
    'CLUSTER_DENSITY':('обнаружения/мм³','10⁹ × число в компоненте / пригодный объём'),
    'CHECK_BASE_FT_AP50':('1','Среднее парных AP50 (дообученная − BASE) на сохранённых CHECK'),
    'WINDOW_Q_GAIN':('1','Среднее сохранённых оценок Q(окно) − Q(полный стек)'),
    'ABC_COUNT_DELTA':('обнаружения','Среднее парных разностей числа обнаружений по ветвям')}


def endpoint(metric,feature='volume_um3'):
    if metric in ADDITIONS:
        unit,formula=ADDITIONS[metric]
        if metric in MORPH:unit=_feature_unit(feature)
        return dict(metric=metric,unit=unit,formula=formula)
    row=R.endpoint(metric,dict(feature=feature))
    if metric in MORPH:row=dict(row,unit=_feature_unit(feature))
    return row


def query(*, metric='DENSITY',target=G.TARGETS[0],donor=None,partner=None,cohort='ALL_EXPECTED',
          target_profile='ALL_IDS',donor_profile=None,zone='WHOLE',depth=S.OBSERVED,thickness_um=40.,
          count_rule='N_anchor',feature='volume_um3',radius_um=5.,component=0,cluster_mode='MORPHOLOGY',
          family=None,signal_depth=False,tissue_model=None):
    donor_profile=donor_profile or target_profile
    require(metric in METRICS and target in G.TARGETS and (target,donor) in G.ROWS
            and target_profile in S.S.PROFILES and donor_profile in S.S.PROFILES and count_rule in COUNTS,
            'ANALYTIC_QUERY','Неизвестный показатель, опора или профиль масок.')
    require(metric not in PAIR or partner in G.TARGETS and partner!=target,
            'ANALYTIC_PAIR','Укажите другой канал для межканального показателя.')
    require(metric not in ('ANCHOR_FRACTION_IN_DONOR','RATIO_N_RESIDUAL','RATIO_V_RESIDUAL')
            or (target,partner) in G.ROWS,
            'ANALYTIC_PAIR','Выберите TH в NeuN или NeuN в DAPI.')
    require(zone in G.ZONES and depth in S.DEPTHS and number(thickness_um) and thickness_um>0
            and feature in FEATURES and number(radius_um) and radius_um>0 and type(component) is int and 0<=component<128
            and cluster_mode in ('MORPHOLOGY','MORPHOLOGY_FLUORESCENCE') and type(signal_depth) is bool
            and tissue_model in (None,'ALL_OBSERVED_COMMON_CORE'),
            'ANALYTIC_AXES','Проверьте зону, глубину или параметры показателя.')
    require(family is None or isinstance(family,str) and 0<len(family)<=256,
            'ANALYTIC_FAMILY','Семейство съёмки должно иметь сохранённый идентификатор.')
    require(metric not in LINKS or target==G.TARGETS[0 if metric.startswith('TH_') else 1],
            'ANALYTIC_LINK_TARGET','Выберите TH для сигнала в NeuN или NeuN для связей с DAPI.')
    return dict(metric=metric,target=target,donor=donor,partner=partner,cohort=cohort,
                target_profile=target_profile,donor_profile=donor_profile,zone=zone,depth=depth,
                thickness_um=float(thickness_um),count_rule=count_rule,feature=feature,radius_um=float(radius_um),
                component=component,cluster_mode=cluster_mode,family=family,signal_depth=signal_depth,tissue_model=tissue_model)


def unit_and_formula(q):
    return endpoint(q['metric'],q['feature'])


def _feature_unit(key):
    return ('мкм³' if key in ('volume_um3','mesh_volume_um3') else 'мкм²' if key=='surface_um2' else 'мкм'
            if key.endswith('_um')
            else 'слои' if key=='acquired_Z' else '1')


def _cell(value,numerator,denominator,unit,scenes,expected,*,state=None,reason=None,**details):
    scenes=sorted(set(scenes))
    return dict(value=value,numerator=numerator,denominator=denominator,unit=unit,
                state=state or ('UNAVAILABLE' if value is None else 'PARTIAL' if len(scenes)<expected
                                else 'VALID_ZERO' if value==0 else 'OBSERVED'),
                reason=reason or ('ZERO_OR_UNKNOWN_DENOMINATOR' if value is None else
                                  'PARTIAL_FIELD_COVERAGE' if len(scenes)<expected else None),
                coverage=dict(expected=expected,numeric=len(scenes),eligible=len(scenes)),
                scene_ids=scenes,**details)


class Archive:
    """Lazy exact readers tied to the same commit as the M03 field contributions."""
    def __init__(self,root,context):
        self.root=Path(root).expanduser().resolve() if root else None
        self.context=context
        self.cache={}
        self.manifest={}
        self.files={}
        if self.root:
            if self.root.is_file():self.root=self.root.parent
            if not (self.root/'snapshot.json').is_file() and (self.root/'snapshot'/'snapshot.json').is_file():
                self.root=self.root/'snapshot'
            raw,digest=P._read_bytes(inside(self.root,'snapshot.json'),32*1024**2)
            self.manifest=verify_sealed(P._json(raw),P.SNAPSHOT)
            raw,_=P._read_bytes(inside(self.root,'commit.json'),32*1024**2,context['commit_sha256'])
            commit=verify_sealed(P._json(raw),'compass.analysis-commit/1')
            self.files=commit['files']
            require(self.files.get('snapshot.json')==digest and
                    (self.manifest['id'],self.manifest['snapshot_id'],self.manifest['project_id'])==
                    (context['numeric_id'],context['snapshot_id'],context['source_project_id']),
                    'ANALYTIC_ARCHIVE','Численные таблицы относятся к другому снимку.')

    def table(self,name,cancel=None):
        if name not in self.cache:
            table=self.manifest.get('tables',{}).get(name)
            group=self.context['group']
            if not table:
                return []
            values=[]
            for r,path,line,sha,data in P._addressed_rows(self.root,self.context['snapshot_id'],name,table,
                                                         self.files,set(),cancel):
                if r.get('analysis_group',group) not in (group,None):
                    continue
                # Keep the fields required by physical object reducers. Bulk
                # per-voxel and spatial annexes remain in the committed source.
                if name=='OBJECTS':
                    f=r.get('fluorescence') or {}
                    background=f.get('background') or {}
                    observed=f.get('context') or {}
                    raw_contrast=dict(context={k:observed[k] for k in ('median','digital_endpoint_fraction') if k in observed},
                                      background={k:background[k] for k in ('median','MAD','state','reason') if k in background})
                    r={k:r[k] for k in ('scene_id','target','id','object_key','observed_complete','censored','context',
                                        'surface','domains','acquisition_family','source_unit_key','P16','guard','anchor_in_core','background_median') if k in r}
                    r['fluorescence']=raw_contrast
                    r['domains']={k:{x:v for x,v in item.items() if x!='planes'} for k,item in r['domains'].items()
                                  if k in DOMAINS.values()}
                elif name=='SUPPORTS':
                    if r['depth']!='OBSERVED_CORE' or r['domain'] not in DOMAINS.values():
                        continue
                    digital=(r.pop('digital_statistics',None) or {}).get('WHOLE') or {}
                    r['raw_range_ADU']=[digital['minimum'],digital['maximum']] if all(number(digital.get(k))
                                                                 for k in ('minimum','maximum')) else None
                    r['detector_saturation_fraction']=digital.get('detector_saturation_fraction')
                    r['digital_endpoint_fraction']=digital.get('digital_endpoint_fraction')
                elif name=='MODEL_PROVENANCE':
                    native=r.get('native') or {}
                    r={k:r.get(k) for k in ('scene_id','target','unit_key','grid','model_sha256','route','mode',
                                        'method','profile_sha256','preparation_sha256','preparation_policy_sha256','common_set_id',
                                        'model_input_contract_sha256','inference_profile_sha256')}
                    r['native_sha256']=(native.get('file') or {}).get('sha256')
                r['_source']=dict(table=name,file=path,line=line,sha256=sha,row_sha256=sha256(data).hexdigest())
                values.append(r)
            self.cache[name]=values
        return self.cache[name]


class Animal:
    def __init__(self,summary,archive=None):
        self.summary=summary
        self.context=summary['input']
        self.archive=Archive(archive,self.context)
        self.index={}

    def families(self, target, cancel=None):
        return sorted({r['family'] for r in self.select('SUPPORTS',cancel,target=target,
             domain='COMMON_CORE',filter='ALL_IDS') if isinstance(r['family'],str) and r['family']})

    def select(self,name,cancel,**keys):
        key=name,tuple(sorted(keys.items()))
        if key not in self.index:
            self.index[key]=[r for r in self.archive.table(name,cancel) if all(r.get(k)==v for k,v in keys.items())]
        return self.index[key]

    def objects(self,q,scenes,cancel,*,target=None,profile=None):
        target=target or q['target'];profile=profile or q['target_profile']
        domain=DOMAINS[q['zone']]
        fields=self.summary['fields']
        for row in self.select('OBJECTS',cancel,target=target):
            scene=row['scene_id']
            if scene not in scenes or q['family'] and q['family']!=row.get('acquisition_family'):
                continue
            bind=fields[scene]['source_channels'].get(target) or {}
            d=(row['domains'].get(domain) or {})
            if (row['source_unit_key']!=bind.get('unit_key') or not d.get('V_um3')
                or profile!='ALL_IDS' and profile not in bind.get('exclusions',{})
                or row['id'] in bind.get('exclusions',{}).get(profile,())):
                continue
            yield row

    def _field(self,scene,q,*,target=None,donor=None,donor_profile=None):
        f=self.summary['fields'][scene]
        pair=S.pair_id(q['target_profile'],donor_profile or q['donor_profile'])
        v=f['variants'].get(pair)
        key=target or q['target'],donor if target else q['donor']
        return next((r for r in v['rows'] if (r['target'],r['donor'])==key),None) if v else None

    def choice(self,q):
        pair=S.pair_id(q['target_profile'],q['donor_profile'])
        require(q['cohort'] in self.context['rosters'] and pair in self.context['profiles'],
                'ANALYTIC_SCENARIO','Снимок не содержит выбранного состава полей и профилей масок.')
        return S.view(self.summary,cohort=q['cohort'],profile=pair,zone=q['zone'],depth=q['depth'],
                      thickness=q['thickness_um'],count_rule=q['count_rule'],tissue_assumption=bool(q['tissue_model']),
                      support_index=G.ROWS.index((q['target'],q['donor'])))

    def measure(self,q,*,cancel=None,calibration=None,focus=None,subset=None):
        q=query(**q);definition=unit_and_formula(q);name=q['metric']
        self.choice(q)
        scenes=self.context['rosters'][q['cohort']]['scene_ids']
        if subset is not None:
            require(focus is None and set(subset)<=set(scenes),'ANALYTIC_FIELD','Страта вне выбранного состава.')
            scenes=[scene for scene in scenes if scene in subset]
        if focus is not None:
            require(focus in scenes,'ANALYTIC_FIELD','Поле вне выбранного состава.')
            scenes=[focus]
        depth=q['depth'] if name in SECTION_SENSITIVE or name in SIGNAL and q['signal_depth'] else S.OBSERVED
        common=self.context.get('guard_profile') or {}
        archived=(self.archive.manifest.get('summary',{}).get('guard_profile') or {}).get('id')
        if (common.get('experiment_id') and archived!=common['id'] and q['zone']!='WHOLE'
                and name in (*NATIVE_SIGNAL,*MORPH)):
            cell,points=_cell(None,None,None,definition['unit'],[],len(scenes),
                              reason='COMMON_P10_ZONE_SIGNAL_RECALC_REQUIRED'),[]
        elif name in GEOMETRY:
            cell,points=self.geometry(q,scenes,depth,cancel)
        elif name in PAIR:
            cell,points=self.pairs(q,scenes,depth,cancel)
        elif name=='RAW_DISTRIBUTION':
            cell,points=self.raw_distribution(q,scenes,focus,cancel,calibration)
        elif name in SIGNAL and name!='OBJECT_RAW_MEDIAN':
            cell,points=self.signal(q,scenes,depth,cancel,calibration)
        elif name=='OBJECT_RAW_CONTRAST':
            cell,points=self.object_contrast(q,scenes,cancel)
        elif name in MORPH or name=='OBJECT_RAW_MEDIAN':
            cell,points=self.morphology(q,scenes,cancel,calibration)
        elif name in LOCAL_SPATIAL:
            cell,points=self.local_spatial(q,scenes,focus,cancel)
        elif name in SPATIAL:
            cell,points=self.spatial(q,scenes,cancel)
        elif name.startswith(('Z_','P16_')):
            cell,points=self.technical(q,scenes,cancel)
        elif name in CLUSTERS:
            cell,points=self.clusters(q,scenes,depth,cancel)
        elif name in LINKS:
            cell,points=self.links(q,scenes,cancel,calibration=calibration)
        else:
            cell,points=self.diagnostics(q,scenes,cancel)
        value=dict(schema=SCHEMA,summary_id=self.summary['id'],numeric_id=self.context['numeric_id'],
            commit_sha256=self.context['commit_sha256'],project=self.context['project'],query=q,endpoint=definition,
            field=focus,biological_n=1,actual_depth=depth,card=cell,points=points,
            axes=dict(depth_model='OBSERVED_ONLY' if name not in (*SECTION_SENSITIVE,*SIGNAL) else
                'SECTION_ESTIMATE' if depth==S.SECTION else 'OBSERVED',
                count_rule=q['count_rule'] if name in COUNTS_SENSITIVE else
                'N_anchor' if name in (*LOCAL_SPATIAL,'ANCHOR_FRACTION_IN_DONOR','Z_N','Z_O','Z_E','Z_ER','Z_DELTA_PP') else None,
                target_profile=None if name.startswith('P16') or name in DIAGNOSTICS else q['target_profile'],
                donor_profile=q['donor_profile'] if q['donor'] or name in PAIR else None),
            p10_reference=self.context.get('p10_reference'),p16_revision=self.context.get('p16_revision'),
            cohort_id=self.context['rosters'][q['cohort']]['id'],source_project_id=self.context['source_project_id'],
            support_interpretation='FIELD_INSTANCE',qualification='DESCRIPTIVE',freshness='FROZEN')
        if subset is not None:
            value['restricted_scenes']=scenes
        return sealed(value)

    def geometry(self,q,scenes,depth,cancel):
        metric=q['metric'];k=q['count_rule']
        points=[]
        key={'V':'V_um3','MASK_V':'Vm_um3'}
        def values(row,scale):
            if metric in ('N','DENSITY'):
                n=row[k];v=row['V_P10_um3' if k=='N_P10' else 'V_um3']
                if metric=='N':return (n*scale if n is not None else None),None
            elif metric in key:
                v=row[key[metric]]
                return (v*scale if v is not None else None),None
            else:
                n,v=row['Vm_um3'],row['V_um3']
                if metric=='FREE_V':return (max(0.,v-n)*scale if None not in (v,n) else None),None
            return (None,None) if None in (n,v) else (n*scale,v*scale)
        for scene in scenes:
            check_cancel(cancel)
            f=self.summary['fields'][scene];r=self._field(scene,q)
            row=r['values'][q['zone']] if r else None
            scale=self.scale(scene,q,depth)
            if row and scale is not None:
                n,v=values(row,scale)
            else:
                n,v=None,None
            value=ratio(n,v,1e9 if metric=='DENSITY' else 1) if metric in ('DENSITY','MASK_FRACTION') else n
            points.append(dict(scene_id=scene,label=f['caption'],value=value,numerator=n,denominator=v,
                               source_id=r['id'] if r else None,reason=(row or {}).get('reason') or f['reason']))
        good=[p for p in points if p['numerator'] is not None]
        n=math.fsum(p['numerator'] for p in good) if good else None
        v=math.fsum(p['denominator'] for p in good) if good and metric in ('DENSITY','MASK_FRACTION') else None
        val=ratio(n,v,1e9 if metric=='DENSITY' else 1) if metric in ('DENSITY','MASK_FRACTION') else n
        reasons=Counter(p['reason'] for p in points if p['reason'] and p['value'] is None)
        if metric=='DENSITY' and v==0:reasons['EMPTY_MEASURED_SUPPORT']+=1
        if k=='N_P10' and q['zone']=='OUTER' and metric in ('N','DENSITY'):reasons['P10_OUTER_NOT_APPLICABLE']+=1
        scope=self.context.get('target_scope')
        why=next(iter(reasons),None) if val is None else None
        if scope and (q['target'] not in scope or q['donor'] is not None):
            why='CHANNEL_OUTSIDE_APPLICATION_SCOPE'
        selected=self.context.get('qualified_target_scope')
        if selected and (q['target'] not in selected or q['donor'] is not None and q['donor'] not in selected):
            val=n=v=None;good=[];why='CHANNEL_OUTSIDE_APPLICATION_SCOPE'
        cell=_cell(val,n,v,unit_and_formula(q)['unit'],[p['scene_id'] for p in good],len(scenes),
                   reason=why,state='EMPTY_SUPPORT' if v==0 else None,reasons=dict(reasons))
        if scope and why!='CHANNEL_OUTSIDE_APPLICATION_SCOPE':
            cell['actual_support']='OWN_AF488_CORE'
        return cell,points

    def scale(self,scene,q,depth):
        if depth==S.OBSERVED:return 1.
        f=self.summary['fields'][scene]
        return S.estimate_factor(f,S._factors(f,q['thickness_um']))

    def pairs(self,q,scenes,depth,cancel):
        name=q['metric'];a,b=q['target'],q['partner']
        if q['zone']!='WHOLE':
            return _cell(None,None,None,'1',[],len(scenes),reason='COMMON_PAIR_FRAME_REQUIRED'),[]
        if q['donor'] or q['count_rule']=='N_P10' and name in ('RATIO_N','RATIO_N_RESIDUAL','DELTA_N'):
            return _cell(None,None,None,'1',[],len(scenes),reason='COMMON_PAIR_FRAME_REQUIRED'),[]
        archived={}
        requires_inter=name in ('DICE','OVERLAP_A','OVERLAP_B')
        physical_pair=(a,b) in G.ROWS or (b,a) in G.ROWS and q['target_profile']==q['donor_profile']
        if requires_inter and not physical_pair and q['target_profile']==q['donor_profile'] and q['target_profile'] in FILTERS:
            archived={r['scene_id']:r for r in self.select('PAIRED_SCENES',cancel,
                domain='COMMON_CORE',depth='OBSERVED_CORE',filter=q['target_profile'],count_rule='N_intersect')
                if {r['A'],r['B']}=={a,b}}
        parts=[];points=[]
        for s in scenes:
            check_cancel(cancel)
            left=self._field(s,q,target=a)
            right=self._field(s,{**q,'target_profile':q['donor_profile']},target=b)
            k=self.scale(s,q,depth)
            if not left or not right or k is None:continue
            def part(row):
                v=row['values']['WHOLE']
                return dict(scene_id=s,support_key=row['id'],V=v['V_um3']*k if number(v['V_um3']) else None,
                            Vm=v['Vm_um3']*k if number(v['Vm_um3']) else None,
                            **{c:v[c]*k if number(v[c]) else None for c in COUNTS})
            x,y=part(left),part(right)
            if not all(number(r[key]) for r in (x,y) for key in ('V','Vm')) or not M.close(x['V'],y['V']):continue
            d=(self._field(s,q,target=a,donor=b) or self._field(s,q,target=b,donor=a)) if physical_pair else None
            inter=None
            if d:
                m=d['values']['WHOLE']['Vm_um3'];inter=m*k if number(m) else None
            elif s in archived:
                m=archived[s];side=(m.get('V_A'),m.get('V_B')) if m['A']==a else (m.get('V_B'),m.get('V_A'))
                if number(m.get('V_intersect')) and all(number(v) for v in side) and M.close(side[0]*k,x['Vm']) and M.close(side[1]*k,y['Vm']):
                    inter=m['V_intersect']*k
            if name=='ANCHOR_FRACTION_IN_DONOR':
                n=(d or {}).get('values',{}).get('WHOLE',{}).get('N_anchor')
                den=x['N_anchor']
                if n is None or den is None:continue
                one=dict(value=ratio(n*k,den),numerator=n*k,denominator=den)
            else:
                if requires_inter and inter is None:continue
                if name in ('RATIO_N','RATIO_N_RESIDUAL','DELTA_N') and any(r[q['count_rule']] is None for r in (x,y)):continue
                parts.append((x,y,inter))
                one=M.paired([(x,y,inter)],{**q,'depth':depth},1)
            extra={}
            if name=='DELTA_N':
                extra.update(N_A=x[q['count_rule']],N_B=y[q['count_rule']])
            points.append(dict(scene_id=s,label=self.summary['fields'][s]['caption'],source_id=(d or left)['id'],**extra,
                               **{f:one[f] for f in ('value','numerator','denominator')}))
        if name=='ANCHOR_FRACTION_IN_DONOR':
            return _ratio_points(points,len(scenes),'1'),points
        result=M.paired(parts,{**q,'depth':depth},len(scenes))
        if not parts and requires_inter:result.update(reason='EXACT_INTERSECTION_UNAVAILABLE')
        if result.get('unit') is None:
            result['unit']=unit_and_formula(q)['unit']
        if name=='DELTA_N' and (a,b)==G.TARGETS[:2] and depth==S.OBSERVED and number(result['value']):
            delta=result['value']
            if delta==int(delta):
                result['count_sensitivity']=dict(delta=delta,to_equal=abs(int(delta)),
                    to_reverse=abs(int(delta))+1 if delta else None,
                    change_channels=('FP_AF488_OR_FN_AF647' if delta>0 else
                                     'FP_AF647_OR_FN_AF488' if delta<0 else None))
            result['check_bias']=[dict(source=r['_source'],scope=r['scope'],
                GT_difference=r.get('GT_difference'),prediction_difference=r.get('prediction_difference'),
                bias_difference=r.get('bias_difference')) for r in self.archive.table('CHECK_BIAS',cancel)
                if r.get('scope')=='CHECK_DIAGNOSTIC_NO_TRANSFER_TO_PROJECT']
        return result,points

    def raw_distribution(self,q,scenes,focus,cancel,calibration):
        unit='ADU';expected=len(scenes)
        if focus or q['donor'] or q['zone']!='WHOLE':
            return _cell(None,None,None,unit,[],expected,reason='EXACT_RAW_DISTRIBUTION_SCOPE_REQUIRED'),[]
        # The whole native RAW field is independent of which object IDs are retained.
        context=dict(target=q['target'],domain='COMMON_CORE',part='WHOLE',depth='OBSERVED_CORE',
                     cohort_id=self.context['rosters'][q['cohort']]['id'],filter='ALL_IDS')
        stats=[r for r in self.select('RAW_DISTRIBUTIONS',cancel,**context)
               if r.get('family') and (not q['family'] or q['family']==r['family'])]
        parts={r['family']:r for r in stats if number(r.get('median')) and number(r.get('V_um3'))}
        require(len(parts)==len(stats),'ANALYTIC_RAW_DISTRIBUTION','Неоднозначная редакция распределения RAW.')
        points=[]
        for r in self.select('RAW_CDF',cancel,**context):
            part=parts.get(r['family'])
            if not part or not M.close(r['denominator'],part['V_um3']):
                continue
            points.append(dict(scene_id=None,label=f"{r['level']} ADU",level=r['level'],family=r['family'],
                               value=r['cdf'],numerator=r['numerator'],denominator=r['denominator'],
                               source=r['_source']))
        by_family={}
        for family,part in sorted(parts.items()):
            if not any(r['family']==family for r in points):
                continue
            count=part['coverage'];v=part['V_um3']
            by_family[family]=dict(value=part['median'],numerator=None,denominator=v,
                coverage=dict(expected=expected,numeric=count,eligible=count),source=part['_source'],
                distribution={k:part[k] for k in ('minimum','maximum','mean','median','SD','P10','P25','P75','P90','P95','IQR')})
        if len(by_family)==1:
            measure=next(iter(by_family.values()))
            c=_cell(measure['value'],None,measure['denominator'],unit,[],expected,
                    state='OBSERVED' if measure['coverage']['numeric']==expected else 'PARTIAL',
                    reason=None if measure['coverage']['numeric']==expected else 'PARTIAL_FIELD_COVERAGE')
            c.update(measure,reason=None if measure['coverage']['numeric']==expected else 'PARTIAL_FIELD_COVERAGE')
        else:
            c=_cell(None,None,None,unit,[],expected,reason='MIXED_NATIVE_RAW_FAMILIES' if by_family else
                    'EXACT_RAW_DISTRIBUTION_SCOPE_REQUIRED')
        c.update(by_family=by_family,native_domain='COMMON_CORE')
        return c,points

    def signal(self,q,scenes,depth,cancel,calibration):
        wanted=set(scenes);domain=DOMAINS[q['zone']];name=q['metric']
        if q['donor']:
            return _cell(None,None,None,unit_and_formula(q)['unit'],[],len(scenes),
                         reason='DONOR_NATIVE_SIGNAL_SUPPORT_UNBOUND'),[]
        base={r['scene_id']:r for r in self.select('SUPPORTS',cancel,target=q['target'],domain=domain,filter='ALL_IDS')
              if r['scene_id'] in wanted}
        whole=name in WHOLE_NATIVE
        geometry_query=dict(q,target_profile='ALL_IDS',donor_profile='ALL_IDS') if whole else q
        profile='ALL_IDS' if whole else q['target_profile']
        legacy={r['scene_id']:r for r in self.select('SUPPORTS',cancel,target=q['target'],domain=domain,filter=profile)
                if r['scene_id'] in wanted} if profile in FILTERS else {}
        objects=defaultdict(list)
        if any(s not in legacy for s in base):
            for row in self.objects(q,wanted,cancel):
                objects[row['scene_id']].append(row)
        rows=[];issues=Counter()
        for scene,r in sorted(base.items()):
            check_cancel(cancel)
            f=self._field(scene,geometry_query)
            if not f or q['family'] and q['family']!=r['family']:continue
            g=f['values'][q['zone']]
            if not number(g['V_um3']) or not number(r.get('V')) or not M.close(r['V'],g['V_um3']):
                issues['RAW_SCOPE_MISMATCH']+=1;continue
            if r['unit_key']!=self.summary['fields'][scene]['source_channels'][q['target']]['unit_key']:
                issues['RAW_SCOPE_MISMATCH']+=1;continue
            if whole:
                raw=_raw_fields(r)
                # The whole-ROI signal belongs to native support. Preserve the
                # exact input address and avoid inspecting a mask partition.
                row=dict(r,**dict.fromkeys(('Vm','N_P10','N_anchor','N_intersect','Vm_RAW','Vc_RAW','Vn','Jm','Jc','Jn')),
                         support_key=f['id'],eligible_IDs=0,raw_IDs=0,net_IDs=0,
                         Jw=raw['Jw'],V_RAW=raw['V_RAW'])
                rows.append(row)
                continue
            original=legacy.get(scene)
            bound=self.summary['fields'][scene]['source_channels'][q['target']]
            if profile!='ALL_IDS' and profile not in bound['exclusions']:
                issues['MASK_PROFILE_EVIDENCE_REQUIRED']+=1;continue
            if original is not None and profile!='ALL_IDS':
                expected=set(r['source_ids'])-set(bound['exclusions'][profile])
                # Supplementary P16 can alter retained labels even when the preset
                # has the same name as a historical profile.
                if set(original['source_ids'])!=expected:
                    original=None
            if original is None:
                if not objects.get(scene) and g['Vm_um3']!=0:
                    objects[scene]=list(self.objects(q,{scene},cancel))
                stats=filtered(r,objects[scene])
            else:
                stats=dict(original,**_raw_fields(original))
            if not number(stats.get('Vm')) or not number(g['Vm_um3']) or not M.close(stats['Vm'],g['Vm_um3']):
                issues['RAW_MASK_SCOPE_MISMATCH']+=1;continue
            row={**r,**stats,'V':g['V_um3'],'Vm':g['Vm_um3'],'support_key':f['id'],'filter':profile}
            # The source id is the physical row. Include the exact native table
            # line address in the publication for auditing or relocation.
            row['_source']=r['_source'] if original is None else original['_source']
            rows.append(row)
        issues.update({'NATIVE_RAW_UNAVAILABLE':len(wanted)-len(base)} if len(base)<len(wanted) else {})
        axis=dict(metric=name,target=q['target'],domain=domain,count_rule=q['count_rule'],depth=depth)
        all_expected=len(scenes)
        dimensional=name not in SIGNAL_GEOMETRIC
        calibration=calibration if dimensional else None

        def scale_rows(records):
            scaled=[]
            for row in records:
                k=self.scale(row['scene_id'],geometry_query,depth)
                if k is not None:
                    scaled.append({**row,**{x:row[x]*k if number(row.get(x)) else None for x in SCALABLE}})
            return scaled

        local=scale_rows(rows)
        units={r.get('raw_unit') for r in local if number(r.get('Jw'))}
        families={r['family'] for r in local if number(r.get('Jw'))}
        local_unit=unit_and_formula(q)['unit']
        by_family={}
        for family in sorted(f for f in families if f):
            group=[r for r in local if r['family']==family]
            by_family[family]=M.scalar(group,axis,len(group))
        if dimensional and (len(families)>1 or len(units)>1):
            observed=_cell(None,None,None,local_unit,[],all_expected,reason='MIXED_NATIVE_RAW_FAMILIES')
        elif dimensional and families=={None}:
            observed=_cell(None,None,None,local_unit,[],all_expected,reason='RAW_FAMILY_UNRESOLVED')
        else:
            observed=M.scalar(local,axis,all_expected)
            if not local:
                observed.update(reason=next(iter(issues),'NATIVE_RAW_UNAVAILABLE'))

        failed={}
        calibrated,rejections=M.calibrated(rows,calibration,metric=name,failures=failed) if calibration else (None,[])
        if calibration and rejections:
            result=_cell(None,None,None,local_unit,[],all_expected,reason=rejections[0])
            issues.update(failed.values() if failed else rejections)
            used=local
        elif calibration:
            used=scale_rows(calibrated)
            result=M.scalar(used,axis,all_expected)
            result['unit']=(calibration['scale_unit']+'·мкм³' if name in RAW_INTEGRALS
                            else '1' if name=='RAW_MASK_SIGNAL_FRACTION' else calibration['scale_unit'])
            if result['value'] is not None and depth == S.OBSERVED:
                result['value_kind']='CALIBRATED'
        else:
            result=dict(observed)
            used=local

        local_by_scene={r['scene_id']:r for r in local}
        points=[]
        for row in used:
            x=M.scalar([row],axis,1)
            point=dict(scene_id=row['scene_id'],label=self.summary['fields'][row['scene_id']]['caption'],
                       family=row['family'],source_id=row['support_key'],source=row['_source'],
                       **{k:x[k] for k in ('value','numerator','denominator','reason')})
            if calibration:
                y=M.scalar([local_by_scene[row['scene_id']]],axis,1)
                point.update(observed_value=y['value'],observed_unit=local_unit)
                if rejections:
                    reason=failed.get(row['scene_id'],'RAW_CALIBRATION_SCOPE_INCOMPLETE') if failed else rejections[0]
                    point.update(value=None,numerator=None,denominator=None,reason=reason)
            points.append(point)
        if result.get('unit') is None:
            result['unit']=local_unit
        if whole:
            for part in (result,observed,*by_family.values()):
                part['coverage']={k:v for k,v in part['coverage'].items()
                                  if k not in ('Vm_geom','Vm_RAW','V_net','eligible_IDs','raw_IDs','net_IDs','mask_raw_scenes','net_scenes')}
        result.update(by_family=by_family,reasons=dict(issues),native_domain=domain,
                      raw_calibration=calibration['id'] if calibration and not rejections and result['value'] is not None else None)
        if calibration:
            result['native_observation']={k:observed.get(k) for k in ('value','numerator','denominator','unit','state','reason','coverage')}
        return result,points

    def object_contrast(self,q,scenes,cancel):
        from .analysis_xy_qc import raw_contrast
        if q['donor'] or q['zone']!='WHOLE':
            return _cell(None,None,None,'1',[],len(scenes),reason='CONTRAST_REQUIRES_COMMON_CORE_ANCHORS'),[]
        points=[]
        for obj in self.objects(q,set(scenes),cancel):
            check_cancel(cancel)
            if not obj['observed_complete'] or obj['domains']['COMMON_CORE'].get('anchor') is not True:
                continue
            signal=obj.get('fluorescence') or {}
            background=(signal.get('background') or {}).get('median')
            if not number(background) or background!=obj.get('background_median'):
                value,reason=None,'BOUND_P10_BACKGROUND_UNAVAILABLE'
            else:
                value,reason=raw_contrast(obj)
            points.append(dict(scene_id=obj['scene_id'],id=obj['id'],label=f"#{obj['id']}",object_key=obj['object_key'],
                               source=obj['_source'],family=obj.get('acquisition_family'),value=value,reason=reason))
        result=_distribution(points,len(scenes),'1','NO_QUALIFIED_OBJECT_CONTRAST')
        result['coverage'].update(expected_objects=len(points),numeric_objects=result['distribution']['numeric'])
        result.update(value_kind='TECHNICAL_DIAGNOSTIC',actual_support='COMPLETE_CONTEXT_OBJECTS_WITH_CORE_ANCHOR',
                      reasons=dict(Counter(p['reason'] for p in points if p['reason'])))
        return result,points

    def _object_signal(self,q,scenes,points,calibration,cancel):
        """Use the committed extrema of the support containing the object contribution."""
        target=q['target']
        native=_native_object_card(points,scenes,distribution=True)
        base={r['scene_id']:r for r in self.select('SUPPORTS',cancel,target=target,domain=DOMAINS[q['zone']],filter='ALL_IDS')}
        scales=M.calibration_index(calibration)
        for p in points:
            check_cancel(cancel)
            row=base.get(p['scene_id'])
            if not number(p['value']):
                p['reason']='OBJECT_NATIVE_SUPPORT_UNAVAILABLE'
                continue
            v=p['denominator']
            if (not row or row['unit_key']!=p['source_unit_key'] or row.get('family')!=p['family'] or
                not M.close(v,p['object_volume_um3'])):
                scale,why=None,'OBJECT_RAW_CALIBRATION_SCOPE_REQUIRED'
            else:
                scale,why=M.calibration_entry(scales,target,p['family'],row.get('raw_range_ADU'),
                    row.get('detector_saturation_fraction'),digital_endpoint_fraction=row.get('digital_endpoint_fraction'))
            p['observed_value']=p['value']
            p['observed_unit']='ADU'
            p['reason']=why
            value=scale['a']*p['value']+scale['b'] if scale else None
            if scale and number(value*v):
                p['value']=value
                p['numerator']=value*v
            else:
                p['value']=p['numerator']=p['denominator']=None
                p['reason']=why or 'RAW_CALIBRATION_NOT_FINITE'
        return _calibrated_objects(points,scenes,calibration,native,distribution=True)

    def morphology(self,q,scenes,cancel,calibration):
        if q['donor']:
            return _cell(None,None,None,unit_and_formula(q)['unit'],[],len(scenes),reason='OBJECT_DONOR_MEMBERSHIP_UNBOUND'),[]
        points=[];name=q['metric'];unit=unit_and_formula(q)['unit']
        features=q['feature']
        for r in self.objects(q,set(scenes),cancel):
            complete=r['observed_complete'] is True
            if name!='OBJECT_RAW_MEDIAN' and complete!=(name=='MORPH_MEDIAN'):continue
            c=r['context'];scope=r['domains'][DOMAINS[q['zone']]]
            if name=='OBJECT_RAW_MEDIAN':
                value=ratio(scope.get('J_raw_covered'),scope.get('V_RAW_um3'))
            elif name=='MORPH_FRAGMENT_MEDIAN' and features in ('volume_um3','equivalent_diameter_um'):
                volume=scope.get('V_um3')
                value=(6*volume/math.pi)**(1/3) if number(volume) and features=='equivalent_diameter_um' else volume
            elif name=='MORPH_FRAGMENT_MEDIAN' and features in ('surface_um2','sphericity','mesh_volume_um3'):
                value=None
            elif features=='acquired_Z':
                value=len(c['occupied_source_z'])
            elif features in ('bbox_X_um','bbox_Y_um','bbox_Z_um'):
                value=c['dimensions_xyz_um']['XYZ'.index(features[5])]
            elif features in ('surface_um2','sphericity','mesh_volume_um3'):
                feature=dict(surface_um2='area_um2',sphericity='sphericity',mesh_volume_um3='enclosed_volume_um3')
                value=(r.get('surface') or {}).get(feature[features])
            elif features.startswith('axis_L'):
                value=c['ellipsoid_axes_um'][int(features[6])-1]
            else:
                value=c.get(features)
            if not number(value) and name!='OBJECT_RAW_MEDIAN':continue
            points.append(dict(scene_id=r['scene_id'],label=f"#{r['id']}",id=r['id'],value=value,
                               object_key=r['object_key'],source=r['_source'],family=r.get('acquisition_family'),
                               coordinate=list(c['anchor_xyz_um']),complete=complete))
            if name=='OBJECT_RAW_MEDIAN':
                points[-1].update(denominator=scope.get('V_RAW_um3'),numerator=scope.get('J_raw_covered'),
                                  source_unit_key=r['source_unit_key'],object_volume_um3=scope['V_um3'])
        if name=='OBJECT_RAW_MEDIAN':
            if calibration:
                return self._object_signal(q,scenes,points,calibration,cancel)
            return _native_object_card(points,scenes,distribution=True),points
        population='OBSERVED_FRAGMENTS' if name=='MORPH_FRAGMENT_MEDIAN' else 'OBSERVED_COMPLETE'
        result=_distribution(points,len(scenes),unit,'NO_ELIGIBLE_OBJECT_FEATURES')
        result.update(object_population=population,feature=features)
        return result,points

    def technical(self,q,scenes,cancel):
        points=[];name=q['metric'];wanted=len(scenes)
        if q['donor']:
            return _cell(None,None,None,unit_and_formula(q)['unit'],[],wanted,reason='DIAGNOSTIC_REQUIRES_COMMON_CORE'),[]
        mode='BASELINE_P16_BEFORE_MASK_FILTER'
        for scene in scenes:
            check_cancel(cancel)
            field=self.summary['fields'][scene]
            if name.startswith('P16'):
                if q['zone']!='WHOLE':break
                d=(field['source_channels'].get(q['target']) or {}).get('profile_diagnostics')
                if not d:continue
                y=d['effective'];a,b={
                    'P16_COVERAGE':(y['K'],y['T']),'P16_BAD_K':(y['BAD'],y['K']),
                    'P16_BAD_LOWER':(y['BAD'],y['T']),'P16_BAD_UPPER':(y['BAD']+y['UNKNOWN'],y['T'])
                }[name]
                source=d['supplement'] or field['source_channels'][q['target']]['row']
                extra=dict(states={k:y[k] for k in ('GOOD','WARN','BAD','UNKNOWN')},native=d['native'])
            else:
                mode='COMMON_CORE_ACQUIRED_Z'
                row=self._field(scene,q)
                d=row.get('z_representation') if row and q['zone']=='WHOLE' else None
                if not d:continue
                a,b={'Z_N':(d['N'],None),'Z_O':(d['O'],None),'Z_E':(d['E'],None),
                     'Z_ER':(d['O'],d['E']),'Z_DELTA_PP':(100*(d['O']-d['E']),d['N'])}[name]
                source=dict(row_id=row['id'])
                extra=dict(Z=d)
            points.append(dict(scene_id=scene,label=field['caption'],source=source,**extra,
                               numerator=a,denominator=b,value=ratio(a,b) if b is not None else a))
        unit=unit_and_formula(q)['unit']
        if name in ('Z_N','Z_E','Z_O'):
            n=math.fsum(r['numerator'] for r in points) if points else None
            result=_cell(n,n,None,unit,[p['scene_id'] for p in points],wanted,
                         reason='FROZEN_AXIAL_MARGIN_UNAVAILABLE' if not points else None)
        else:
            why='P16_DIAGNOSTIC_SCOPE_UNAVAILABLE' if name.startswith('P16') else 'FROZEN_AXIAL_MARGIN_UNAVAILABLE'
            result=_ratio_points(points,wanted,unit,reason=why if not points else None)
        result.update(diagnostic_scope=mode)
        return result,points

    def spatial(self,q,scenes,cancel):
        name=q['metric'];unit=unit_and_formula(q)['unit'];wanted=set(scenes)
        if q['donor'] or q['target_profile']!='ALL_IDS' or q['zone']!='WHOLE':
            return _cell(None,None,None,unit,[],len(scenes),reason='SPATIAL_REQUIRES_EXACT_SAVED_POPULATION'),[]
        rows=self.select('SPATIAL_FIELD_DENSITY',cancel,domain='COMMON_ROI',population='COUNTING',
                         metric='density',target=q['target'])
        eligible={r['scene_id']:r for r in rows if r['scene_id'] in wanted and r.get('spatial_role')=='OBSERVED_FIELDS'}
        runs={r['spatial_run_id'] for r in eligible.values()}
        if len(runs)!=1:
            return _cell(None,None,None,unit,[],len(scenes),reason='SPATIAL_REFERENCE_UNAVAILABLE'),[]
        source='SPATIAL_NEIGHBOURS' if name=='NN_MEDIAN' else 'SPATIAL_SPATIAL_CURVES'
        key='nearest_distance' if name=='NN_MEDIAN' else 'K' if name=='SPATIAL_g' else name.split('_')[1]
        rows=self.select(source,cancel,target=q['target'],domain='COMMON_ROI',population='COUNTING',metric=key)
        rows=[r for r in rows if r['scene_id'] in eligible and r['spatial_run_id'] in runs and
              r.get('spatial_role')=='OBSERVED_FIELDS' and number(r.get('value'))]
        points=[]
        if name=='NN_MEDIAN':
            for r in rows:
                if r.get('edge_state')=='OBSERVED':
                    points.append(dict(scene_id=r['scene_id'],label=f"#{r['source_id']}",source=r['_source'],
                                       id=r['source_id'],object_key=r.get('object_key'),value=r['value']))
            result=_distribution(points,len(scenes),unit,'SPATIAL_RADIUS_OR_ELIGIBLE_POPULATION_UNAVAILABLE')
        else:
            shells={(r['scene_id'],round(r['radius_um'],9)):r for r in rows}
            by_radius=defaultdict(list)
            for r in rows:
                radius=r['radius_um'];scene=r['scene_id'];val=r['value']
                parents=[r['_source']]
                if name=='SPATIAL_g':
                    band=shells.get((scene,round(radius/2,9)))
                    if band is None or not number(band['value']):
                        continue
                    val=(val-band['value'])/(4*math.pi*(radius**3-(radius/2)**3)/3)
                    require(val>=-1e-10,'SPATIAL_INCONSISTENT','Сохранённая K₃ убывает с радиусом.')
                    val=max(0.,val)
                    parents.append(band['_source'])
                if name in ('SPATIAL_F','SPATIAL_G'):
                    a,b=r.get('numerator'),r.get('denominator')
                else:
                    b=eligible[scene]['V_um3'];a=val*b if number(b) else None
                by_radius[round(radius,9)].append(dict(scene_id=scene,label=self.summary['fields'][scene]['caption'],
                    source=r['_source'],source_rows=parents,radius_um=radius,value=val,numerator=a,denominator=b))
            points=by_radius.get(round(q['radius_um'],9),[])
            result=_ratio_points(points,len(scenes),unit,
                                 reason='SPATIAL_RADIUS_OR_ELIGIBLE_POPULATION_UNAVAILABLE' if not points else None)
            result['curve']=[dict(radius_um=r,**_ratio_points(pp,len(scenes),unit)) for r,pp in sorted(by_radius.items())]
        result.update(spatial_runs=sorted(runs),actual_support='ARCHIVED_COMMON_ROI',
                      population='COUNTING',edge_correction='COMMITTED_SPATIAL_RUN')
        return result,points

    def local_spatial(self,q,scenes,focus,cancel):
        name=q['metric'];unit=unit_and_formula(q)['unit']
        if q['zone']!='WHOLE' or focus is None:
            return _cell(None,None,None,unit,[],len(scenes),reason='SELECT_FIELD_FOR_SPATIAL_PLOT'),[]
        row=self._field(focus,q)
        if not row:
            return _cell(None,None,None,unit,[],1,reason='EXACT_FIELD_ROW_UNAVAILABLE'),[]
        if name=='AXIAL_DENSITY':
            points=[dict(scene_id=focus,label=f"{layer['lower_um']:g}–{layer['upper_um']:g}",
                         z_um=(layer['lower_um']+layer['upper_um'])/2,
                         value=ratio(layer['N_anchor'],layer['V_um3'],1e9),numerator=layer['N_anchor'],
                         denominator=layer['V_um3'],source_id=row['id']) for layer in row['layers']]
            return _ratio_points(points,1,unit,factor=1e9),points
        if q['donor']:
            return _cell(None,None,None,unit,[],1,reason='OBJECT_DONOR_MEMBERSHIP_UNBOUND'),[]
        points=[]
        for obj in self.objects(q,{focus},cancel):
            if not obj.get('anchor_in_core'):
                continue
            point=obj['context']['anchor_xyz_um']
            points.append(dict(scene_id=focus,id=obj['id'],label=f"#{obj['id']}",coordinate=point,
                               value=point[2],source=obj['_source'],object_key=obj['object_key']))
        expected=row['values']['WHOLE']['N_anchor']
        if not number(expected) or len(points)!=expected:
            return _cell(None,None,None,unit,[],1,reason='EXACT_ANCHOR_POPULATION_UNAVAILABLE'),[]
        return _distribution(points,1,unit,'EMPTY_ANCHOR_POPULATION'),points

    def clusters(self,q,scenes,depth,cancel):
        metric=q['metric'];expected=len(scenes);unit=unit_and_formula(q)['unit']
        if q['donor'] or q['zone']!='WHOLE':
            return _cell(None,None,None,unit,[],expected,reason='CLUSTER_SCOPE_NOT_RECOMPUTED'),[]
        roster=self.select('CLUSTER_MODELS',cancel,target=q['target'],mode=q['cluster_mode'])
        fitted=[r for r in roster if r.get('state')=='FITTED' and (not q['family'] or r.get('family')==q['family'])]
        if len(fitted)!=1:
            return _cell(None,None,None,unit,[],expected,
                         reason=roster[0].get('reason') or 'CLUSTER_COMMON_REFERENCE_REQUIRED' if roster else 'CLUSTER_REFERENCE_UNAVAILABLE',
                         model_candidates=[dict(id=r['model_id'],state=r['state'],reason=r['reason']) for r in roster]),[]
        model=fitted[0]
        reference=(self.context.get('p10_reference') or {}).get('reference_id')
        archived=(self.archive.manifest.get('summary',{}).get('guard_profile') or {}).get('id')
        provenance=dict(reference_id=model['model_id'],reference_sha256=model.get('model_sha256'),
                        reference_group=model.get('reference_group'),model_source=model['_source'],
                        p10_id=reference,components=model.get('K'))
        if not reference or (archived and reference!=archived):
            return _cell(None,None,None,unit,[],expected,reason='CLUSTER_ADMISSION_REFERENCE_CHANGED',
                         **provenance),[]
        if model.get('K') is not None and q['component']>=model['K'] and metric!='CLUSTER_COVERAGE':
            return _cell(None,None,None,unit,[],expected,reason='CLUSTER_COMPONENT_UNKNOWN',**provenance),[]
        if q['family']:
            return _cell(None,None,None,unit,[],expected,reason='CLUSTER_FAMILY_DENOMINATOR_UNBOUND',**provenance),[]
        key_map={r['object_key']:r for r in self.objects(q,set(scenes),cancel)}
        bins=defaultdict(Counter)
        admitted=Counter()
        assigned_ids=set()
        for obj in key_map.values():
            guard=obj.get('guard') or {}
            if guard.get('eligible') is True and guard.get('reference_id')==reference:
                admitted[obj['scene_id']]+=1
        for r in self.select('CLUSTER_ASSIGNMENTS',cancel,target=q['target'],mode=q['cluster_mode'],
                             reference_model_id=model['model_id']):
            obj=key_map.get(r['object_key'])
            if obj is None:
                continue
            guard=obj.get('guard') or {}
            if guard.get('reference_id')!=reference or guard.get('eligible') is not True:
                return _cell(None,None,None,unit,[],expected,reason='CLUSTER_ADMISSION_REFERENCE_CHANGED',
                             **provenance),[]
            require(obj['scene_id']==r['scene_id'] and r['object_key'] not in assigned_ids,
                    'ANALYTIC_CLUSTER_ROSTER','Присвоение повторено или относится к другому полю.')
            assigned_ids.add(r['object_key'])
            bins[r['scene_id']][r['component']]+=1
        points=[]
        eligible=0.;assigned=0.;component=0.
        for scene in scenes:
            f=self._field(scene,q)
            r=f['values']['WHOLE'] if f else {}
            n,v=r.get('N_P10'),r.get('V_P10_um3')
            k=self.scale(scene,q,depth)
            if k is None or not number(n) or not number(v):continue
            if admitted[scene]!=n:
                return _cell(None,None,None,unit,[],expected,reason='CLUSTER_ADMISSION_SCOPE_MISMATCH',
                             **provenance),[]
            counts=bins[scene];used=sum(counts.values())
            c=counts[q['component']]
            eligible+=n*k;assigned+=used*k;component+=c*k
            a,b={'CLUSTER_COVERAGE':(used,n),'CLUSTER_SHARE':(c,used),'CLUSTER_DENSITY':(c,v)}[metric]
            val=ratio(a,b,1e9 if metric=='CLUSTER_DENSITY' else 1)
            points.append(dict(scene_id=scene,label=self.summary['fields'][scene]['caption'],source_id=f['id'],value=val,
                               numerator=a*k,denominator=b*k,counts=dict(sorted((str(i),v) for i,v in counts.items())),
                               assigned=used,admitted=n))
        result=_ratio_points(points,expected,unit,factor=1e9 if metric=='CLUSTER_DENSITY' else 1,
                            reason='CLUSTER_ADMISSION_UNAVAILABLE' if not points else None)
        result.update(**provenance,registered_model=model.get('binding_method'),eligible_objects=eligible,
                      assigned_objects=assigned,component_objects=component,
                      complete_objects=sum(obj['observed_complete'] is True for obj in key_map.values()),
                      admissible_fields=len(points),expected_fields=expected)
        return result,points

    def links(self,q,scenes,cancel,*,calibration=None):
        name=q['metric'];unit=unit_and_formula(q)['unit'];th=name.startswith('TH_')
        if q['zone']!='WHOLE' or q['donor']:
            return _cell(None,None,None,unit,[],len(scenes),reason='ARCHIVED_OBJECT_LINK_SCOPE'),[]
        roster=set(scenes);points=[]
        table='TH_IN_NEUN' if th else 'NEUN_DAPI_LINKS'
        # Because the archived graph is fixed, a change to the opposite channel
        # can alter the actual linkage graph. Require its archived roster.
        if q['donor_profile']!='ALL_IDS':
            return _cell(None,None,None,unit,[],len(scenes),reason='OBJECT_LINK_RECOMPUTATION_REQUIRED'),[]
        target=G.TARGETS[1 if th else 2]
        included={r['object_key'] for r in self.objects(q,roster,cancel,target=target)}
        reasons=Counter()
        for r in self.archive.table(table,cancel):
            check_cancel(cancel)
            scene=r['scene_id']
            key=r.get('neun_object_key' if th else 'nucleus_object_key')
            if scene not in roster or key not in included or q['target_profile'] not in r['supported_filters']:continue
            label=r.get('neun_id' if th else 'nucleus_id')
            if name=='TH_RAW_IN_NEUN':
                signal=r.get('TH_fluorescence') or {}
                measured=signal.get('context') or {}
                a,b=measured.get('J_raw'),measured.get('V_um3');value=ratio(a,b)
            elif name=='TH_POS_IN_NEUN':
                status=r.get('TH_positivity')
                a,b=(int(status),1) if type(status) is bool and r.get('positivity_profile_id') else (None,None)
                value=a
                if a is None:reasons[r.get('positivity_reason') or 'POSITIVITY_PROFILE_REQUIRED']+=1
            elif name=='NEUN_DAPI_LINK_SHARE':
                a,b=int(r['state']=='ONE_TO_ONE'),1;value=a;reasons[r['state']]+=1
            else:
                a,b=None,None
                value=r.get('nucleus_soma_volume_ratio') if r['state']=='ONE_TO_ONE' and r['complete_pair'] else None
            points.append(dict(scene_id=scene,label=f'#{label}',id=label,object_key=key,object_target=target,
                               source=r['_source'],value=value,numerator=a,denominator=b,
                               link_state=r.get('state'),algorithm=r.get('algorithm'),
                               family=r.get('acquisition_family')))
            if name=='TH_RAW_IN_NEUN' and calibration:
                points[-1].update(native_sha256=signal.get('source_identity'),
                    raw_range_ADU=[measured.get('minimum'),measured.get('maximum')],
                    detector_saturation_fraction=measured.get('detector_saturation_fraction'),
                    digital_endpoint_fraction=measured.get('digital_endpoint_fraction'),object_volume_um3=r.get('neun_volume_um3'))
        failure=next(iter(reasons),None) if not any(number(r['value']) for r in points) else None
        failure=failure or ('OBJECT_LINK_SCOPE_OR_SIGNAL_UNAVAILABLE' if not points else None)
        result=(_distribution(points,len(scenes),unit,failure) if name=='NEUN_DAPI_VOLUME_RATIO' else
                _ratio_points(points,len(scenes),unit,reason=failure))
        result.update(link_scope='SAVED_OBSERVED_CONTEXT',classification=dict(reasons),
                      actual_support='SAVED_OBSERVED_CONTEXT')
        if name=='TH_RAW_IN_NEUN':
            by_scene={r['scene_id']:r['family'] for r in self.select('SUPPORTS',cancel,target=G.TARGETS[0],
                                                                       domain='COMMON_CORE',filter='ALL_IDS')}
            for point in points:
                point['family']=by_scene.get(point['scene_id'])
            points=[r for r in points if not q['family'] or q['family']==r['family']]
            native=_native_object_card(points,scenes,distribution=False)
            if calibration:
                result=self._th_in_neun_calibrated(points,scenes,calibration,native,cancel)
            else:
                result=native
            result.update(link_scope='SAVED_OBSERVED_CONTEXT',actual_support='SAVED_OBSERVED_CONTEXT')
        return result,points

    def _th_in_neun_calibrated(self,points,scenes,calibration,native,cancel):
        target=G.TARGETS[0]
        source={r['scene_id']:r.get('native_sha256') for r in self.select('MODEL_PROVENANCE',cancel,target=target)}
        scales=M.calibration_index(calibration)
        for p in points:
            check_cancel(cancel)
            value=p['value']
            if (not number(value) or not number(p.get('object_volume_um3')) or
                not M.close(p['denominator'],p['object_volume_um3'])):
                scale,why=None,'OBJECT_NATIVE_SUPPORT_UNAVAILABLE'
            elif not p.get('native_sha256') or p['native_sha256']!=source.get(p['scene_id']):
                scale,why=None,'OBJECT_RAW_CALIBRATION_SCOPE_REQUIRED'
            else:
                scale,why=M.calibration_entry(scales,target,p['family'],p['raw_range_ADU'],p['detector_saturation_fraction'],
                                              digital_endpoint_fraction=p['digital_endpoint_fraction'])
            p.update(observed_value=value,observed_unit='ADU',reason=why)
            integral=scale['a']*p['numerator']+scale['b']*p['denominator'] if scale else None
            calibrated=ratio(integral,p['denominator'])
            if number(calibrated):
                p['numerator']=integral
                p['value']=calibrated
            else:
                p['value']=p['numerator']=p['denominator']=None
                p['reason']=why or 'RAW_CALIBRATION_NOT_FINITE'
        return _calibrated_objects(points,scenes,calibration,native,distribution=False)[0]

    def diagnostics(self,q,scenes,cancel):
        name=q['metric'];unit=unit_and_formula(q)['unit'];projects=set(scenes);p=[];reasons=Counter()
        table={'CHECK_BASE_FT_AP50':'CHECK_BASE_FT','WINDOW_Q_GAIN':'P18_WINDOWS','ABC_COUNT_DELTA':'ABC_PAIRS'}[name]
        for r in self.select(table,cancel,target=q['target']):
            scene=r.get('scene_id')
            if name=='CHECK_BASE_FT_AP50':
                if r.get('metric_id')!='AP50' or r.get('mode')!='ADAPTIVE':continue
                val=r.get('delta')
            elif name=='WINDOW_Q_GAIN':
                if scene not in projects or r.get('scope')!='P18_CURRENT':continue
                val=r.get('Q_gain')
            else:
                if (scene not in projects or r.get('scope')!='PROJECT' or r.get('contrast')!='C_minus_B'
                    or r.get('metric_id') not in ('N_INTERSECT','N_intersect','N')):continue
                if r.get('cohort')!=q['cohort']:continue
                val=r.get('delta')
            if number(val):
                p.append(dict(scene_id=scene,label=scene,source=r['_source'],value=val))
            elif r.get('reason'):
                reasons[r['reason']]+=1
        val=math.fsum(x['value'] for x in p)/len(p) if p else None
        n=len({r['scene_id'] for r in self.select('CHECK_ROSTER',cancel,target=q['target'])}) if name=='CHECK_BASE_FT_AP50' else len(scenes)
        n=max(n,len({x['scene_id'] for x in p}))
        result=_cell(val,math.fsum(x['value'] for x in p) if p else None,len(p) or None,unit,[x['scene_id'] for x in p],n,
                     reason=next(iter(reasons),'ANALYTIC_SOURCE_UNAVAILABLE') if val is None else None,
                     diagnostic_scope=table,reasons=dict(reasons))
        return result,p


def _native_object_card(points,scenes,*,distribution):
    fields=len(scenes)
    reducer=_distribution if distribution else _ratio_points
    groups=defaultdict(list)
    for p in points:
        if number(p.get('value')):
            groups[p.get('family')].append(p)
    by_family={k:reducer(v,fields,'ADU') for k,v in sorted(groups.items(),key=lambda i:str(i[0])) if k}
    if len(by_family)==len(groups)==1:
        result=dict(next(iter(by_family.values())))
    else:
        why=('RAW_FAMILY_UNRESOLVED' if set(groups)=={None} else
             'MIXED_NATIVE_RAW_FAMILIES' if groups else 'OBJECT_NATIVE_SUPPORT_UNAVAILABLE')
        result=_cell(None,None,None,'ADU',[],fields,reason=why)
    result['coverage']=dict(result['coverage'],expected_objects=len(points),numeric_objects=sum(map(len,groups.values())))
    result['by_family']=by_family
    return result


def _calibrated_objects(points,scenes,calibration,native,*,distribution):
    rejected=Counter(p['reason'] for p in points if p.get('reason'))
    why=next(iter(sorted(rejected)),None)
    n=len(scenes)
    unit=calibration['scale_unit']
    result=(_distribution(points,n,unit,why) if distribution else _ratio_points(points,n,unit))
    eligible=sum(number(p['value']) for p in points)
    result['coverage'].update(expected_objects=len(points),numeric_objects=eligible)
    if rejected:
        result.update(state='PARTIAL' if result['value'] is not None else 'UNAVAILABLE',reason=why)
    result.update(raw_calibration=calibration['id'] if result['value'] is not None else None,
                  value_kind='CALIBRATED',reasons=dict(rejected),by_family=native.get('by_family',{}),
                  native_observation={k:native.get(k) for k in ('value','numerator','denominator','unit','state','reason','coverage')})
    return result,points


def _ratio_points(points,n,unit,*,factor=1.,reason=None):
    usable=[r for r in points if number(r.get('numerator')) and number(r.get('denominator'))]
    a=math.fsum(r['numerator'] for r in usable) if usable else None
    b=math.fsum(r['denominator'] for r in usable) if usable else None
    return _cell(ratio(a,b,factor),a,b,unit,[r['scene_id'] for r in usable],n,reason=reason)


def _distribution(points,n,unit,reason=None):
    valid=[r for r in points if number(r.get('value'))]
    d=sample(r['value'] for r in valid)
    n_values=d['numeric']
    d['SD']=d['SD']*math.sqrt(n_values/(n_values-1)) if n_values>1 else None
    return _cell(d['median'],None,None,unit,[r['scene_id'] for r in valid],n,
                 reason=reason if not valid else None,distribution=d)
