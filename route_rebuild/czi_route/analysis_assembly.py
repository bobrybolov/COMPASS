"""Read committed XY graph evidence; never infer links from object Z extent."""
from collections import Counter,defaultdict
from pathlib import Path
from .analysis_contracts import *


def measure(unit,objects,folder,*,boundary=lambda:None):
    binding=unit.get('assembly_diagnostics');files=unit.get('assembly_graph_files',{})
    if not binding:return dict(state='MISSING',reason='ASSEMBLY_DIAGNOSTICS_MISSING',tables={})
    diagnostics=read(check_binding(binding));method=unit.get('method');nodes=read(check_binding(files['nodes'])) if files.get('nodes') else [];edges=read(check_binding(files['candidates'])) if files.get('candidates') else []
    folder=Path(folder);tables={};base=dict(scene_id=unit['scene_id'],target=unit['target'],analysis_group=unit['analysis_group'],source_unit_key=unit['key'],method=method,profile_sha256=unit.get('profile_sha256'),source_diagnostics_sha256=binding['sha256'])
    by_id={r['id']:r['object_key'] for r in objects};input_fg=sum(n['area'] for n in nodes);added=diagnostics.get('foreground_added');removed=diagnostics.get('foreground_removed');summary=dict(base,foreground_added=added,foreground_removed=removed,foreground_retained=input_fg-removed if files.get('nodes') and removed is not None else None,input_foreground=input_fg if files.get('nodes') else None,foreground_scope='FULL_OBSERVED_XY_INPUT_EXTENT',uncertainty=diagnostics.get('uncertainty'),tables=tables)
    def save(name,rows):
        def checked():
            for i,row in enumerate(rows):
                if i%500==0:boundary()
                yield dict(base,**row)
        tables[name]=write_rows(folder,name,checked())
    if method=='U0':
        overlaps=diagnostics.get('overlap',[]);save('overlaps',(dict(kind='MANY_TO_MANY_OVERLAP',**r,object_key=by_id.get(r['output_id'])) for r in overlaps));summary.update(state='OBSERVED',reason=None,chain_length_histogram=None,link_uncertainty=diagnostics.get('uncertainty',{'state':'NOT_ESTIMATED'}),split_input_components=diagnostics.get('split_input_components'),merged_input_components_within_XY=diagnostics.get('merged_input_components_within_XY'));return summary
    if method not in ('G0','G1') or not files.get('nodes') or 'solution' not in diagnostics:
        return dict(summary,state='MISSING',reason='VERIFIED_GRAPH_NODES_AND_SOLUTION_REQUIRED',chain_length_histogram=None)
    solution=diagnostics['solution'];selected=set(solution['selected']);uncertainty=defaultdict(list)
    for row in solution.get('uncertainties',[]):uncertainty[row.get('edge')].append(row.get('reason'))
    node_by={n['id']:n for n in nodes};mapping=diagnostics.get('local_global_map',[]);chains=defaultdict(list)
    for row in mapping:chains[row['global_id']].append(row)
    histogram=Counter(len(group) for group in chains.values())
    save('links',(dict(kind='XY_LINK_CANDIDATE',candidate_id=e['id'],node_from=e['a'],node_to=e['b'],source_z_from=node_by[e['a']]['source_z'],source_z_to=node_by[e['b']]['source_z'],selected=e['id'] in selected,IoU=e['IoU'],distance_um=e['d_um'],cost=e['cost'],gate_reason=e['reason'],uncertainty_reasons=uncertainty[e['id']]) for e in edges))
    save('chains',(dict(kind='DELIVERED_XY_GRAPH_CHAIN',global_id=i,object_key=by_id.get(i),nodes=[r['node_id'] for r in group],source_z=sorted({r['source_z'] for r in group}),length_components=len(group),singleton=len(group)==1,measurement_state='IN_CORE_OBJECT_TABLE' if i in by_id else 'HALO_ONLY_OR_OUTSIDE_MEASURED_COHORT') for i,group in sorted(chains.items())))
    save('uncertainties',(dict(kind='XY_LINK_UNCERTAINTY',**r) for r in solution.get('uncertainties',[])))
    spans=Counter((max(r['source_z'] for r in group)-min(r['source_z'] for r in group)+1)*unit['grid']['spacing_zyx_um'][0] for group in chains.values());depth=defaultdict(lambda:dict(candidates=0,selected=0,uncertain=0))
    for e in edges:
        d=depth[node_by[e['a']]['source_z']];d['candidates']+=1;d['selected']+=e['id'] in selected;d['uncertain']+=bool(uncertainty[e['id']])
    summary.update(chain_span_histogram_um=[dict(span_um=k,count=n) for k,n in sorted(spans.items())],link_depth=[dict(source_z_from=z,**d) for z,d in sorted(depth.items())])
    summary.update(state='OBSERVED',reason=None,selected_links=len(selected),candidate_links=len(edges),ambiguous_links=len(solution.get('uncertainties',[])),chain_count=len(chains),singletons=histogram.get(1,0),chain_length_histogram=[dict(length_components=k,count=n) for k,n in sorted(histogram.items())],foreground_preserved=added==removed==0,link_uncertainty={'state':'ESTIMATED_BY_DELIVERED_GRAPH_CERTIFICATE','solution_state':solution['state']})
    return summary
