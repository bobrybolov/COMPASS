"""Two TRAIN only: optional GT-free BASE prediction, then CPU profile fitting."""
import shutil,threading,time
from pathlib import Path
from .core import atomic_json,file_hash,MODEL_SHA256
from .remote_contracts import read_json,require,new_id,digest
from . import xy_volume_input as I,xy_volume_check as C,xy_volume_profiles as P,xy_volume_workflow as W
from .remote_receive import receive_batch,safe_path

def submit(provider,folder,label,operation,files,args,configuration):
    configuration.get('boundary',lambda:None)()
    client,project,profile=provider;path=Path(folder)/'intents'/(label+'.json');signature=digest(dict(operation=operation,request=args,files={n:file_hash(p) for n,p in files.items()},profile_id=profile['id']))
    if path.exists():
        old=read_json(path);require(old['signature']==signature,'XV_CALIBRATION_CHANGED','Изменён исходный remote calibration intent.')
        if old.get('reply'):return old['reply']
    else:old=dict(command_id=new_id(),signature=signature,profile_id=profile['id']);atomic_json(path,old)
    from .xy_volume_resume import reconcile_batch
    restored=reconcile_batch(client,path,old,project['id'],operation,profile['id'])
    if restored:return restored
    require(operation in profile.get('operations',[]) and profile['environment_kind']==configuration['environment_kind'],'XV_CAPABILITY','Нет нужной квалификации сервера.')
    configuration.get('boundary',lambda:None)()
    payload=client.upload_inputs(project['id'],files,args);latest=client.request('GET','/v1/projects/'+project['id'])
    from .remote_inputs import input_snapshot_hash
    require(input_snapshot_hash(latest['snapshot'])==input_snapshot_hash(project['snapshot']),'XV_PROJECT_CHANGED','Изменён source snapshot проекта.')
    configuration.get('boundary',lambda:None)()
    if 'maximum_seconds' not in old:
        seconds=configuration['maximum_seconds'];seconds=seconds() if callable(seconds) else seconds
        if seconds<10:raise W.Held('PAUSED_LIMIT')
        old=dict(old,maximum_seconds=max(1,int(seconds)),revision=latest['revision']);atomic_json(path,old)
    reply=client.create_batch(project['id'],operation,[profile['id']],payload,revision=old.get('revision',latest['revision']),wall_seconds=old.get('maximum_seconds',configuration['maximum_seconds']),environment_kind=configuration['environment_kind'],unit_batch_size=1,command_id=old['command_id']);atomic_json(path,dict(old,reply=reply));return reply

def wait(provider,folder,id_,destination,boundary,progress,*,maximum_seconds=7200,resume_once=False,receive_control=None):
    client,_,_=provider;initial=True
    while True:
        try:boundary()
        except W.Held as held:
            client.batch_control(id_,'CANCEL' if held.state=='CANCELLED' else 'PAUSE');raise
        state=client.request('GET','/v2/batches/'+id_+'?view=summary')
        if state['state'] in ('PAUSED','PAUSING'):
            if resume_once and not initial:raise W.Held('PAUSED_LIMIT')
            seconds=maximum_seconds() if callable(maximum_seconds) else maximum_seconds
            if seconds<10:raise W.Held('PAUSED_LIMIT')
            client.batch_control(id_,'RESUME',wall_seconds=max(1,int(seconds)))
        initial=False
        snapshot=client.operation_progress(dict(id=id_,kind='BATCH'));atomic_json(Path(folder)/'processing.json',snapshot)
        if snapshot['rows']:progress(**snapshot['rows'][0])
        if receive_control and read_json(receive_control)['intent']=='PAUSE':
            if state['state'] in ('SUCCEEDED','PARTIAL','FAILED','CANCELLED'):raise W.Held('RECEIVING_PAUSED')
            time.sleep(.2);continue
        cancel=threading.Event()
        def update(value):
            atomic_json(Path(folder)/'receive.json',value)
            if receive_control and read_json(receive_control)['intent']=='PAUSE':cancel.set()
            try:boundary()
            except W.Held:cancel.set()
        receipt=receive_batch(client,id_,destination,workers=4,watch=False,progress=update,cancel=cancel,poll_seconds=.2)
        try:boundary()
        except W.Held as held:
            client.batch_control(id_,'CANCEL' if held.state=='CANCELLED' else 'PAUSE');raise
        if state['state'] in ('SUCCEEDED','PARTIAL','FAILED','CANCELLED') and receipt['received_units']==receipt['server_ready_units'] and not receipt.get('pass_yielded'):
            require(state['state']=='SUCCEEDED','XV_CALIBRATION_REMOTE_FAILED','Не все TRAIN units закончены; готовые сохранены.');return receipt
        time.sleep(.2)

def run(cpu_provider,nn_provider,xy_run,folder,methods,*,authority_bundle=None,targets=None,boundary=lambda:None,progress=lambda **kw:None,select_methods=False,maximum_seconds=7200,receive_control=None):
    from .server.qualification import code_identity
    run=Path(xy_run);folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);plan=read_json(run/'launch-plan.json');client,project,profile=cpu_provider
    targets=plan['targets'] if targets is None else targets;require(targets and set(targets)<=set(plan['targets']) and methods and set(methods)<=set(P.METHODS),'XV_SCOPE','Выберите непустой набор TRAIN-каналов и методов.')
    require(client.expected_source==code_identity() and project['id']==plan['project_id'],'XV_REMOTE_BINDING','Нужны та же сборка сервера и исходный проект.')
    binding=dict(server_id=client.expected_server,workspace_id=client.expected_workspace,source_hash=client.expected_source,project_id=project['id'],profile_id=profile['id'],nn_profile_id=nn_provider[2]['id'] if nn_provider else None)
    bp=folder/'binding.json'
    if bp.exists():require(read_json(bp)==binding,'XV_REMOTE_BINDING','Исходный сервер/workspace/profile изменён; intent не передан.')
    else:atomic_json(bp,binding)
    configuration=dict(environment_kind=plan['environment_kind'],maximum_seconds=maximum_seconds,boundary=boundary);groups={}
    if plan['environment_kind']=='SYNTHETIC':
        from .xy_backend import SyntheticBackend
        import numpy as np
        for target in targets:
            groups[target]=[]
            for scene in ('SYNTH_XY_A','SYNTH_XY_B'):
                root=folder/'references'/target/scene;image,truth,support=SyntheticBackend.phantom(scene,target);g=I.grid(list(truth.shape),list(range(9)),[2.,1.,1.]);p=root/'XY/input.json';gt=root/'GT/reference.json'
                if not p.exists():p=I.write(root/'XY',truth,image,support,project=project['id'],scene=scene,target=target,role='TRAIN',geometry=g,environment='SYNTHETIC',provenance=dict(weights_sha256='a'*64,model_input_sha256=I.image_hash(image),inference_profile_sha256='c'*64,preparation_sha256='d'*64,model_runtime=I.declared_runtime(),mode='BASE',support_origin='ANALYTICAL_FULL_RECTANGLE'))
                if not gt.exists():gt=C.write_reference(root/'GT',truth,support,g,project=project['id'],scene=scene,target=target,role='TRAIN',environment='SYNTHETIC',authority=dict(id_scope='PERSISTENT_3D_INSTANCE_IDS',complete_acquired_core=True,source_sha256='e'*64))
                groups[target].append((p,gt))
    else:
        require(nn_provider and nn_provider[0].expected_server==client.expected_server and nn_provider[0].expected_workspace==client.expected_workspace and nn_provider[1]['id']==project['id'],'XV_REMOTE_BINDING','Нужен neural profile того же сервера/проекта.')
        from .xy_data import validate
        from .xy_volume_project import image_bundle
        ip=run/'inputs/train/input.json'
        if not ip.exists():ip=Path(plan['input_manifest'])
        data=validate(ip,'TRAIN',require_scope=True);authorities=C.audit_authorities(ip,authority_bundle);files={'weights/cpsam_v2':Path(plan['base_checkpoint'])};units=[];refs={};images={}
        for target in targets:
            for source in data['sources']:
                boundary();scene=source['scene_key'];root=folder/'references'/target/scene;gt=root/'GT/reference.json'
                if not gt.exists():gt=C.from_frozen(ip,scene,target,root/'GT',project['id'],declaration=authorities[source['targets'][target]['task']['id']])
                image,support,g=I.image_only(ip,source,target);ib=image_bundle(root/'W',image,g,project=project['id'],scene=scene,target=target,role='TRAIN',mode='BASE',preparation_sha256=source['preparation_manifest']['sha256']);prefix='images/'+digest(dict(scene=scene,target=target))
                images[(scene,target)]=read_json(ib)
                for n in ('image.json','image.ome.tif'):files[prefix+'/'+n]=ib.parent/n
                units.append(dict(project_id=project['id'],scene_id=scene,target=target,task=dict(image=prefix+'/image.json',weights='weights/cpsam_v2')));refs[(scene,target)]=gt
        # This payload has no GT files, reviewed flags or CHECK loader.
        reply=submit(nn_provider,folder,'BASE','PREDICT_XY_FOR_ASSEMBLY',files,dict(project_id=project['id'],units=units),configuration);dest=folder/'BASE-returns';receipt=wait(nn_provider,folder,reply['id'],dest,boundary,progress,maximum_seconds=maximum_seconds,resume_once=select_methods,receive_control=receive_control)
        for row in receipt['units']:
            item=next(a for a in row['requested'] if a['export_path'].endswith('/neutral/input.json'));p=safe_path(dest,item['export_path']);source=I.read(p,False)
            require(source['role']=='TRAIN' and source['project_id']==project['id'] and source['provenance']['mode']=='BASE' and source['provenance']['weights_sha256']==MODEL_SHA256,'XV_BASE_REFERENCE','Получен другой BASE/TRAIN.')
            from .xy_volume_project import prediction_binding
            prediction_binding(images[(row['scene_id'],row['target'])],source,MODEL_SHA256)
            groups.setdefault(row['target'],[]).append((p,refs[(row['scene_id'],row['target'])]))
    result={}
    for target,rows in groups.items():
        for method in ([None] if select_methods else methods):
            boundary();files={};inputs=[];GT=[]
            for i,(p,gt) in enumerate(sorted(rows,key=lambda r:I.read(r[0],False)['scene_id'])):
                source=I.read(p,False);g=read_json(gt)
                for n in ('input.json','commit.json',*source['files']):files['TRAIN/'+str(i)+'/'+n]=p.parent/n
                from .xy_qc_diagnostics import source_files
                files.update(source_files(p,'TRAIN/'+str(i)))
                for n in ('reference.json','commit.json',*g['files']):files['GT/'+str(i)+'/'+n]=gt.parent/n
                inputs.append('TRAIN/'+str(i)+'/input.json');GT.append('GT/'+str(i)+'/reference.json')
            from . import xy_volume_selection as S
            task=dict(inputs=inputs,GT=GT,policy_sha256=S.POLICY_SHA) if select_methods else dict(inputs=inputs,GT=GT,method=method)
            args=dict(project_id=project['id'],units=[dict(project_id=project['id'],scene_id='TRAIN_PAIR',target=target,task=task)]);reply=submit(cpu_provider,folder,target+'-'+(method or 'AUTO'),'SELECT_XY_3D_METHOD' if select_methods else 'CALIBRATE_XY_3D_PROFILE',files,args,configuration);dest=folder/'profiles-return'/target/(method or 'AUTO');receipt=wait(cpu_provider,folder,reply['id'],dest,boundary,progress,maximum_seconds=maximum_seconds,resume_once=select_methods,receive_control=receive_control)
            if select_methods:
                item=next(a for a in receipt['units'][0]['requested'] if a['export_path'].endswith('/volume/method-report.json'));path=safe_path(dest,item['export_path']);pairs=sorted(rows,key=lambda r:I.read(r[0],False)['scene_id']);expected=S.request_binding([p for p,_ in pairs],[gt for _,gt in pairs]);S.read_report(path,expected=expected);result[target]=path;continue
            item=next(a for a in receipt['units'][0]['requested'] if a['export_path'].endswith('/volume/profile.json'));p=safe_path(dest,item['export_path']);pr=P.validate(read_json(p));require(pr['method']==method and pr['calibration']['project_id']==project['id'] and pr['calibration']['target']==target,'XV_PROFILE_RETURN','Профиль другого проекта/канала.')
            c=pr['calibration'];C.validate_selection(c,pr['parameters'],method)
            require(c['binding']['inputs']==[file_hash(p) for p,_ in sorted(rows,key=lambda r:I.read(r[0],False)['scene_id'])] and c['binding']['GT']==[C.reference_identity(read_json(gt)) for _,gt in sorted(rows,key=lambda r:I.read(r[0],False)['scene_id'])],'XV_PROFILE_RETURN','Selection относится к другим TRAIN/GT.')
            out=folder/target/method;out.mkdir(parents=True,exist_ok=True);atomic_json(out/'profile.json',pr);atomic_json(out/'selection.json',c);result[(target,method)]=pr
    return result
