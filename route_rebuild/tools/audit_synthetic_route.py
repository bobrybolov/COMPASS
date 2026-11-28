"""Read-only evidence: protected real project bytes and synthetic run artifacts."""
import argparse,hashlib,json,sqlite3,sys,traceback,zipfile
from pathlib import Path
import numpy as np

p=argparse.ArgumentParser();p.add_argument('--project',type=Path,required=True);p.add_argument('--baseline',type=Path,required=True)
p.add_argument('--source-db',type=Path,required=True);p.add_argument('--output',type=Path,required=True);args=p.parse_args()
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from czi_route.core import file_hash,identity
from czi_route.synthetic_route import code_hashes,tensor_identity
from czi_route.training_runtime import load_checkpoint

def read(path):return json.loads(path.read_text())
def digest(value):return hashlib.sha256(value).hexdigest()
def compact(a):
    _,indices=np.unique(a,return_inverse=True);return indices.reshape(a.shape).astype(np.uint32)

try:
    project=args.project.resolve();base=read(args.baseline)
    with sqlite3.connect((project/'project.sqlite3').as_uri()+'?mode=ro',uri=True) as db:
        annotations=[(r[0],digest(r[1]),digest(r[2]),r[3],r[4])
            for r in db.execute('SELECT id,state,history,cursor,settings FROM annotation_states ORDER BY id')]
        assert json.loads(json.dumps(annotations))==base['annotations']
        for kind,expected in base['records'].items():
            actual=list(db.execute('SELECT id,value FROM records WHERE kind=? ORDER BY id',(kind,)))
            assert json.loads(json.dumps(actual))==expected,kind
        records=[json.loads(r[0]) for r in db.execute('SELECT value FROM records WHERE kind="synthetic_route" ORDER BY id')]
    assert all(file_hash(project/n)==sha for n,sha in base['files'].items())
    assert file_hash(args.source_db)==base['source_db_sha256']
    import torch
    from cellpose import metrics
    torch.set_num_threads(1)
    runs=[];oracle_delta=0.;exported=[]
    for row in records:
        folder=project/row['path'];plan=read(folder/'plan.json');status=read(folder/'run.json');control=read(folder/'control.json')
        assert plan['scope']=='SYNTHETIC_ENGINEERING_ONLY' and plan['scientific_model_C'] is False
        assert status['state'] in ['COMPLETE','CANCELLED','PAUSED','FAILED','LIMIT_WALL_TIME']
        pointer=read(folder/'latest.json');state=load_checkpoint(folder,file_hash(folder/'plan.json'),pointer['runtime'])
        info={'run_id':row['id'],'state':status['state'],'phase':status['phase'],'updates':status['updates'],
              'code_matches_final':plan['code']==code_hashes(),'plan_sha256':file_hash(folder/'plan.json'),
              'checkpoint_generation':pointer['generation'],'restored_from_generation':status.get('restored_from_generation'),
              'scope':plan['scope'],'cycles':plan['cycles'],'clip':plan['clip']}
        if status['state']=='CANCELLED':assert control['intent']=='CANCEL'
        if status['state']=='COMPLETE':
            report=read(folder/'report.json');dataset=read(folder/'dataset.json');final=read(folder/'final_model.json')
            assert not report['scientific_model_C'] and not report['real_annotation_access'] and not report['real_image_access']
            assert report['CHECK_access']=='FORBIDDEN' and report['full_Cellpose_training']=='NOT_RUN'
            assert len(report['validation_events'])==plan['cycles'] and dataset['M']==32
            assert dataset['negative_sections']>0 and dataset['flow_before_padding']
            assert all(row['source'] in ['SYNTH_A','SYNTH_B'] and row['role']=='DEMO_TRAIN' for row in dataset['pools'])
            assert report['final_training']['optimizer_initial_state_entries']==0
            assert report['final_training']['fresh_base_tensor_sha256']==report['final_training']['initial_final_tensor_sha256']
            assert report['final_training']['weights_changed']
            assert final['tensor_sha256']==tensor_identity(state['models']['FINAL'])
            assert final['sha256']==file_hash(folder/'final_model.pt')==report['application']['model_file_sha256']
            assert report['application']['model_loaded_from_saved_file'] and report['application']['selected_before_APPLY']
            assert report['updates']['FINAL']==report['selection']['updates_per_source']
            for name,sha in report['artifacts'].items():assert file_hash(folder/name)==sha,name
            with np.load(folder/'SYNTH_APPLY.npz',allow_pickle=False) as a:truth=a['labels'][2:11]
            with np.load(folder/'application.npz',allow_pickle=False) as a:pred=a['labels'];assert pred.shape==(9,32,32)
            ap,tp,fp,fn=metrics.average_precision([compact(truth)],[compact(pred)],threshold=[.5,.75])
            actual=np.array([report['application']['metrics']['AP50'],report['application']['metrics']['AP75']])
            delta=float(np.max(np.abs(np.asarray(ap)[0]-actual)));oracle_delta=max(oracle_delta,delta);assert delta<1e-7
            info.update(selection=report['selection'],application=report['application'],
                full_3D_oracle_AP=np.asarray(ap)[0].tolist(),full_3D_oracle_abs_delta=delta,
                sections=sum(len(p['tiles']) for p in dataset['pools']),negative_sections=dataset['negative_sections'],
                final_training=report['final_training'],report_sha256=file_hash(folder/'report.json'),
                scientific_model_C=False,checkpoint_generations=len(list((folder/'checkpoints').iterdir())))
            exported.append(folder)
        runs.append(info)
    archive=args.output.with_suffix('.zip')
    with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_DEFLATED) as z:
        for folder in exported:
            for name in ['plan.json','dataset.json','run.json','control.json','latest.json','base.pt','final_model.pt',
                         'final_model.json','application.npz','application.json','report.html','report.json','preview.png']:
                z.write(folder/name,arcname=folder.name+'/'+name)
    payload={'state':'COMPLETE','success':True,'protected_annotation_states':len(annotations),
             'protected_record_kinds':list(base['records']),'protected_files':len(base['files']),
             'protected_bytes_unchanged':True,'source_db_sha256':base['source_db_sha256'],'runs':runs,
             'stock_Cellpose_3D_AP_max_abs_delta':oracle_delta,'archive':archive.name,'archive_sha256':file_hash(archive),
             'scientific_model_C':False,'scientific_qualification':'NOT_ESTABLISHED','current_code':code_hashes()}
    args.output.write_text(json.dumps(payload,ensure_ascii=False,indent=2))
except BaseException as error:
    args.output.write_text(json.dumps({'state':'FAILED','error':str(error),'traceback':traceback.format_exc()},indent=2));raise
