"""Read pinned historical screening data without executing its producer code.

Historical Q profiles/coverage/qualification remain historical. They do not
become current Q or alter the frozen window, masks, guard or CHECK policy.
"""
import copy
from pathlib import Path
from .analysis_contracts import *


def attach(descriptors, ranking_path, *, alias=lambda p:Path(p)):
    ranking_path=Path(ranking_path);value=read(ranking_path);receipt=file_binding(ranking_path)
    require(isinstance(value.get('channels'),list) and value.get('method',{}).get('protocol')=='CZI63X-RANK-001',
            'ANALYSIS_HISTORY_SCHEMA','Нужен сохранённый рейтинг с полными поканальными строками.')
    output=[]
    for original in descriptors:
        verify_sealed(original,'compass.analysis-descriptor/1');d=copy.deepcopy(original);rows=[];proofs=[]
        indexed={(r['key'],r['target']):r for r in value['channels']}
        require(len(indexed)==len(value['channels']),'ANALYSIS_HISTORY_DUPLICATE','Повтор сцены/канала рейтинга.')
        for unit in d['units']:
            native=unit.get('native') or {};preparation=native.get('preparation_manifest')
            if not preparation:continue
            manifest=read(check_binding(preparation));lineage=manifest['source_item'].get('core_lineage') or {}
            require(lineage.get('ranking_sha256')==receipt['sha256'],'ANALYSIS_HISTORY_SHA','Рейтинг не совпал с закреплённым основанием окна.')
            r=indexed.get((unit['scene_id'],unit['target']));require(r,'ANALYSIS_HISTORY_SOURCE','Нет сцены/канала рейтинга.')
            core=list(range(r['window_start_1based']-1,r['window_end_1based']))
            require(core==unit['grid']['core_source_z'] and r['scene']==native['scene']['selectors'].get('S',0),
                    'ANALYSIS_HISTORY_WINDOW','Историческое окно относится к другой геометрии.')
            path=alias(r['score_summary']);planes=[];reason='SCORE_SUMMARY_NOT_AVAILABLE'
            if path.is_file():
                b=file_binding(path);require(b['sha256']==r['score_summary_sha256'],'ANALYSIS_HISTORY_SHA','Изменился сохранённый Q summary.')
                summary=read(path);planes=summary['planes'];proofs.append(b);reason=None
                require([p['source_z'] for p in planes]==native['source_z'] and
                        all(p['target']==unit['target'] and p['score_profile']==r['profile'] for p in planes),
                        'ANALYSIS_HISTORY_SOURCE','Q summary другого acquired Z/канала/профиля.')
            rows.append(dict(scene_id=unit['scene_id'],target=unit['target'],source_unit_key=unit['key'],
                             Q_profile=r['profile'],Q_full=r['Q_full'],Q_window=r['Q_window'],
                             core_source_z=core,full_source_z=native['source_z'],flags=r['flags'],
                             numeric_full=r['numeric_planes_full'],expected_full=r['expected_planes_full'],
                             numeric_window=r['numeric_planes_window'],expected_window=r['expected_planes_window'],
                             planes=planes,summary_reason=reason,qualified=r['qualified'],
                             scope='HISTORICAL_CONDITIONAL_SCREENING_NOT_CURRENT_W_Q',
                             window_basis=r['window_basis'],source_sha256=native['file']['sha256']))
        d['upstream']['published_history']=dict(schema='compass.analysis-published-history/1',
            ranking=receipt,method=value['method'],rows=rows,scientific_qualification=False,
            window_changed=False,current_Q_recomputed=False)
        d['evidence'].extend([receipt,*proofs]);output.append(sealed({k:v for k,v in d.items() if k!='id'}))
    return output
