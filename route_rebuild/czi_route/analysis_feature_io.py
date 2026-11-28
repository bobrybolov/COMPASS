"""Reference features/assignments are sharded; materialization is worker bounded."""
from pathlib import Path
from .analysis_contracts import *

def save_features(folder,value):
    folder=Path(folder);meta={k:v for k,v in value.items() if k not in ('rows','lost')};meta.update(row_table=write_rows(folder,'reference-features',value['rows']),lost_table=write_rows(folder,'reference-lost',value['lost']),logical_sha256=identity(value));atomic_json(folder/'features.json',meta);return meta

def load_features(value):
    if isinstance(value,(str,Path)):
        path=Path(value);meta=read(path)
        if 'row_table' not in meta:return meta
        result={k:v for k,v in meta.items() if k not in ('row_table','lost_table','logical_sha256')};result.update(rows=list(iter_rows(path.parent,meta['row_table'])),lost=list(iter_rows(path.parent,meta['lost_table'])));require(identity(result)==meta['logical_sha256'],'CLUSTER_REFERENCE_CHANGED','Изменились reference cases.');return result
    return value

def feature_files(folder):
    m=read(Path(folder)/'features.json');return ['features.json']+[r['file'] for name in ('row_table','lost_table') for r in m[name]['shards']]

def save_assignments(folder,value):
    folder=Path(folder);meta={k:v for k,v in value.items() if k not in ('rows','lost')};meta.update(row_table=write_rows(folder,'assignments',value.get('rows',[])),lost_table=write_rows(folder,'assignment-lost',value.get('lost',[])));atomic_json(folder/'assignments.json',sealed(meta));return meta

def load_assignments(path):
    path=Path(path);value=verify_sealed(read(path));return {**value,'rows':list(iter_rows(path.parent,value['row_table'])),'lost':list(iter_rows(path.parent,value['lost_table']))}
