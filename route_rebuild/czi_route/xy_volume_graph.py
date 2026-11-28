"""Acquired-XY components, physical candidates, exact G0 and triple MILP G1."""
import hashlib,math,time
import numpy as np
from scipy import ndimage,sparse
from scipy.optimize import linear_sum_assignment,milp,Bounds,LinearConstraint
from .remote_contracts import require,digest

def components(labels,g):
    nodes=[];index=np.zeros(labels.shape,np.uint32);sy,sx=g['spacing_zyx_um'][1:]
    for z,plane in enumerate(labels):
        for local in np.unique(plane):
            if not local:continue
            pieces,n=ndimage.label(plane==local,[[0,1,0],[1,1,1],[0,1,0]])
            for k in range(1,n+1):
                y,x=np.nonzero(pieces==k);i=len(nodes);require(i<2**32-1,'XV_ID_OVERFLOW','Слишком много компонент.')
                index[z,y,x]=i+1
                nodes.append(dict(id=i,z=z,source_z=g['source_z'][z],local_id=int(local),component=k,area=int(len(x)),area_um2=float(len(x)*sy*sx),
                    center_um=[g['z_um'][z],float((y.mean()+.5)*sy),float((x.mean()+.5)*sx)],bbox_yx=[int(y.min()),int(x.min()),int(y.max()+1),int(x.max()+1)],
                    footprint_sha256=hashlib.sha256(np.stack([y,x],1).astype('<u4').tobytes()).hexdigest(),XY_border=bool(y.min()==0 or x.min()==0 or y.max()==plane.shape[0]-1 or x.max()==plane.shape[1]-1)))
    return nodes,index

def candidates(nodes,index,p,boundary=lambda:None):
    edges=[]
    for z in range(index.shape[0]-1):
        boundary();a,b=index[z],index[z+1];both=(a>0)&(b>0)
        if not both.any():continue
        pairs,counts=np.unique(np.stack([a[both],b[both]],1),axis=0,return_counts=True)
        for (ai,bi),overlap in zip(pairs,counts):
            x,y=nodes[int(ai)-1],nodes[int(bi)-1];iou=float(overlap/(x['area']+y['area']-overlap));distance=float(np.linalg.norm(np.subtract(x['center_um'],y['center_um'])))
            reason='IOU_GATE' if iou<p['tau_iou'] else 'DISTANCE_GATE' if distance>p['L_max_um'] else 'Z_GATE' if y['center_um'][0]-x['center_um'][0]>p['Z_max_um'] else None
            cost=None if reason else p['edge_weights'][0]*(1-iou)+p['edge_weights'][1]*(distance/p['L_max_um'])**2+p['edge_weights'][2]*abs(math.log(y['area']/x['area']))
            edges.append(dict(id=len(edges),a=x['id'],b=y['id'],IoU=iou,d_um=distance,cost=cost,reason=reason))
    return edges

def candidate_groups(edges):
    parent={};groups={}
    def find(i):
        parent.setdefault(i,i)
        while parent[i]!=i:parent[i]=parent[parent[i]];i=parent[i]
        return i
    valid=[e for e in edges if e['reason'] is None]
    for e in valid:parent[find(e['b'])]=find(e['a'])
    for e in valid:groups.setdefault(find(e['a']),[]).append(e['id'])
    return sorted((sorted(g) for g in groups.values()),key=lambda g:g[0])

def pairwise(nodes,edges,p,boundary=lambda:None):
    selected=[];uncertain=[];valid=[e for e in edges if e['reason'] is None]
    for z in sorted({nodes[e['a']]['z'] for e in valid}):
        boundary();part=[e for e in valid if nodes[e['a']]['z']==z]
        # Ambiguity applies to the full competing bipartite component.
        for group in candidate_groups(part):
            ee=[e for e in part if e['id'] in group];ambiguous=False
            for node in {e['a'] for e in ee}|{e['b'] for e in ee}:
                for key in ('a','b'):
                    scores=sorted((e['IoU'] for e in ee if e[key]==node),reverse=True)
                    if len(scores)>1 and scores[0]-scores[1]<=p['ambiguity_margin_iou']+1e-12:ambiguous=True
            if ambiguous:uncertain.extend(dict(edge=e['id'],reason='AMBIGUOUS_LINK') for e in ee);continue
            left=sorted({e['a'] for e in ee});right=sorted({e['b'] for e in ee});matrix=np.zeros((len(left),len(right)));lookup={}
            for e in ee:matrix[left.index(e['a']),right.index(e['b'])]=min(len(left),len(right))+1+e['IoU'];lookup[(e['a'],e['b'])]=e['id']
            a,b=linear_sum_assignment(matrix,maximize=True)
            selected.extend(lookup[(left[i],right[j])] for i,j in zip(a,b) if matrix[i,j]>0)
    return dict(state='COMPLETE',selected=sorted(selected),candidate_selected=sorted(selected),uncertainties=uncertain,certificates=[],triples=[])

def triples_for(nodes,edges,p):
    result=[];outgoing={}
    for b in edges:outgoing.setdefault(b['a'],[]).append(b)
    for a in edges:
        for b in outgoing.get(a['b'],[]):
            require(len(result)+len(edges)<p['maximum_variables'],'XV_GRAPH_BUDGET','Граф превышает бюджет переменных; узлы сохранены.')
            x,y,z=[nodes[i] for i in (a['a'],a['b'],b['b'])]
            dz1=y['center_um'][0]-x['center_um'][0];dz2=z['center_um'][0]-y['center_um'][0]
            v1=(np.array(y['center_um'][1:])-x['center_um'][1:])/dz1;v2=(np.array(z['center_um'][1:])-y['center_um'][1:])/dz2
            curvature=float(np.linalg.norm(v2-v1)/(p['L_max_um']/p['Z_max_um']))
            area=abs(math.log(z['area']/y['area'])/dz2-math.log(y['area']/x['area'])/dz1)*p['Z_max_um']
            result.append(dict(first=a['id'],second=b['id'],cost=p['triple_weight']*(curvature+area)))
    return result

def _solve(nodes,edges,triples,p,forbidden=None):
    ne=len(edges);nt=len(triples);ids={e['id']:i for i,e in enumerate(edges)}
    # Eliminate birth/death variables: constant=2*birth*N, each link removes2 births.
    objective=np.asarray([e['cost']-2*p['birth_cost'] for e in edges]+[t['cost'] for t in triples],float)
    rows=[];cols=[];values=[];lo=[];hi=[]
    def constraint(items,lower,upper):
        k=len(lo);lo.append(lower);hi.append(upper)
        for i,value in items:rows.append(k);cols.append(i);values.append(value)
    for v in sorted({e['a'] for e in edges}|{e['b'] for e in edges}):
        for key in ('a','b'):constraint([(i,1) for i,e in enumerate(edges) if e[key]==v],0,1)
    for j,t in enumerate(triples):
        a,b=ids[t['first']],ids[t['second']];y=ne+j
        constraint([(y,1),(a,-1)],-np.inf,0);constraint([(y,1),(b,-1)],-np.inf,0);constraint([(y,1),(a,-1),(b,-1)],-1,np.inf)
    upper=np.ones(ne+nt)
    if forbidden is not None:upper[ids[forbidden]]=0
    matrix=sparse.coo_matrix((values,(rows,cols)),shape=(len(lo),ne+nt)).tocsc()
    tick=time.monotonic();res=milp(objective,integrality=np.ones(ne+nt),bounds=Bounds(np.zeros(ne+nt),upper),constraints=LinearConstraint(matrix,lo,hi),options=dict(time_limit=p['solver_seconds'],node_limit=p['solver_nodes'],mip_rel_gap=0.,presolve=True))
    gap=getattr(res,'mip_gap',None);good=res.status==0 and res.x is not None and (gap is None or gap<=1e-10)
    constant=2*p['birth_cost']*len({e['a'] for e in edges}|{e['b'] for e in edges})
    def finite(x):return float(x) if x is not None and np.isfinite(x) else None
    return dict(status=int(res.status),complete=bool(good),objective=finite(res.fun+constant) if res.fun is not None else None,objective_constant=constant,dual_bound=finite(res.mip_dual_bound+constant) if getattr(res,'mip_dual_bound',None) is not None else None,
        gap=finite(getattr(res,'mip_gap',None)),seconds=time.monotonic()-tick,message=str(res.message),selected=[e['id'] for i,e in enumerate(edges) if res.x is not None and res.x[i]>.5])

def global_links(nodes,edges,p,boundary=lambda:None,progress=lambda **kw:None,cache=None):
    selected=[];candidate=[];unknown=[];certificates=[];all_triples=[];complete=True
    groups=candidate_groups(edges)
    for j,ids in enumerate(groups):
        boundary();part=[e for e in edges if e['id'] in ids];ts=triples_for(nodes,part,p);all_triples.extend(ts)
        require(len(part)+len(ts)<=p['maximum_variables'],'XV_GRAPH_BUDGET','Граф превышает заданный бюджет; узлы не удалены.')
        old=cache(j,None) if cache else None
        if old:
            cert=old;answer=cert['solution']
        else:
            answer=_solve(nodes,part,ts,p);cert=dict(component=j,solution=answer,alternatives=[])
        certificates.append(cert);candidate.extend(answer['selected'])
        if not answer['complete']:complete=False;unknown.extend(dict(edge=i,reason='SOLVER_UNRESOLVED') for i in ids);continue
        for e in answer['selected']:
            boundary();prior=next((x for x in cert['alternatives'] if x['forbidden']==e),None)
            alt=prior['solution'] if prior else _solve(nodes,part,ts,p,forbidden=e)
            if prior is None:cert['alternatives'].append(dict(forbidden=e,solution=alt))
            if not alt['complete']:complete=False;unknown.append(dict(edge=e,reason='ALTERNATIVE_UNRESOLVED'))
            elif alt['objective']-answer['objective']<=p['ambiguity_cost']+p['numeric_tolerance']:unknown.append(dict(edge=e,reason='AMBIGUOUS_LINK',cost_delta=alt['objective']-answer['objective']))
            else:selected.append(e)
        if cache and cert['solution']['complete'] and all(x['solution']['complete'] for x in cert['alternatives']):cache(j,cert)
        progress(stage='SOLVE_COMPONENT',completed=j+1,total=len(groups),solver_state=answer['status'],gap=answer['gap'])
    return dict(state='COMPLETE' if complete else 'PARTIAL_SOLUTION',selected=sorted(selected),candidate_selected=sorted(candidate),uncertainties=unknown,certificates=certificates,triples=all_triples)

def assign(nodes,index,edges,solution):
    parent=list(range(len(nodes)))
    def find(i):
        while parent[i]!=i:i=parent[i]
        return i
    for e in edges:
        if e['id'] in solution['selected']:parent[find(e['b'])]=find(e['a'])
    groups={}
    for n in nodes:groups.setdefault(find(n['id']),[]).append(n)
    ordered=sorted(groups.values(),key=lambda ns:min((n['source_z'],*n['bbox_yx'][:2],n['footprint_sha256']) for n in ns))
    lookup=np.zeros(len(nodes)+1,np.uint32);mapping=[]
    for label,group in enumerate(ordered,1):
        for n in group:lookup[n['id']+1]=label;mapping.append(dict(node_id=n['id'],global_id=label,source_z=n['source_z'],local_id=n['local_id'],component=n['component']))
    labels=lookup[index];require(np.array_equal(labels>0,index>0),'XV_FOOTPRINT','Изменён foreground.')
    return labels,mapping
