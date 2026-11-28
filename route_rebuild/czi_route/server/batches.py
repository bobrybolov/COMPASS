"""Durable parent/unit queue; assignments precede dispatch and use command dedup."""
from __future__ import annotations
import copy,json,time
from pathlib import Path
from ..core import atomic_json,file_hash
from ..remote_contracts import canonical,digest,new_id,read_json,require,relative,fields
from ..batch_contracts import batch_spec,expand_units,ACTIVE

def initialize(store):
    with store.db() as c:c.executescript('''
      CREATE TABLE IF NOT EXISTS batches(id TEXT PRIMARY KEY,project TEXT,spec TEXT,state TEXT,intent TEXT,deadline REAL,result TEXT,error TEXT,created REAL);
      CREATE TABLE IF NOT EXISTS batch_units(batch TEXT,key TEXT,ordinal INTEGER,definition TEXT,state TEXT,dispatch TEXT,result TEXT,error TEXT,PRIMARY KEY(batch,key));
      CREATE TABLE IF NOT EXISTS batch_dispatches(id TEXT PRIMARY KEY,batch TEXT,profile TEXT,command TEXT,job TEXT,created REAL);
      CREATE TABLE IF NOT EXISTS batch_resume_requests(batch TEXT,dispatch TEXT,command TEXT,applied INTEGER,PRIMARY KEY(batch,dispatch,command));
      CREATE TABLE IF NOT EXISTS transferred_projects(project TEXT PRIMARY KEY,target TEXT,capsule TEXT);
      CREATE TABLE IF NOT EXISTS handoff_imports(project TEXT PRIMARY KEY,manifest TEXT,state TEXT);
    ''')

def writable(store,project,*,allow_staging=False):
    with store.db() as c:row=c.execute('SELECT target FROM transferred_projects WHERE project=?',(project,)).fetchone()
    require(row is None,'PROJECT_AUTHORITY_TRANSFERRED','Право записи закрыто для переноса проекта.')
    if not allow_staging:
        with store.db() as c:row=c.execute("SELECT state FROM handoff_imports WHERE project=? AND state!='READY'",(project,)).fetchone()
        require(row is None,'HANDOFF_INPUTS_NOT_COMMITTED','Перенос входов ещё не завершён.')

def scoring_coverage(spec,units,*,all_done,unscorable):
    registered=spec.get('registered_scene_ids')
    declared={case['scene']['id'] for u in units for case in u['definition']['request'].get('cases',[])}
    project_complete=(registered is not None and bool(registered) and set(registered)==declared)
    if spec['environment_kind']=='SYNTHETIC' and not registered:project_complete=True
    return dict(rating_scope='FULL_ROSTER' if all_done and not unscorable and project_complete else 'PARTIAL_ROSTER_EXPLICIT',
                declared_scene_count=len(units),registered_scene_count=len(registered) if registered else None,
                declared_roster_complete=bool(all_done and not unscorable),project_roster_complete=project_complete)

class Batches:
    def __init__(self,store):self.store=store

    def create(self,value,*,restoring=False):
        spec=batch_spec(value);prior=self.store.prior_command(spec['command_id'],spec)
        if prior is not None:return prior
        from ..remote_operation_context import validate,validate_request
        context=validate(spec,self.store)
        project=self.store.input_project(spec['project_id']);writable(self.store,project['id'],allow_staging=restoring)
        if restoring:require(spec.get('initial_intent')=='PAUSE')
        if 'expected_input_sha256' in spec:
            from ..remote_inputs import input_snapshot_hash
            require(input_snapshot_hash(project['snapshot'])==spec['expected_input_sha256'],'INPUT_SNAPSHOT_CHANGED','Изменились frozen inputs PROJECT сборки.')
        else:require(project['revision']==spec['expected_revision'],'STALE_PROJECT','Обновите проект перед отправкой партии.')
        payload=self.store.artifact(project['id'],spec['payload_artifact'])
        require(payload['size_bytes']<=16*1024**2)
        from ..remote_contracts import input_bundle
        bundle=input_bundle(read_json(payload['path']));validate_request(context,bundle['request'])
        for h in set(bundle['files'].values()):self.store.artifact(project['id'],h)
        profiles={p['id']:p for p in self.store.profiles()}
        for id_ in spec['profile_ids']:
            require(id_ in profiles,'PROFILE_NOT_CONFIGURED','Не найден профиль партии.')
            p=profiles[id_]
            require(p['environment_kind']==spec['environment_kind'] and spec['operation'] in p.get('operations',[]),'PROFILE_NOT_QUALIFIED','Профиль не поддерживает операцию.')
            if spec['environment_kind']=='SYNTHETIC':require(self.store.test_fixtures and p.get('qualified'),'PROFILE_NOT_QUALIFIED','Искусственные данные требуют test-server.')
        units=expand_units(spec['operation'],bundle['request'],spec['environment_kind'],bundle['files'])
        from ..xy_volume_remote import OPERATIONS as VOLUME_OPS
        if spec['environment_kind']=='REAL' and spec['operation'] in VOLUME_OPS:
            from ..xy_volume_remote import check_project
            check_project(spec['operation'],bundle['request'],project['snapshot'],objects=lambda name:self.store.artifact(project['id'],bundle['files'][name])['path'])
        if spec['operation'] in ('FINETUNE_XY_FIXED_100','FINETUNE_XY_ADAPTIVE','CHECK_XY_2D'):
            require(bundle['request']['project_id']==project['id'],'XY_PROJECT','XY пакет другого проекта.')
            if spec['environment_kind']=='REAL':
                sample=next((r['value'] for r in project['snapshot']['records'] if r['kind']=='sample' and r['id']=='current'),{})
                role=('CHECK','CHECK_DEVELOPMENT') if spec['operation']=='CHECK_XY_2D' else ('TRAIN','TRAIN_DEVELOPMENT')
                expected={s['scene_key'] for s in sample.get('selected',[]) if s['role'] in role}
                require(expected and set(bundle['request']['source_ids'])==expected,'XY_ROSTER_CHANGED','Не совпали frozen TRAIN/CHECK проекта.')
        if spec['environment_kind']=='REAL' and spec['operation']=='COMPARE_ABC':
            plan=bundle['request']['plan'];require(plan['project_id']==project['id'],'ABC_PROJECT','План относится к другому проекту.')
            from ..remote_inputs import input_snapshot_hash
            require(plan['input_snapshot_sha256']==input_snapshot_hash(project['snapshot']),'ABC_PROJECT_CHANGED','Пакет относится к другой версии входов проекта.')
            registered={r['id'] for r in project['snapshot']['records'] if r['kind']=='scene'}
            sample=next((r['value'] for r in project['snapshot']['records'] if r['kind']=='sample' and r['id']=='current'),{})
            expected=registered if plan['scope']=='PROJECT' else {s['scene_key'] for s in sample.get('selected',[]) if s['role'] in ('CHECK','CHECK_DEVELOPMENT')}
            require(expected and set(plan['scene_ids'])==expected,'ABC_ROSTER','Не совпал frozen roster проекта/CHECK.')
            sources={r['id']:r['value']['source_sha256'] for r in project['snapshot']['records'] if r['kind']=='scene'}
            require(all(u['request']['comparison']['source_sha256']==sources[u['request']['application']['scene_id']] for u in units),'ABC_SOURCE_CHANGED','Исходный сигнал не принадлежит frozen проекту.')
        if spec['environment_kind']=='REAL' and spec['operation']=='APPLY_PROJECT_3D':
            expected={r['id'] for r in project['snapshot']['records'] if r['kind']=='scene'}
            require(expected and expected=={u['request']['scene_id'] for u in units},'APPLICATION_ROSTER_INCOMPLETE','P09 должен учитывать все сцены проекта.')
        if spec['environment_kind']=='REAL' and spec['operation']=='SUITABILITY_RANK3':
            registered={r['id']:r['value'] for r in project['snapshot']['records'] if r['kind']=='scene'}
            for unit in units:
                for case in unit['request']['cases']:
                    require(case['scene']['id'] in registered and case['scene']==registered[case['scene']['id']],
                        'SCORING_ROSTER_CHANGED','Вход пригодности не принадлежит frozen сценам этого проекта.')
            from ..scoring_requirements import check_remote_request
            check_remote_request(bundle['request'],bundle['files'],
                                 lambda name:self.store.artifact(project['id'],bundle['files'][name])['path'])
        if spec['environment_kind']=='REAL' and spec.get('initial_intent','RUN')=='RUN':
            from .qualification import require_qualification
            for id_ in spec['profile_ids']:require_qualification(self.store.root,profiles[id_],spec['operation'])
        from ..remote_inputs import input_snapshot_hash
        frozen=dict(spec,source_hash=self.store.source_hash,profile_hashes={i:digest(profiles[i]) for i in spec['profile_ids']},input_snapshot_sha256=input_snapshot_hash(project['snapshot']),registered_scene_ids=sorted(r['id'] for r in project['snapshot']['records'] if r['kind']=='scene'))
        with self.store.db() as c:
            def action():
                current=json.loads(c.execute('SELECT value FROM project_input_metadata WHERE project=?',(project['id'],)).fetchone()[0])
                require(current['input_sha256']==frozen['input_snapshot_sha256'],'INPUT_SNAPSHOT_CHANGED','Изменились frozen inputs до принятия партии.')
                require(c.execute('SELECT 1 FROM transferred_projects WHERE project=?',(project['id'],)).fetchone() is None,'PROJECT_AUTHORITY_TRANSFERRED','Writer проекта передан другому серверу.')
                if not restoring:require(c.execute("SELECT 1 FROM handoff_imports WHERE project=? AND state!='READY'",(project['id'],)).fetchone() is None,'HANDOFF_INPUTS_NOT_COMMITTED','Перенос входов ещё не завершён.')
                id_=new_id();folder=self.store.root/'batches'/id_;folder.mkdir(parents=True)
                atomic_json(folder/'spec.json',frozen)
                paused=spec.get('initial_intent','RUN')=='PAUSE'
                deadline=min(time.time()+spec['wall_seconds'],spec.get('owner_deadline_utc',float('inf')))
                require(deadline-time.time()>=10,'BATCH_OWNER_DEADLINE','Абсолютный срок не оставляет10секунд на операцию.')
                c.execute('INSERT INTO batches VALUES(?,?,?,?,?,?,?,?,?)',(id_,project['id'],canonical(frozen).decode(),'PAUSED' if paused else 'QUEUED','PAUSE' if paused else 'RUN',deadline,None,None,time.time()))
                for u in units:c.execute('INSERT INTO batch_units VALUES(?,?,?,?,?,?,?,?)',(id_,u['key'],u['ordinal'],canonical(u).decode(),'BLOCKED' if u['blockers'] else 'PAUSED' if paused else 'PENDING',None,None,canonical(u['blockers']).decode() if u['blockers'] else None))
                self.store.event(c,project['id'],'BATCH_CREATED',dict(id=id_,units=len(units)))
                return dict(id=id_,state='PAUSED' if paused else 'QUEUED',expected_units=len(units))
            return self.store.command(c,spec['command_id'],spec,action)

    def get(self,id_,*,view='full'):
        from ..remote_contracts import identifier
        identifier(id_);require(view in ('full','summary','report'))
        with self.store.db() as c:
            row=c.execute('SELECT * FROM batches WHERE id=?',(id_,)).fetchone();require(row is not None,'BATCH_NOT_FOUND','Партия не найдена.')
            units=[dict(r) for r in c.execute('SELECT * FROM batch_units WHERE batch=? ORDER BY ordinal',(id_,))]
            dispatches=[dict(r) for r in c.execute('SELECT * FROM batch_dispatches WHERE batch=? ORDER BY created',(id_,))]
            ended=c.execute("SELECT MAX(at) FROM events WHERE project=? AND kind='BATCH_TERMINAL' AND json_extract(value,'$.id')=?",(row['project'],id_)).fetchone()[0] if row['state'] in ('SUCCEEDED','PARTIAL','CANCELLED') else None
        result=dict(row);result['spec']=json.loads(row['spec']);result['result']=json.loads(row['result']) if row['result'] else None;result['error']=json.loads(row['error']) if row['error'] else None
        if result['spec']['operation']=='SUITABILITY_RANK3' and result['result']:
            from ..scoring_requirements import numeric_completeness
            report=result['result']
            result['rating_completeness']=numeric_completeness(report.get('rating_rows',[]),3*report['expected_units'])
        counts={}
        for u in units:
            counts[u['state']]=counts.get(u['state'],0)+1
            for name in ('definition','result','error'):u[name]=json.loads(u[name]) if u[name] else None
        result.update(units=units,dispatches=dispatches,progress=dict(completed=counts.get('DONE',0),total=len(units),states=counts),checkpoint=dict(completed=counts.get('DONE',0)),kind='BATCH')
        result['timing']=dict(elapsed_including_pauses_seconds=max(0,(ended if ended is not None else time.time())-row['created']),successful_unit_seconds=sum((u['result'] or {}).get('seconds',0) for u in units),profiles_used=sorted({d['profile'] for d in dispatches}))
        if view!='full':
            result.pop('units');result['dispatches']=[{k:d[k] for k in ('id','profile','job')} for d in dispatches]
            if view=='summary':
                value=result['result']
                result['result']={k:value[k] for k in ('schema','operation','environment_kind','expected_units','completed_units','models','scientific_qualification','quality_metrics') if k in value} if value else None
                result['summary_only']=True
            elif result['result']:result['result'].pop('units',None)
        return result

    def list(self,project,*,compact=False):
        self.store.project(project)
        with self.store.db() as c:ids=[r[0] for r in c.execute('SELECT id FROM batches WHERE project=? ORDER BY created',(project,))]
        return [self.get(i,view='summary' if compact else 'full') for i in ids]

    def outputs(self,id_,*,after=-1,limit=32):
        """Read-only pages of the frozen roster, including unfinished units.

        A client scans complete passes and restarts at -1. Completion can be
        out of order; no completion is skipped behind a permanent cursor.
        """
        from ..remote_contracts import identifier
        identifier(id_);require(type(after) is int and after>=-1 and type(limit) is int and 1<=limit<=64)
        with self.store.db() as c:
            batch=c.execute('SELECT * FROM batches WHERE id=?',(id_,)).fetchone();require(batch is not None,'BATCH_NOT_FOUND','Партия не найдена.')
            rows=c.execute('SELECT key,ordinal,state,definition,result,error FROM batch_units WHERE batch=? AND ordinal>? ORDER BY ordinal LIMIT ?',(id_,after,limit)).fetchall()
            counts={r[0]:r[1] for r in c.execute('SELECT state,COUNT(*) FROM batch_units WHERE batch=? GROUP BY state',(id_,))}
        spec=json.loads(batch['spec']);units=[]
        for row in rows:
            definition=json.loads(row['definition']);args=definition['request'];comparison=args.get('comparison',{});args=args.get('application',args);result=json.loads(row['result']) if row['result'] else {}
            artifacts=result.get('artifacts',[]) if row['state']=='DONE' else []
            prefix='units/'+row['key']+'/'
            outputs=[]
            for artifact in artifacts:
                original=artifact['name'];marker='/units/'+row['key']+'/'
                name=original.split(marker,1)[1] if marker in original else original
                outputs.append(dict(artifact,export_path=prefix+name))
            scene_id=args.get('scene_id',args.get('scene'))
            if spec['operation']=='SUITABILITY_RANK3' and len(args.get('cases',[]))==1:scene_id=args['cases'][0]['scene']['id']
            units.append(dict(key=row['key'],ordinal=row['ordinal'],state=row['state'],scene_id=scene_id,target=args.get('target'),arm_id=comparison.get('arm_id'),comparison_scope=comparison.get('scope'),artifacts=outputs,error=json.loads(row['error']) if row['error'] else None))
        report=[]
        if after==-1 and batch['result']:
            report=[dict(a,export_path=a['name']) for a in json.loads(batch['result']).get('artifacts',[]) if a['name'] in ('batch-report.json','comparison-report.json','comparison-report.csv','comparison-report.html','comparison-objects.csv')]
            if spec['operation']=='COMPARE_ABC':
                generation=next(a['sha256'] for a in report if a['name']=='comparison-report.json')
                report=[dict(a,export_path='reports/'+generation+'/'+a['name']) for a in report]
        total=sum(counts.values());next_after=rows[-1]['ordinal'] if rows and rows[-1]['ordinal']<total-1 else None
        return dict(schema='compass.batch-outputs/1',batch_id=id_,project_id=batch['project'],source_hash=spec['source_hash'],input_snapshot_sha256=spec['input_snapshot_sha256'],operation=spec['operation'],environment_kind=spec['environment_kind'],state=batch['state'],progress=dict(total=total,completed=counts.get('DONE',0),states=counts),units=units,report=report,next_after=next_after)

    def control(self,id_,value):
        fields(value,('command_id','intent'),('wall_seconds',));intent=value['intent']
        prior=self.store.prior_command(value['command_id'],dict(batch_id=id_,**value))
        if prior is not None:return prior
        require(intent in ('PAUSE','RESUME','CANCEL'))
        batch=self.get(id_);writable(self.store,batch['project'])
        if intent=='RESUME':
            require(batch['state'] in ('PAUSED','PARTIAL','FAILED'),'RESUME_NOT_SAFE','Партия ещё активна или терминально отменена.')
            require(not any(u['state']=='OUTCOME_UNKNOWN' for u in batch['units']),'RESUME_NOT_SAFE','Сначала сверяется неизвестный исход.')
            seconds=value.get('wall_seconds',batch['spec']['wall_seconds']);require(type(seconds) is int and 10<=seconds<=604800)
            require(batch['spec']['source_hash']==self.store.source_hash,'EXECUTION_BINDING_CHANGED','Нужна явная новая версия после изменения кода.')
            profiles={p['id']:p for p in self.store.profiles()}
            for profile_id in batch['spec']['profile_ids']:
                require(profile_id in profiles and digest(profiles[profile_id])==batch['spec']['profile_hashes'][profile_id],'EXECUTION_BINDING_CHANGED','Изменился execution profile.')
                if batch['spec']['environment_kind']=='REAL':
                    from .qualification import require_qualification
                    require_qualification(self.store.root,profiles[profile_id],batch['spec']['operation'])
        resumable={d['id'] for d in batch['dispatches'] if d['job'] and self.store.job(d['job'])['state'] in ('PAUSED','INTERRUPTED')}
        recovery=self._failed_recovery(batch) if intent=='RESUME' else {}
        with self.store.db() as c:
            def action():
                writable(self.store,batch['project'])
                if intent=='RESUME':
                    deadline=min(time.time()+seconds,batch['spec'].get('owner_deadline_utc',float('inf')))
                    require(deadline-time.time()>=10,'BATCH_OWNER_DEADLINE','Исходный абсолютный срок истёк; он не обнулён продолжением.')
                    c.execute("UPDATE batches SET intent='RUN',state='QUEUED',deadline=?,error=NULL,result=NULL WHERE id=?",(deadline,id_))
                    c.execute("UPDATE batch_units SET state='PENDING',dispatch=NULL,error=NULL WHERE batch=? AND state='FAILED'",(id_,))
                    for key,definition in recovery.items():c.execute('UPDATE batch_units SET definition=? WHERE batch=? AND key=?',(canonical(definition).decode(),id_,key))
                    for dispatch in resumable:
                        command=digest(dict(batch=batch['id'],dispatch=dispatch,resume_command=value['command_id']))
                        c.execute('INSERT OR IGNORE INTO batch_resume_requests VALUES(?,?,?,0)',(id_,dispatch,command))
                        c.execute("UPDATE batch_units SET state='ASSIGNED',error=NULL WHERE batch=? AND dispatch=? AND state IN ('PAUSED','INTERRUPTED')",(id_,dispatch))
                    c.execute("UPDATE batch_units SET state='PENDING' WHERE batch=? AND state IN ('PAUSED','INTERRUPTED') AND dispatch IS NULL",(id_,))
                else:
                    c.execute('UPDATE batches SET intent=?,state=? WHERE id=?',(intent,'PAUSING' if intent=='PAUSE' else 'CANCELLING',id_))
                return dict(id=id_,state='QUEUED' if intent=='RESUME' else 'PAUSING' if intent=='PAUSE' else 'CANCELLING')
            reply=self.store.command(c,value['command_id'],dict(batch_id=id_,**value),action)
        if intent!='RESUME':self._stop_children(self.get(id_),intent)
        return reply

    def _failed_recovery(self,batch):
        """A confirmed failed attempt keeps its immutable history and saved state."""
        dispatches={d['id']:d for d in batch['dispatches']};result={}
        for unit in batch['units']:
            if unit['state']!='FAILED' or not unit['dispatch']:continue
            dispatch=dispatches[unit['dispatch']]
            require(dispatch['job'] is not None,'RESUME_NOT_SAFE','Нет исходного job.')
            job=self.store.job(dispatch['job']);require(job['state'] in ('FAILED','SUCCEEDED','INTERRUPTED'),'RESUME_NOT_SAFE','Нет подтверждённого terminal исходной попытки.')
            root=self.store.root/'jobs'/job['id']/'units'/unit['key'];mapping={}
            adaptive_paths=set()
            for ledger in (root/'adaptive').glob('*/owned-artifacts.json'):
                data=read_json(ledger);base=ledger.parent
                names=set(data['files'])|{'owned-artifacts.json','plan.json','run-state.json','selection.json','disk-estimate.json'}
                adaptive_paths|={str((base/name).relative_to(root)) for name in names if (base/name).is_file()}
            for path in sorted(root.rglob('*')) if root.exists() else []:
                if not path.is_file():continue
                name=str(path.relative_to(root))
                keep=name.startswith(('fields/','prediction/','scoring/')) or name=='fixture-state.json' or name in adaptive_paths
                keep=keep or name.startswith('training/') and ('/checkpoints/' in name or name.endswith('/latest.json'))
                if not keep:continue
                require(not path.is_symlink(),'RECOVERY_FILE_SCOPE','Нельзя восстанавливать symlink.')
                artifact=self.store.register_output(batch['project'],path,'unit-recovery/'+unit['key']+'/'+name);mapping[name]=artifact['sha256']
            definition=copy.deepcopy(unit['definition'])
            if mapping:definition['resume_files']=mapping
            definition['resume_profile_sha256']=batch['spec']['profile_hashes'][dispatch['profile']]
            definition['preferred_profile']=dispatch['profile'];definition['recovered_from_job']=job['id'];result[unit['key']]=definition
        return result

    def _stop_children(self,batch,intent):
        for d in batch['dispatches']:
            if not d['job']:
                with self.store.db() as c:c.execute("UPDATE batch_units SET state=? WHERE batch=? AND dispatch=? AND state='ASSIGNED'",('PAUSED' if intent=='PAUSE' else 'CANCELLED',batch['id'],d['id']))
                continue
            job=self.store.job(d['job'])
            if job['state'] in ('QUEUED','WAIT_RESOURCE','RUNNING','LAUNCHING','PAUSING'):
                cmd=digest(dict(batch=batch['id'],dispatch=d['id'],intent=intent,fence=job['fence']))
                self.store.intent(job['id'],dict(command_id=cmd,intent=intent))

    def tick(self):
        with self.store.db() as c:ids=[r[0] for r in c.execute("SELECT id FROM batches WHERE state NOT IN ('SUCCEEDED','CANCELLED') AND project NOT IN (SELECT project FROM transferred_projects) ORDER BY created")]
        for id_ in ids:
            try:self._tick_one(id_)
            except Exception as error:
                value=error.as_dict() if hasattr(error,'as_dict') else dict(code=type(error).__name__,message=str(error))
                with self.store.db() as c:c.execute("UPDATE batches SET intent='PAUSE',state='PAUSING',error=? WHERE id=?",(canonical(value).decode(),id_))

    def _tick_one(self,id_):
            batch=self.get(id_)
            if batch['intent']=='RUN' and batch['deadline']<=time.time():
                with self.store.db() as c:c.execute("UPDATE batches SET intent='PAUSE',state='PAUSING',error=? WHERE id=?",(canonical(dict(code='BATCH_DEADLINE')).decode(),id_))
                batch=self.get(id_)
            if batch['intent']!='RUN':self._stop_children(batch,batch['intent'])
            else:self._apply_resumes(batch)
            self._collect(batch);batch=self.get(id_)
            if batch['intent']=='RUN':
                self._materialize(batch)
                self._dispatch(self.get(id_))
            self._finish(self.get(id_))

    def _apply_resumes(self,batch):
        with self.store.db() as c:rows=[dict(r) for r in c.execute('SELECT r.*,d.job FROM batch_resume_requests r JOIN batch_dispatches d ON d.id=r.dispatch WHERE r.batch=? AND r.applied=0',(batch['id'],))]
        for row in rows:
            require(row['job'] is not None,'RESUME_NOT_SAFE','Исходное задание не создано.')
            self.store.intent(row['job'],dict(command_id=row['command'],intent='RESUME'))
            with self.store.db() as c:c.execute('UPDATE batch_resume_requests SET applied=1 WHERE batch=? AND dispatch=? AND command=?',(batch['id'],row['dispatch'],row['command']))

    def _collect(self,batch):
        jobs={d['id']:self.store.job(d['job']) for d in batch['dispatches'] if d['job']}
        for unit in batch['units']:
            if unit['state'] in ('DONE','BLOCKED','CANCELLED') or not unit['dispatch'] or unit['dispatch'] not in jobs:continue
            job=jobs[unit['dispatch']];folder=self.store.root/'jobs'/job['id'];receipt=folder/'unit-results'/(unit['key']+'.json')
            if receipt.exists():
                value=read_json(receipt)
                require(value['unit_key']==unit['key'] and value['job_id']==job['id'] and value['fence']==job['fence'],'STALE_ATTEMPT','Устаревший unit result.')
                result=copy.deepcopy(value['result']);artifacts=[]
                for output in result.pop('output_files',[]):
                    path=folder/relative(output['file']);require(path.resolve().is_relative_to(folder.resolve()) and file_hash(path)==output['sha256'],'RESULT_INTEGRITY','Изменился unit output.')
                    artifacts.append(self.store.register_output(batch['project'],path,'jobs/'+job['id']+'/'+output['file']))
                result['artifacts']=artifacts
                with self.store.db() as c:c.execute("UPDATE batch_units SET state='DONE',result=?,error=NULL WHERE batch=? AND key=?",(canonical(result).decode(),batch['id'],unit['key']))
            elif (folder/'unit-errors'/(unit['key']+'.json')).exists():
                error=read_json(folder/'unit-errors'/(unit['key']+'.json'))
                require(error['fence']==job['fence'],'STALE_ATTEMPT','Устаревшая ошибка unit.')
                with self.store.db() as c:c.execute("UPDATE batch_units SET state='FAILED',error=? WHERE batch=? AND key=?",(canonical(error['error']).decode(),batch['id'],unit['key']))
            elif job['state'] in ACTIVE:
                with self.store.db() as c:c.execute('UPDATE batch_units SET state=? WHERE batch=? AND key=?',(job['state'],batch['id'],unit['key']))
            elif job['state'] in ('FAILED','PAUSED','INTERRUPTED','CANCELLED'):
                with self.store.db() as c:c.execute('UPDATE batch_units SET state=?,error=? WHERE batch=? AND key=?',(job['state'],canonical(job.get('error')).decode(),batch['id'],unit['key']))
            elif job['state']=='SUCCEEDED':
                with self.store.db() as c:c.execute("UPDATE batch_units SET state='FAILED',error=? WHERE batch=? AND key=?",(canonical(dict(code='MISSING_UNIT_RECEIPT')).decode(),batch['id'],unit['key']))

    def _materialize(self,batch):
        from ..remote_inputs import input_snapshot_hash
        if self.get(batch['id'])['intent']!='RUN':return
        for d in batch['dispatches']:
            if d['job']:continue
            command=json.loads(d['command'])
            with self.store.db() as c:old=c.execute('SELECT response FROM commands WHERE id=?',(command['command_id'],)).fetchone()
            if old:reply=json.loads(old[0])
            else:
                project=self.store.project(batch['project'])
                require(input_snapshot_hash(project['snapshot'])==batch['spec']['input_snapshot_sha256'],'INPUT_SNAPSHOT_CHANGED','Изменился входной snapshot партии.')
                command['expected_revision']=project['revision']
                with self.store.db() as c:c.execute('UPDATE batch_dispatches SET command=? WHERE id=?',(canonical(command).decode(),d['id']))
                if batch['spec'].get('operation_context'):
                    command['expected_input_sha256']=batch['spec']['input_snapshot_sha256']
                    from ..remote_operation_context import create
                    parent=batch['spec']['operation_context']
                    command['operation_context']=create(command,server=self.store.identity['server_id'],workspace=self.store.identity['workspace_id'],source=self.store.source_hash,scope=dict(run_id=parent['run_id'],generation=parent['generation'],target=parent['target'])).to_dict()
                    with self.store.db() as c:c.execute('UPDATE batch_dispatches SET command=? WHERE id=?',(canonical(command).decode(),d['id']))
                reply=self.store.create_job(command)
            with self.store.db() as c:c.execute('UPDATE batch_dispatches SET job=? WHERE id=?',(reply['id'],d['id']))

    def _dispatch(self,batch):
        if self.get(batch['id'])['intent']!='RUN':return
        require(batch['spec']['source_hash']==self.store.source_hash,'EXECUTION_BINDING_CHANGED','Изменился source партии.')
        profiles={p['id']:p for p in self.store.profiles()}
        with self.store.db() as c:active=[json.loads(r[0]) for r in c.execute("SELECT spec FROM jobs WHERE state IN ('QUEUED','WAIT_RESOURCE','LAUNCHING','RUNNING','PAUSING','CANCELLING','OUTCOME_UNKNOWN')")]
        busy={profiles[s['profile_id']].get('gpu_uuid',profiles[s['profile_id']].get('fixture_resource_id','synthetic-contract')) for s in active if s['profile_id'] in profiles}
        def work(u):
            r=u['definition']['request']
            r=r.get('application',r)
            if batch['spec']['operation']=='SUITABILITY_RANK3' and r.get('cases'):
                scene=r['cases'][0]['scene'];return len(scene.get('source_z',[]))*max(1,__import__('math').prod(scene.get('shape_yx',[512,512])))
            if batch['spec']['operation'] in ('APPLY_PROJECT_3D','COMPARE_ABC') and r.get('grid'):
                from ..orthogonal_fields import make_plan
                grid=r['grid'];p=make_plan([len(grid['context_source_z']),*grid['shape_yx']],grid['spacing_zyx_um'],r['profile']['route_id'],r['profile']['D_reference'])
                z,y,x=p['field_shape_zyx'];return len(p['YX'])*y*x+len(p['ZX'])*p['virtual_Z']*x+len(p['ZY'])*p['virtual_Z']*y
            return 1
        pending=sorted([u for u in batch['units'] if u['state']=='PENDING'],key=lambda u:(-work(u),u['ordinal']))
        for id_ in batch['spec']['profile_ids']:
            if not pending:break
            require(id_ in profiles and digest(profiles[id_])==batch['spec']['profile_hashes'][id_],'EXECUTION_BINDING_CHANGED','Изменился профиль партии.')
            profile=profiles[id_];resource=profile.get('gpu_uuid',profile.get('fixture_resource_id','synthetic-contract'))
            if resource in busy:continue
            eligible=[u for u in pending if u['definition'].get('preferred_profile',id_)==id_]
            if not eligible:continue
            first=eligible[0];op=batch['spec']['operation'];size=1 if op in ('FINETUNE_FIXED_50','FINETUNE_ADAPTIVE','FINETUNE_XY_FIXED_100','FINETUNE_XY_ADAPTIVE','CHECK_XY_2D') else batch['spec'].get('unit_batch_size',4)
            def affinity(u):
                r=u['definition']['request']
                return (r['application']['target'],r['comparison']['model_role']) if op=='COMPARE_ABC' else r.get('target') if op=='APPLY_PROJECT_3D' else None
            chosen=[u for u in eligible if affinity(u)==affinity(first)][:size]
            childop='FINETUNE_TARGET_50' if op=='FINETUNE_FIXED_50' else 'FINETUNE_ADAPTIVE_TARGET' if op=='FINETUNE_ADAPTIVE' else op
            files={k:v for u in chosen for k,v in u['definition']['files'].items()}
            group=[]
            for u in chosen:
                item=dict(key=u['key'],request=u['definition']['request'])
                if u['definition'].get('resume_files'):
                    item['resume_files']={name:'handoff/'+h for name,h in u['definition']['resume_files'].items()}
                    files.update({'handoff/'+h:h for h in u['definition']['resume_files'].values()})
                group.append(item)
            payload=dict(schema='compass.remote-inputs/1',files=files,request=dict(operation=childop,units=group))
            dispatch=new_id();path=self.store.root/'batches'/batch['id']/(dispatch+'.json');atomic_json(path,payload)
            artifact=self.store.register_output(batch['project'],path,'batch-input-'+dispatch+'.json')
            command=dict(command_id=dispatch,project_id=batch['project'],operation='EXECUTE_UNITS',profile_id=id_,payload_artifact=artifact['sha256'],wall_seconds=max(10,min(604800,int(batch['deadline']-time.time()))),environment_kind=batch['spec']['environment_kind'],expected_revision=0)
            with self.store.db() as c:
                current=c.execute('SELECT intent FROM batches WHERE id=?',(batch['id'],)).fetchone()
                if current[0]!='RUN':return
                writable(self.store,batch['project'])
                c.execute('INSERT INTO batch_dispatches VALUES(?,?,?,?,?,?)',(dispatch,batch['id'],id_,canonical(command).decode(),None,time.time()))
                for u in chosen:c.execute("UPDATE batch_units SET state='ASSIGNED',dispatch=? WHERE batch=? AND key=?",(dispatch,batch['id'],u['key']))
            pending=[u for u in pending if u not in chosen];busy.add(resource)
        self._materialize(self.get(batch['id']))

    def _finish(self,batch):
        states=[u['state'] for u in batch['units']]
        active=any(s in (*ACTIVE,'ASSIGNED','QUEUED','WAIT_RESOURCE') for s in states)
        active=active or any(self.store.job(d['job'])['state'] in (*ACTIVE,'QUEUED','WAIT_RESOURCE') for d in batch['dispatches'] if d['job'])
        if batch['intent']!='RUN' and not active:
            state='PAUSED' if batch['intent']=='PAUSE' else 'CANCELLED'
            with self.store.db() as c:
                c.execute('UPDATE batch_units SET state=? WHERE batch=? AND state IN (\'PENDING\',\'ASSIGNED\')',(state,batch['id']))
                c.execute('UPDATE batches SET state=? WHERE id=?',(state,batch['id']))
            if state!='CANCELLED' or batch['spec']['operation']!='COMPARE_ABC':return
            batch=self.get(batch['id']);states=[u['state'] for u in batch['units']]
        if active or 'PENDING' in states:
            with self.store.db() as c:c.execute("UPDATE batches SET state=? WHERE id=?",('RUNNING' if active else 'QUEUED',batch['id']))
            return
        state='CANCELLED' if batch['intent']=='CANCEL' else 'SUCCEEDED' if states and all(s=='DONE' for s in states) else 'PARTIAL'
        if batch['state']==state and batch['result']:return
        done=[u for u in batch['units'] if u['state']=='DONE']
        result=dict(schema='compass.batch-result/1',operation=batch['spec']['operation'],environment_kind=batch['spec']['environment_kind'],expected_units=len(states),completed_units=len(done),units=[dict(key=u['key'],state=u['state'],error=u['error']) for u in batch['units']],models=[],artifacts=[],scientific_qualification=False,quality_metrics=None)
        for unit in done:
            r=unit['result'];result['models'].extend(r.get('models',[]) if isinstance(r.get('models'),list) else [])
            result['artifacts'].extend(r.get('artifacts',[]))
        if batch['spec']['operation']=='COMPARE_ABC':
            from ..comparison_report import aggregate,write,write_objects
            comparison=aggregate(batch['units'],batch['spec']['environment_kind']);result['comparison']=comparison
            folder=self.store.root/'batches'/batch['id']/('comparison-'+digest(comparison))
            for p in write(folder,comparison):result['artifacts'].append(self.store.register_output(batch['project'],p,p.name))
            def measurements():
                for u in done:
                    artifacts=[a for a in u['result']['artifacts'] if Path(a['name']).name=='measurement.json'];require(len(artifacts)==1,'ABC_MEASUREMENT','Нет единственных измерений варианта.')
                    path=Path(self.store.artifact(batch['project'],artifacts[0]['sha256'])['path']);require(file_hash(path)==artifacts[0]['sha256'],'ABC_MEASUREMENT','Изменились измерения.')
                    yield u['result'],read_json(path)
            p=write_objects(folder,measurements());result['artifacts'].append(self.store.register_output(batch['project'],p,p.name))
        if batch['spec']['operation']=='SUITABILITY_RANK3' and all('component_package' in u['result'] for u in done):
            from ..rating import calculate_component_package
            scenes=[s for u in done for s in u['result']['component_package']['scenes']]
            package=dict(schema='czi-route.components/1',scenes=scenes)
            result['component_package']=package;result['rating_rows']=calculate_component_package(package)['rows'] if scenes else []
            result['unscorable']=[v for u in done for v in u['result'].get('unscorable',[])]
            result.update(scoring_coverage(batch['spec'],batch['units'],all_done=state=='SUCCEEDED',unscorable=result['unscorable']))
            from ..scoring_requirements import numeric_completeness
            result['rating_completeness']=numeric_completeness(result['rating_rows'],3*len(batch['units']))
        path=self.store.root/'batches'/batch['id']/('report-'+digest(result)+'.json');atomic_json(path,result)
        result['artifacts'].append(self.store.register_output(batch['project'],path,'batch-report.json'))
        self.store.commit_result(dict(project=batch['project'],id=batch['id']+'-'+digest(result)[:16]),result)
        with self.store.db() as c:
            c.execute('UPDATE batches SET state=?,result=? WHERE id=?',(state,canonical(result).decode(),batch['id']))
            self.store.event(c,batch['project'],'BATCH_TERMINAL',dict(id=batch['id'],state=state))
