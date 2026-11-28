"""Small, ephemeral GUI projection of an independently validated report.

This is not a scientific report or an export. Exact tables, source plans and
chart data remain in the immutable report and are resolved by its read worker.
"""


def project(report):
    import json
    keys=('id','run_id','plan_id','project_id','cohort','coverage','markers',
          'route_models','release_readiness','count_scope','optional_cache',
          'profile','scientific_qualification','report_readiness')
    value={k:report[k] for k in keys if k in report}
    value['schema']='compass.analysis-report-display/1'
    value['snapshot_scene_count']=len({u['scene_id'] for u in report['source_plan']['units']})
    value['source_plan']=dict(units=[dict(key=u['key']) for u in report['source_plan']['units']])
    value['summary']=dict(channels=[dict(metrics=c['metrics']) for c in report['summary']['channels']],
                          ratios=report['summary']['ratios'])
    for name in ('charts','extra_charts'):
        value[name]=[dict(id=c['id'],state=c['state'],reason=c['reason'],
                         specification=dict(title_ru=c['specification']['title_ru']),
                         traces=[{}] if c['traces'] else []) for c in report.get(name,[])]
    value['canonical_G_catalogue']=dict(bindings=report['canonical_G_catalogue']['bindings'])
    # Serialize full provenance in the owned read process, never during Qt
    # handoff of a multi-megabyte cohort/profile on the large real project.
    value['provenance_text']=json.dumps({k:report[k] for k in (
        'project_id','plan_id','markers','route_models','cohort','coverage',
        'release_readiness','count_scope','optional_cache','profile')},
        ensure_ascii=False,indent=2,sort_keys=True)
    return value
