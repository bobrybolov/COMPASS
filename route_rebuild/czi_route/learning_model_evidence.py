"""Catalogue adapters; strict legacy acceptance remains a separate contract.

An operator return can contain exact weights/cards while omitting plan/controller.
The versioned supplement admits compatible initial weights without promoting the
missing training evidence to a successful legacy acceptance or clean ancestry.
"""
from pathlib import Path,PurePosixPath
from .core import TARGETS,MODEL_SHA256,file_hash,RouteError
from .remote_contracts import read_json,digest,require,RemoteError
from . import experiment_manager as E
from .learning_catalog_contracts import pointer,child,supplement,read_bound


def training_evidence(root,value,run,plan,target):
    """Known history needs actual bound TRAIN, not just a valid model card."""
    from . import learning_data as D
    from .learning_catalog_contracts import read_evidence,capture_closure
    files=[];gaps=[]
    for source in [s for s in plan['sources'] if s['target']==target]:
        require(source['role']=='TRAIN','MODEL_TRAIN_SCOPE','Карта модели ссылается на CHECK как на TRAIN.')
        project=value['projects'][source['project_id']]
        require(source['biological_unit_id']==project['biological_unit_id'] and source['environment']==project['environment'],
                'MODEL_TRAIN_SCOPE','В плане TRAIN подменён биологический образец или REAL/SYN.')
        for prior in value['sources'].values():
            if prior['native_identity']==source['native_identity'] or E.scene_key(value,prior['project_id'],prior['scene_id'])==E.scene_key(value,source['project_id'],source['scene_id']):
                require(prior['role']!='CHECK','MODEL_CHECK_TRAIN_CONFLICT','Эта acquisition закреплена как CHECK; её нельзя выдать за исходный TRAIN модели.')
        locations=[(Path(run)/'pool',source)]
        # An exact registered closure can recover a missing run-local copy.
        for row in value['sources'].values():
            if all(row.get(k)==source.get(k) for k in ('target','role','environment','native_identity','geometry','provenance')) \
                    and row['data']['sha256']==source['data']['sha256'] \
                    and E.scene_key(value,row['project_id'],row['scene_id'])==E.scene_key(value,source['project_id'],source['scene_id']):
                locations.append((Path(root),row))
        for container,row in locations:
            try:
                D.arrays(container,row);proof=read_evidence(container,row)
                captured=[]
                if proof:
                    capture_closure(container,root,row);captured=[row['catalog_evidence'],*proof['files']]
                elif row['environment']=='REAL':
                    D.fresh(row)
                    origins=(row.get('origin') or {}).get('files',{})
                    require(origins,'MODEL_TRAIN_EVIDENCE_MISSING','Нет исходных W/GT/подготовки TRAIN.')
                    for ref in origins.values():captured.append(E.capture(root,ref['path'],expected_sha256=ref['sha256']))
                captured.append(E.capture(root,E.checked(container,row['data']),expected_sha256=row['data']['sha256']))
                files.extend(captured);break
            except (OSError,ValueError,KeyError,RemoteError,RouteError):continue
        else:gaps.append('ORIGINAL_TRAIN_EVIDENCE_MISSING:'+source['scene_id'])
    return files,gaps


def models_from_path(path):
    path=Path(path).resolve();value,origin=read_bound(path);index=None;inputs=[origin]
    if value.get('schema')=='compass.operator-selective-return/1':
        index=value;entries=value['files'];entry=entries.get('models/model-collection.json')
        require(entry,'CATALOG_MODEL_COLLECTION_MISSING','Возврат не содержит коллекцию моделей.')
        file=child(path.parent,'models/model-collection.json')
        require(file_hash(file)==entry['sha256'],'CATALOG_INPUT_CHANGED','Изменена коллекция возвращённых моделей.')
        collection_path=file;value,descriptor=read_bound(file);inputs.append(descriptor)
    elif value.get('schema')=='compass.model-return/1':
        require(value.get('model_set_file') and value.get('model_set_sha256'),
                'LEARNING_MODEL_SET','Возврат ещё не содержит полного принятого комплекта.')
        collection_path=child(path.parent,value['model_set_file'])
        declared_sha=value['model_set_sha256']
        value,descriptor=read_bound(collection_path)
        require(descriptor['sha256']==declared_sha,
                'LEARNING_MODEL_CHANGED','Изменился принятый комплект.')
        inputs.append(descriptor)
    else:collection_path=path
    def resolve(logical):
        if index is None:return child(collection_path.parent,logical)
        remote=(PurePosixPath(index['files']['models/model-collection.json']['remote']).parent/PurePosixPath(logical)).as_posix()
        matches=[(name,row) for name,row in index['files'].items() if row.get('remote')==remote]
        require(len(matches)==1,'CATALOG_MODEL_FILE_MISSING','Нет однозначной привязки файла в возврате.',logical=logical)
        name,row=matches[0];file=child(path.parent,name)
        require(file.is_file() and file.stat().st_size==row['bytes'] and file_hash(file)==row['sha256'],
                'CATALOG_MODEL_FILE_CHANGED','Файл возвращённой модели отсутствует или изменён.',logical=logical)
        return file
    return collection_path,value,resolve,inputs


def _partial_xy(card,collection,target,entry,weight):
    from .xy_protocol import PROFILE,FIXED,ADAPTIVE,recipe_for
    require(card.get('schema')=='compass.xy-model/1' and card.get('geometry')=='YX_ONLY'
            and card.get('file')=='last_model.pt'
            and card.get('target')==target==entry.get('target') and card.get('mode')==collection['mode']==entry['mode']
            and card.get('training_input_sha256')==collection['training_input_sha256'],
            'MODEL_TARGET_ROUTE_CONFLICT','Карта, канал, маршрут или обучающий вход не совпали.')
    recipe_for(card['recipe_sha256'])
    epochs=card.get('epochs')
    require(type(epochs) is int and epochs in range(10,101,10) and epochs==entry['epochs']
            and card['updates']==18*epochs and card['sections_per_epoch']==18
            and card['mode'] in (FIXED,ADAPTIVE) and (card['mode']!=FIXED or epochs==100)
            and card.get('fresh_final_from_base') is True and card.get('base_sha256')==MODEL_SHA256
            and card.get('CHECK_used') is False and card.get('scientific_qualification') is False,
            'MODEL_DOSE_EVIDENCE','Не подтверждены финальные веса, BASE или объявленная доза.')
    require(card.get('sha256')==entry['checkpoint_sha256']==file_hash(weight)
            and card.get('profile_sha256')==collection.get('profile_sha256')==digest(PROFILE)
            and len(card.get('source_TRAIN',[]))==len(set(card['source_TRAIN']))==2,
            'MODEL_WEIGHTS_EVIDENCE','Не совпали фактические веса, профиль или состав TRAIN.')
    real=collection['environment_kind']=='REAL'
    require(card['model_kind']==('FULL_CPSAM_V2_REAL_XY' if real else 'SYNTHETIC_XY_NOT_CPSAM'),
            'MODEL_ARCHITECTURE_CONFLICT','Не совпали архитектура или REAL/SYN.')
    if real:
        r=card['runtime']
        require(r.get('dtype')=='float32' and r.get('AMP') is False and r.get('device') in ('cpu','cuda')
                and r.get('cellpose',r.get('versions',{}).get('cellpose'))=='4.2.1.1'
                and str(r.get('torch',r.get('versions',{}).get('torch',''))).split('+')[0]=='2.14.0',
                'MODEL_RUNTIME_CONFLICT','Карта не подтверждает закреплённый полный CPSAM float32.')
    return card


def inspect_legacy_3d(root,value,file,collection,resolve,inputs,targets,boundary,progress):
    """The final-model-set /1 reader remains strict for both 3D recipes.

    This additive catalogue path keeps each prior card in its own bytes and
    uses the existing generation validator. No historical dose is rewritten.
    """
    from .model_return import validate_real_card,validate_generation
    from .learning_models import legacy_history
    pid=E.canonical(value,collection['project_id'])
    require(pid in value['projects'] and value['projects'][pid]['environment']=='REAL',
            'CATALOG_MODEL_PROJECT','Комплект другого проекта или REAL/SYN типа.')
    provenance=collection['provenance'];cards={};metadata={};missing=[];models=[]
    collection_ref=next(r for r in inputs if r['path']==str(file.resolve()))
    require(set(collection['models'])==set(TARGETS),'MODEL_SET_INCOMPLETE','Получены не все три целевые модели.')
    # First establish one exact declared generation. Missing card evidence
    # cannot be silently taken as a different valid generation.
    for target in TARGETS:
        boundary();entry=collection['models'][target]
        manifest=resolve(entry['manifest_file']);card,ref=read_bound(manifest)
        require(ref['sha256']==entry['manifest_sha256'] and card['sha256']==entry['checkpoint_sha256'],
                'CATALOG_MODEL_CARD_CHANGED','Карта отличается от коллекции.')
        validate_real_card(card,target,provenance)
        cards[target]=card;metadata[target]=(manifest,ref,entry)
    validate_generation(cards)
    for target in (t for t in TARGETS if t in targets):
        boundary();card=cards[target];manifest,cardref,entry=metadata[target]
        try:
            weight=resolve(entry['checkpoint_file']);wref=pointer(weight)
            require(wref['sha256']==card['sha256'],'MODEL_WEIGHTS_EVIDENCE','Не совпали фактические веса, профиль или состав TRAIN.')
            bindings=[cardref,wref,*[metadata[t][1] for t in TARGETS]]
            files=[E.capture(root,file,expected_sha256=collection_ref['sha256']),
                   *[E.capture(root,metadata[t][0],expected_sha256=metadata[t][1]['sha256']) for t in TARGETS]]
            if card['schema']=='compass.adaptive-model/1':
                from .adaptive_model import validate_evidence
                plan,pr=read_bound(manifest.parent/'plan.json')
                report,rr=read_bound(manifest.parent/'adaptive-report.json')
                validate_evidence(card,plan,report)
                bindings.extend([pr,rr])
                files.extend(E.capture(root,r['path'],expected_sha256=r['sha256']) for r in (pr,rr))
            scene_ids=provenance['training_input']['source_TRAIN']
            rows,known,reason=legacy_history(value,collection['project_id'],target,scene_ids,file.parent,
                                            provenance['training_input']['input_manifest_sha256'])
            bio=value['projects'][pid]['biological_unit_id']
            if known:
                try:
                    for source in rows:
                        files.append(E.capture(root,E.checked(root,source['data'])))
                        from .learning_catalog_contracts import read_evidence
                        proof=read_evidence(root,source)
                        if proof:files.extend([source['catalog_evidence'],*proof['files']])
                        else:
                            from .learning_route_history import training_evidence_readonly
                            legacy,gaps=training_evidence_readonly(source)
                            require(not gaps,'MODEL_TRAIN_EVIDENCE_MISSING','Нет исходных W/GT/подготовки TRAIN.')
                            files.extend(E.capture(root,r['path'],expected_sha256=r['sha256']) for r in legacy)
                except (OSError,ValueError,KeyError,RemoteError,RouteError):
                    known=False;reason='ORIGINAL_TRAIN_EVIDENCE_MISSING'
            weights=E.capture(root,weight,expected_sha256=card['sha256'])
            descriptor=E.capture(root,manifest,expected_sha256=cardref['sha256'])
            gaps=[] if known else [reason]
            evidence=supplement(root,kind='MODEL',original=dict(weights_sha256=weights['sha256'],
                card_sha256=descriptor['sha256'],collection_sha256=collection_ref['sha256']),
                files=files,facts=dict(target=target,route='ORTHOGONAL',epochs=card['epochs'],updates=card['updates'],
                    source_TRAIN=scene_ids,current_TRAIN=[dict(scene_id=s['scene_id'],project_id=s['project_id'],
                    biological_unit_id=s['biological_unit_id'],data_sha256=s['data']['sha256']) for s in rows],
                    current_TRAIN_evidence='VERIFIED' if known else 'UNVERIFIED_ORIGINAL_BINDINGS',
                    ancestry='KNOWN' if known else 'ANCESTRY_UNKNOWN',strict_legacy_acceptance=True,
                    BASE_sha256=MODEL_SHA256,CHECK_algorithm_selection=False,CHECK_human_use='UNKNOWN'),missing=gaps)
            row=dict(experiment_id=value['experiment_id'],target=target,route='ORTHOGONAL',
                parent_model_id=None,selection_model_ids=[],weights=weights,card=descriptor,
                model_engine='FULL_CPSAM',data_environment='REAL',
                exposure=dict(source_identities=sorted({s['native_identity'] for s in rows}),
                              biological_units=[bio],history_known=known),
                trained_biological_units=[bio],run_id=provenance['binding'].get('job_id',provenance['binding'].get('batch_id',digest(collection))),
                model_kind=card['model_kind'],status='FINAL_MODEL_READY',runtime=card['runtime'],
                profile_sha256=card.get('profile_sha256',card['protocol_sha256']),
                origin='CATALOG_VERIFIED_EVIDENCE_V1',history_reason=reason,
                catalog_evidence=evidence,scientific_qualification=False)
            E.check_model_conflict(value,row);row['id']=digest(row);models.append(row);inputs.extend(bindings)
        except (OSError,ValueError,KeyError,RemoteError,RouteError) as error:
            missing.append(dict(target=target,state=getattr(error,'code','MODEL_INPUT_MISSING'),reason=str(error),
                expected_weights_sha256=entry['checkpoint_sha256'],declared_epochs=card['epochs']))
        progress(stage='MODEL',target=target,completed=len(models)+len(missing),total=len(targets))
    return models,missing,inputs,pid


def inspect(root,path,*,weights=None,targets=TARGETS,boundary=lambda:None,progress=lambda **kw:None):
    from . import learning_models as M
    root=Path(root);value=E.read(root);file,collection,resolve,inputs=models_from_path(path)
    schema=collection.get('schema');models=[];missing=[]
    collection_ref=next(r for r in inputs if r['path']==str(file.resolve()))
    if schema=='compass.final-model-set/1':
        return inspect_legacy_3d(root,value,file,collection,resolve,inputs,targets,boundary,progress)
    require(schema in ('compass.xy-model-collection/1','compass.experiment-model-collection/1'),
            'CATALOG_MODEL_FORMAT','Выберите коллекцию моделей либо индекс проверенного возврата.')
    declared_targets=collection.get('targets',list(collection['models']))
    require(isinstance(collection['models'],dict) and declared_targets and len(declared_targets)==len(set(declared_targets))
            and set(declared_targets)<=set(TARGETS) and set(collection['models'])<=set(declared_targets),
            'CATALOG_MODEL_ROSTER','Неверный объявленный состав каналов коллекции.')
    pid=E.canonical(value,collection['project_id']) if schema=='compass.xy-model-collection/1' else None
    if schema=='compass.xy-model-collection/1':
        require(pid in value['projects'] and collection['environment_kind']==value['projects'][pid]['environment'],
                'CATALOG_MODEL_PROJECT','Комплект другого проекта или REAL/SYN типа.')
    else:
        require(collection.get('experiment_id')==value['experiment_id'],'CATALOG_MODEL_PROJECT','Комплект другого эксперимента.')
        declared,plan_ref=read_bound(file.parent/'plan.json')
        require(declared.get('experiment_id')==value['experiment_id'],'CATALOG_MODEL_PROJECT','План другого эксперимента.')
        projects=sorted({E.canonical(value,s['project_id']) for s in declared['sources']})
        require(projects and set(projects)<=set(value['projects']),'CATALOG_MODEL_PROJECT','План ссылается на отсутствующий проект.')
        pid=projects[0]
    for target in (t for t in TARGETS if t in targets and t in declared_targets):
        boundary()
        entry=collection['models'].get(target)
        if entry is None:
            missing.append(dict(target=target,state='CATALOG_MODEL_CHANNEL_MISSING',
                                reason='В коллекции отсутствует выбранный канал.'))
            continue
        card=None;card_ref=None
        try:
            require(target in TARGETS,'MODEL_TARGET_ROUTE_CONFLICT','Неизвестный канал модели.')
            complete=False;bindings=[];files=[];facts={};gaps=[]
            if schema=='compass.xy-model-collection/1':
                cardfile=resolve(entry['manifest_file']);card,card_ref=read_bound(cardfile)
                require(card_ref['sha256']==entry['manifest_sha256'],'CATALOG_MODEL_CARD_CHANGED','Карта отличается от коллекции.')
                require(card.get('target')==target,'MODEL_TARGET_ROUTE_CONFLICT','Карта другого канала.')
                weight=Path(weights[target]).expanduser() if weights and target in weights else resolve(entry['checkpoint_file'])
                _partial_xy(card,collection,target,entry,weight)
                # A relocated return must declare every retained original path.
                # Never guess an adjacent file as the lost plan or selection.
                evidence={};evidence_refs={}
                prefix=PurePosixPath(entry['manifest_file']).parent
                for name in ('plan.json','selection.json','training-report.json'):
                    try:
                        p=resolve((prefix/name).as_posix());require(p.is_file(),'CATALOG_MODEL_FILE_MISSING','Нет '+name)
                        evidence[name]=p;_,evidence_refs[name]=read_bound(p)
                    except (OSError,ValueError,RemoteError):gaps.append('MISSING_'+name.upper().replace('.','_'))
                if len(evidence)==3:
                    # This call deliberately does not gain a tolerant fallback.
                    from .xy_models import accept
                    # Original layout only; mapped layouts are validated in a
                    # bounded read-only materialization of those exact files.
                    import tempfile,shutil,os
                    temporary=root/'catalog/materialized';temporary.mkdir(parents=True,exist_ok=True)
                    with tempfile.TemporaryDirectory(prefix='xy-',dir=temporary) as td:
                        d=Path(td)
                        for n,p in dict(evidence,**{'model_manifest.json':cardfile}).items():
                            shutil.copyfile(p,d/n)
                            expected=card_ref if n=='model_manifest.json' else evidence_refs[n]
                            require(file_hash(d/n)==expected['sha256'],'CATALOG_INPUT_CHANGED','Метаданные изменились во время проверки.')
                        immutable=E.capture(root,weight,expected_sha256=card['sha256']);stored=E.checked(root,immutable)
                        try:os.link(stored,d/card['file'])
                        except OSError:shutil.copyfile(stored,d/card['file'])
                        accepted=accept(d,target=target,mode=collection['mode'],input_sha256=collection['training_input_sha256'],environment=collection['environment_kind'])
                        require(accepted==card,'MODEL_PROVENANCE_CONFLICT','Строгий reader получил другую карту.');complete=True
                for name,p in evidence.items():
                    descriptor=evidence_refs[name];bindings.append(descriptor);files.append(E.capture(root,p,expected_sha256=descriptor['sha256']))
                if 'training-report.json' in evidence:
                    report=read_json(evidence['training-report.json'])
                    require(report.get('model')==card and report.get('plan_sha256')==card['plan_sha256']
                            and report.get('selection')==card['selection'] and report.get('state')=='FINAL_MODEL_READY',
                            'MODEL_REPORT_CONFLICT','Отчёт и исходная карта противоречат друг другу.')
                source_rows,known,reason=M.legacy_history(value,collection['project_id'],target,card['source_TRAIN'],file.parent,collection['training_input_sha256'])
                known=bool(complete and known)
                if not known:gaps.append(reason if reason!='EXACT_FROZEN_W_GT_PREPARATION_BINDING' else 'STRICT_LEGACY_EVIDENCE_INCOMPLETE')
                bio=value['projects'][pid]['biological_unit_id'];run=collection['run_id'];route='XY'
                exposure=dict(source_identities=sorted({s['native_identity'] for s in source_rows}),biological_units=[bio],history_known=known)
                parent=None;selection=[];engine='FULL_CPSAM' if collection['environment_kind']=='REAL' else 'ANALYTICAL';environment=collection['environment_kind']
                facts.update(epochs=card['epochs'],updates=card['updates'],source_TRAIN=card['source_TRAIN'],
                             current_TRAIN=[dict(scene_id=s['scene_id'],project_id=s['project_id'],
                                 registered_source_id=s['id'],data_sha256=s['data']['sha256']) for s in source_rows] if known else
                                 [dict(scene_id=s,project_id=collection['project_id']) for s in card['source_TRAIN']],
                             current_TRAIN_evidence='VERIFIED' if known else 'UNVERIFIED_ORIGINAL_BINDINGS',
                             BASE_sha256=card['base_sha256'],architecture=card['model_kind'],strict_legacy_acceptance=complete,
                             declared_plan_sha256=card['plan_sha256'],CHECK_algorithm_selection=card['CHECK_used'],CHECK_human_use='UNKNOWN')
            else:
                plan=declared;folder=child(file.parent,'targets/'+target)
                # Verify the original reader against a closed snapshot of the
                # exact metadata bytes; mutable origins never validate themselves.
                import tempfile,shutil,os
                metadata={}
                for name in ('model-card.json','model-commit.json','inference-profile.json','training-report.json'):
                    p=folder/name;_,ref=read_bound(p);bindings.append(ref)
                    metadata[name]=E.capture(root,p,expected_sha256=ref['sha256'])
                cardfile=folder/'model-card.json';card_ref=next(r for r in bindings if r['path']==str(cardfile.resolve()))
                weight=folder/'last_model.pt'
                if not weight.is_file():
                    existing=next((v['weights'] for v in value['models'].values()
                             if v['target']==target and v['run_id']==collection['run_id']
                             and v['card']['sha256']==card_ref['sha256']
                             and v['weights']['sha256']==entry['weights_sha256']),None)
                    require(existing,'CATALOG_MODEL_FILE_MISSING','Нет точной локальной копии опубликованных весов.')
                    weight=E.checked(root,existing)
                immutable=E.capture(root,weight,expected_sha256=entry['weights_sha256'])
                temporary=root/'catalog/materialized';temporary.mkdir(parents=True,exist_ok=True)
                with tempfile.TemporaryDirectory(prefix='modern-',dir=temporary) as td:
                    d=Path(td)
                    for name,ref in metadata.items():shutil.copyfile(E.checked(root,ref),d/name)
                    os.link(E.checked(root,immutable),d/'last_model.pt')
                    card=M.accept(d,plan)
                require(collection['plan_sha256']==digest(plan) and collection['run_id']==plan['run_id']
                        and collection['route']==plan['route'] and collection['data_environment']==plan['data_environment']
                        and entry==dict(card_file='targets/'+target+'/model-card.json',card_sha256=file_hash(folder/'model-card.json'),
                            weights_file='targets/'+target+'/last_model.pt',weights_sha256=card['sha256']),
                        'MODEL_COLLECTION_CONFLICT','Коллекция не совпала с закреплённым запуском и картой.')
                parent=card['parent_model_id'];selection=card['selection_model_ids']
                for ancestor in [parent,*selection]:
                    require(ancestor is None or ancestor in value['models'],'MODEL_PARENT_MISSING','Импортируйте предшественника раньше потомка.')
                route=card['route'];engine=card['model_engine'];environment=card['data_environment'];run=card['run_id'];exposure=dict(card['exposure']);known=exposure['history_known'];bio=None
                train_files,train_gaps=training_evidence(root,value,file.parent,plan,target);files.extend(train_files);gaps.extend(train_gaps)
                known=bool(known and not train_gaps and all(E.exposures(value,p)['history_known'] for p in [parent,*selection] if p))
                exposure['history_known']=known
                if not known:gaps.append('ANCESTRY_UNKNOWN')
                files.extend(metadata.values())
                bindings.append(plan_ref);files.append(E.capture(root,file.parent/'plan.json',expected_sha256=plan_ref['sha256']))
                facts.update(epochs=card['epochs'],updates=card['updates'],source_TRAIN=card['source_TRAIN'],
                    current_TRAIN=[dict(scene_id=s['scene_id'],project_id=s['project_id'],biological_unit_id=s['biological_unit_id'],data_sha256=s['data']['sha256']) for s in plan['sources'] if s['target']==target],
                    current_TRAIN_evidence='VERIFIED' if not train_gaps else 'PARTIAL',strict_legacy_acceptance=True,CHECK_algorithm_selection=False,CHECK_human_use='UNKNOWN')
            bindings.extend([pointer(weight),card_ref])
            weight_ref=E.capture(root,weight,expected_sha256=card['sha256']);descriptor=E.capture(root,cardfile,expected_sha256=card_ref['sha256'])
            original=dict(weights_sha256=weight_ref['sha256'],card_sha256=descriptor['sha256'],collection_sha256=collection_ref['sha256'])
            facts.update(target=target,route=route,ancestry='KNOWN' if known else 'ANCESTRY_UNKNOWN')
            extra=supplement(root,kind='MODEL',original=original,files=files+[E.capture(root,file,expected_sha256=collection_ref['sha256'])],facts=facts,missing=sorted(set(gaps)))
            row=dict(experiment_id=value['experiment_id'],target=target,route=route,parent_model_id=parent,selection_model_ids=selection,
                     weights=weight_ref,card=descriptor,model_engine=engine,data_environment=environment,exposure=exposure,
                     trained_biological_units=card.get('trained_biological_units',[bio] if bio else []),run_id=run,
                     model_kind=card['model_kind'],status='FINAL_MODEL_READY',runtime=card['runtime'],profile_sha256=card.get('inference_profile_sha256',card.get('profile_sha256')),
                     origin='CATALOG_VERIFIED_EVIDENCE_V1',catalog_evidence=extra,history_reason='KNOWN' if known else 'ANCESTRY_UNKNOWN',scientific_qualification=False)
            E.check_model_conflict(value,row);row['id']=digest(row);models.append(row);inputs.extend(bindings)
            progress(stage='MODEL',target=target,completed=len(models),total=len(collection['models']))
        except (OSError,ValueError,KeyError,RemoteError,RouteError) as error:
            gap=dict(target=target,state=getattr(error,'code','MODEL_INPUT_MISSING'),reason=str(error),
                expected_weights_sha256=entry.get('checkpoint_sha256',entry.get('weights_sha256')),
                registered_weight_file=entry.get('checkpoint_file',entry.get('weights_file')),declared_epochs=entry.get('epochs'))
            if card_ref and card_ref['sha256']==entry.get('manifest_sha256') and card.get('target')==target:
                try:
                    gap['card_archive']=E.capture(root,cardfile,expected_sha256=card_ref['sha256'])
                    gap['declared_TRAIN']=card.get('source_TRAIN',[]);gap['declared_updates']=card.get('updates')
                    gap['card_status']='CARD_BYTES_VERIFIED_WEIGHTS_NOT_ADMITTED'
                except (OSError,RemoteError) as archive_error:gap['card_archive_error']=str(archive_error)
            missing.append(gap)
    for target in declared_targets:
        if target not in collection['models']:missing.append(dict(target=target,state='MODEL_NOT_RETURNED',reason='Объявленная модель канала отсутствует в коллекции.'))
    return models,missing,inputs,pid
