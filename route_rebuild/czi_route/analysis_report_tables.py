"""Full numerical model/cross tables with bounded display subsets."""
import shutil
from pathlib import Path
from .analysis_contracts import *
from .analysis_clusters import read_model
from .analysis_feature_io import load_assignments


def clusters(root,rows,staging=None,*,boundary=lambda:None):
    out=[]
    for row in rows:
        boundary()
        v=dict(row);model=row.get('model')
        if model:
            path=Path(model);m=read_model(path);v.update(candidates=m.get('candidates',[]),stability=m.get('stability',[]),profiles=m.get('profiles',[]),selected_features=m.get('selected_features',[]),PCA_variance=m.get('PCA_explained_variance',[]))
            if row.get('assignments'):
                assignment_path=Path(root)/row['assignments'];a=verify_sealed(read(assignment_path));N=a.get('assigned',0);stride=max(1,(N+1999)//2000);v['PCA_points']=[r for i,r in enumerate(iter_rows(assignment_path.parent,a['row_table'])) if i%stride==0];v['assignment_coverage']=dict(assigned=N,expected=a['expected'],shown=len(v['PCA_points']),stride=stride)
                if staging:
                    folder=Path(staging)/'cluster-assignments'/row['target']/row['mode'];folder.mkdir(parents=True,exist_ok=True)
                    for n in ['assignments.json',*[s['file'] for table in ('row_table','lost_table') for s in a[table]['shards']],Path(row['population_summary']).name]:shutil.copy2(assignment_path.parent/n,folder/n)
                    v['assignments']=str((folder/'assignments.json').relative_to(staging));v['population_summary']=str((folder/'population-summary.json').relative_to(staging))
                v['population']=verify_sealed(read(Path(root)/row['population_summary']))['rows']
            if staging:
                folder=Path(staging)/'models'/m['id'];folder.mkdir(parents=True,exist_ok=True);proof=verify_commit(path.parent,kind='CLUSTER')
                for n in [*proof['files'],'commit.json']:
                    boundary()
                    dest=inside(folder,n);dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(inside(path.parent,n),dest)
                v['model']=str((folder/'cluster-model.json').relative_to(staging))
        out.append(v)
    return out


def cross_channel(root,rows,staging=None,*,boundary=lambda:None):
    out=[];totals={}
    for row in rows:
        boundary()
        for name,m in row['tables'].items():totals[name]=totals.get(name,0)+m['rows']
    counters={}
    for row in rows:
        boundary()
        value=dict(row);folder=Path(root)/row['folder'];proof=verify_commit(folder,kind='CROSS');value['examples']={}
        for name,m in row['tables'].items():
            stride=max(1,(totals[name]+1999)//2000);start=counters.get(name,0);value['examples'][name]=[r for i,r in enumerate(iter_rows(folder,m)) if (start+i)%stride==0];counters[name]=start+m['rows'];value.setdefault('display_coverage',{})[name]=dict(expected=m['rows'],shown=len(value['examples'][name]),stride=stride)
        if staging:
            destination=Path(staging)/row['folder'];destination.mkdir(parents=True,exist_ok=True)
            for n in [*proof['files'],'commit.json']:
                boundary();dest=inside(destination,n);dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(inside(folder,n),dest)
        out.append(value)
    return out
