"""Bounded offline table paging over the exact immutable numerical report."""
from pathlib import Path
from .analysis_contracts import *

TABLE_TITLES=dict(DOMAINS='Физические области и знаменатели',DOMAIN_SIGNALS='Raw/net разложение сигнала',QC_SUMMARY='TH QC и supporting evidence',OBJECTS='Объекты',METRICS='Метрики проекта',SCENES='Сцены',CLUSTER_ASSIGNMENTS='Кластерные назначения',CROSS_ASSOCIATIONS='Сома и ядро',TH_IN_NEUN='TH в NeuN',EXTRAPOLATION='40 мкм',UNIT_METRICS='Метрики сцен',SPATIAL='Координаты и ближайшие соседи',DEPTH='Профиль приобретённой глубины',SOURCE_METRICS='Сводки CZI/источников',ANATOMICAL_METRICS='Анатомия / сторона / уровень',SCENE_POPULATIONS='Популяции полных объектов по сценам',SELECTION_ACCOUNTING='Изменение состава и объёма',FIELD_GEOMETRY='Геометрия полей',FIELD_OVERLAP='Пересечения полей',ASSEMBLY_LINKS='Связи XY по Z',ASSEMBLY_CHAINS='Цепи связей',ASSEMBLY_OVERLAPS='U0 many-to-many',ASSEMBLY_UNCERTAINTIES='Неопределённость связей',ASSEMBLY_SUMMARY='Диагностика сборки',WINDOW_PLANES='Q по приобретённым Z',WINDOW_PAIRED='P18 полные/окна',WINDOW_THRESHOLDS='P18 thresholds',TRAIN_CURVES='TRAIN loss/LR',TRAIN_METADATA='Доза и checkpoints TRAIN',CHECK_RESULTS='CHECK 3D GT',PAIRED_CONTRASTS='BASE/FT × Gref/Gstar',CLUSTER_FEATURES='Признаки reference',CLUSTER_LOST='Потерянные объекты fitting/apply',CLUSTER_POPULATIONS='Состав и плотность кластеров')
TABLE_TITLES={k:TABLE_TITLES[k] for k in ('OBJECTS','METRICS','SCENES',*sorted(set(TABLE_TITLES)-{'OBJECTS','METRICS','SCENES'}))};TABLES=tuple(TABLE_TITLES)

def query_report(path,table='OBJECTS',*,query='',offset=0,limit=100):
    from .analysis_report_cache import table_view
    path=Path(path);p=table_view(path);root=path.parent;require(table in TABLES and offset>=0 and 1<=limit<=10000,'ANALYSIS_QUERY','Неверная страница отчёта.')
    def rows():
        if table in p.get('numerical_tables',{}):yield from iter_rows(root/'tables',p['numerical_tables'][table])
        elif table in ('OBJECTS','METRICS'):yield from iter_rows(root/'tables',p['object_table' if table=='OBJECTS' else 'metric_table'])
        elif table=='SCENES':yield from read(root/'tables/scenes.json')
        elif table=='EXTRAPOLATION':yield from read(root/'tables/extrapolation.json')
        elif table in ('CLUSTER_FEATURES','CLUSTER_LOST','CLUSTER_POPULATIONS'):
            for row in read(root/'tables/clusters.json'):
                if table=='CLUSTER_POPULATIONS':
                    for r in row.get('population',[]):yield dict(r,target=row['target'],feature_mode=row['mode'])
                else:
                    if row.get('model'):
                        model=inside(root,row['model']);f=model.parent/'features.json'
                        if f.exists():
                            meta=read(f)
                            for r in iter_rows(f.parent,meta['row_table' if table=='CLUSTER_FEATURES' else 'lost_table']):yield dict(r,target=row['target'],feature_mode=row['mode'],role='REFERENCE')
                    if table=='CLUSTER_LOST' and row.get('assignments'):
                        ap=inside(root,row['assignments']);meta=verify_sealed(read(ap))
                        for r in iter_rows(ap.parent,meta['lost_table']):yield dict(r,target=row['target'],feature_mode=row['mode'],role='APPLY')
        elif table=='CLUSTER_ASSIGNMENTS':
            for row in read(root/'tables/clusters.json'):
                if not row.get('assignments'):continue
                ap=inside(root,row['assignments']);m=verify_sealed(read(ap))
                for r in iter_rows(ap.parent,m['row_table']):yield dict(r,target=row['target'],feature_mode=row['mode'])
        elif table in ('CROSS_ASSOCIATIONS','TH_IN_NEUN'):
            name='associations' if table=='CROSS_ASSOCIATIONS' else 'TH_in_NeuN'
            for row in read(root/'tables/cross-channel.json'):
                if name not in row['tables']:continue
                for r in iter_rows(inside(root,row['folder']),row['tables'][name]):yield dict(r,scene_id=row['scene_id'],analysis_group=row['analysis_group'])
    total=filtered=0;shown=[];needle=query.casefold();full_cohort={u['scene_id'] for u in p['source_plan']['units']}<=set(p['cohort']['included_scenes']) and not p['cohort'].get('guarded')
    if not needle and (table=='METRICS' or table=='OBJECTS' and full_cohort):
        manifest=p['object_table' if table=='OBJECTS' else 'metric_table'];total=filtered=manifest['rows'];shown=list(iter_rows(root/'tables',manifest,offset=offset,limit=limit))
    elif needle and table=='OBJECTS' and full_cohort and p.get('_canonical_objects'):
        for part in p['object_table']['shards']:
            f=inside(root/'tables',part['file']);require(file_binding(f)['sha256']==part['sha256'],'ANALYSIS_SHARD_CHANGED','Изменилась таблица анализа.');count=0
            with f.open('rb') as stream:
                for line in stream:
                    count+=1;total+=1
                    if needle not in line[:-1].decode().casefold():continue
                    if offset<=filtered<offset+limit:shown.append(json.loads(line))
                    filtered+=1
            require(count==part['rows'],'ANALYSIS_SHARD_CHANGED','Число строк не совпало.')
        require(total==p['object_table']['rows'],'ANALYSIS_SHARD_CHANGED','Нарушен общий знаменатель.')
    else:
        for row in rows():
            total+=1
            if table in ('OBJECTS','CROSS_ASSOCIATIONS','TH_IN_NEUN') and row.get('scene_id') not in p['cohort']['included_scenes']:continue
            if table=='OBJECTS' and p['cohort'].get('guarded') and row['guard']['eligible'] is not True:continue
            if needle and needle not in canonical(row).decode().casefold():continue
            if offset<=filtered<offset+limit:shown.append(row)
            filtered+=1
    return sealed(dict(table_state=p.get('numerical_tables',{}).get(table,{}).get('state','OBSERVED' if total else 'MISSING'),table_reason=p.get('numerical_tables',{}).get(table,{}).get('reason',None if total else 'NO_ROWS_OR_NOT_SAVED_IN_THIS_REPORT_REVISION'),schema='compass.analysis-query/1',run_id=p['run_id'],plan_id=p['plan_id'],cohort_id=p['cohort']['id'],report_id=p['id'],view_spec=dict(view=table,query=query,offset=offset,limit=limit),total_rows=total,filtered_rows=filtered,shown_rows=len(shown),rows=shown,filter_changes_cohort=False,coverage=p['coverage'],source_state='IMMUTABLE_OFFLINE_SNAPSHOT'))
