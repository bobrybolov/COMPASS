"""Immutable M06b documents, exact dependencies and a CPU command-line entry."""
import argparse
from pathlib import Path

from . import experiment_comparison as C, experiment_manager as E
from . import experiment_fluorometry as F, experiment_fluorometry_protocol as P
from . import experiment_fluorometry_raw as Raw, experiment_raw_inventory as I
from .analysis_contracts import identity, read, require, sealed, verify_sealed
from .analysis_input_passport import is_sha
from .core import atomic_json, check_cancel

SLOT=FOLDER='fluorometry'


def load(root,ref):
    require(ref['file']==f'{FOLDER}/{ref["id"]}.json','FLUORO_BINDING','Изменён адрес документа флуориметрии.')
    value=P.validate(C.load(root,ref,ref['schema']))
    require(all(value[k]==ref[k] for k in ('target','environment') if k in value),
            'FLUORO_BINDING','Область документа флуориметрии изменена.')
    return value


def dependencies(doc):
    schema=doc['schema']
    items=[]
    if schema in (P.QUESTION,P.DIRECT,P.RELATIVE,P.REGISTRATION) and doc.get('anatomy_id'):
        items.append((doc['anatomy_id'],P.ANATOMY))
    if schema==P.BRIDGE_PLAN:
        items.append((doc['direct_profile_id'],P.DIRECT))
    if schema==P.BRIDGE:
        items.append((doc['plan_id'],P.BRIDGE_PLAN))
    if schema==P.REPORT:
        items.append((doc['question']['id'],P.QUESTION))
        items.extend((key,None) for key in doc['inputs'])
    if schema==P.REGION_RETURN:
        items.append((doc['question_id'],P.QUESTION))
        items.extend((id_,P.REGISTRATION) for id_ in sorted({r['registration_id']
                     for r in doc['request']['rows'] if r.get('registration_id')}))
    return items


def validate_registry(root,state,*,parent=None,full=False):
    refs=state.get(SLOT,{})
    old=(parent or {}).get(SLOT,{})
    require(isinstance(refs,dict) and all(refs.get(k)==v for k,v in old.items()),
            'FLUORO_HISTORY','Нельзя переписать закреплённое измерение.')
    for id_,ref in refs.items():
        require(is_sha(id_) and ref['id']==id_ and ref['file']==f'{FOLDER}/{id_}.json'
                and ref['schema'] in P.SCHEMAS,
                'FLUORO_BINDING','Адрес документа флуориметрии недействителен.')
        if full and old.get(id_)!=ref:
            value=load(root,ref)
            _check_refs(value,state)


def _check_refs(value,state):
    require(value['experiment_id']==state['experiment_id'],'FLUORO_PROFILE_SCOPE','Документ другого эксперимента.')
    indexed=state.get(SLOT,{})
    for id_,kind in dependencies(value):
        info=indexed.get(id_)
        require(info and (not kind or info['schema']==kind) and info['environment']==value['environment']
                and (not info.get('target') or not value.get('target') or info['target']==value['target']),
                'FLUORO_DEPENDENCY','Нужна закреплённая совместимая редакция документа.')
    if value.get('inventory_id'):
        require(value['inventory_id'] in state.get(I.SLOT,{}),
                'FLUORO_DEPENDENCY','Сначала закрепите паспорт RAW, использованный в этом расчёте.')


def publish(root,document,*,expected,computed=False):
    value=P.validate(document)
    require(value['schema'] not in (P.BRIDGE,P.REPORT,P.REGION_RETURN) or computed,
            'FLUORO_REVIEW','Отчёт и перенос сохраняются из проверенного расчёта COMPASS.')
    def action(base,state):
        _check_refs(value,state)
        if value['schema']==P.QUESTION:
            inventory=I.load(root,state[I.SLOT][value['inventory_id']])
            members=C.members(base,state)
            require(inventory['design']==state['design']['id']
                    and all(p in members and p in inventory['members'] and inventory['members'][p]==I._member(members[p],base)
                            for p in value['projects']),
                    'FLUORO_INVENTORY_STALE','Обновите паспорт RAW под текущий состав и факторы.')
        rows=state.setdefault(SLOT,{})
        if value['id'] not in rows:
            ref=C.store(root,FOLDER,value)
            extra={k:value['question'][k] for k in ('scale','estimand')} if value['schema']==P.REPORT else {}
            if value['schema']==P.REGION_RETURN:
                extra['question_id']=value['question_id']
            rows[value['id']]=dict(ref,schema=value['schema'],environment=value['environment'],
                target=value.get('target'),inventory_id=value.get('inventory_id'),
                order=max((r['order'] for r in rows.values()),default=0)+1,**extra)
    return C.update(root,expected,action)[SLOT][value['id']]


def context(root):
    base=E.read(root)
    state=C.read_registry(root,base)
    return state,C.revisions(base,state)


def eligible_documents(root,state,q):
    """Automatic compatibility is tested per field by the frozen scopes."""
    kinds=(P.DIRECT,P.RELATIVE,P.ANATOMY,P.REGISTRATION,P.BRIDGE)
    return [load(root,ref) for ref in state.get(SLOT,{}).values() if ref['schema'] in kinds
            and ref['environment']==q['environment'] and ref['target'] in (None,q['target'])
            and (ref['schema'] not in (P.ANATOMY,P.REGISTRATION) or q['anatomy_id'])]


def transfer(root,plan_id,*,directories=(),cancel=None,progress=lambda *_:None):
    state,revision=context(root)
    refs=state.get(SLOT,{})
    plan=load(root,refs[plan_id])
    require(plan['schema']==P.BRIDGE_PLAN,'FLUORO_REPEAT_SCOPE','Выберите план повторной съёмки.')
    inventory=I.load(root,state[I.SLOT][plan['inventory_id']])
    direct=load(root,refs[plan['direct_profile_id']])
    value=F.select_repeat(inventory,plan,direct,Raw.NativePlanes(directories),cancel=cancel,progress=progress)
    check_cancel(cancel)
    publish(root,value,expected=revision,computed=True)
    return value


def region_returns(root,state,q):
    return [load(root,ref) for ref in state.get(SLOT,{}).values()
            if ref['schema']==P.REGION_RETURN and ref.get('question_id')==q['id']]


def region_context(root,q,archives,*,cancel=None):
    from .experiment_fluorometry_sources import Archives
    state,revision=context(root)
    ref=state.get(SLOT,{}).get(q['id'])
    require(ref and ref['schema']==P.QUESTION and load(root,ref)==q,
            'FLUORO_DEPENDENCY','Сначала закрепите исходный вопрос.')
    inventory=I.load(root,state[I.SLOT][q['inventory_id']])
    return (revision,inventory,P.index(eligible_documents(root,state,q)),Archives(archives,cancel),
            region_returns(root,state,q))


def plan_regions(root,q,*,archives=(),fields=None,cancel=None):
    from . import experiment_region_backfill as B
    state,revision=context(root)
    if q['id'] not in state.get(SLOT,{}):
        publish(root,q,expected=revision)
    _,inventory,docs,data,received=region_context(root,q,archives,cancel=cancel)
    return B.plan(inventory,q,docs,data,fields=fields,
                  measured=B.Received(q,received).values,cancel=cancel)


def accept_regions(root,request,part,*,archives=(),cancel=None):
    from . import experiment_region_backfill as B
    B.validate_part(part,request)
    state,_=context(root)
    ref=state.get(SLOT,{}).get(request['question_id'])
    require(ref and ref['schema']==P.QUESTION,'FLUORO_DEPENDENCY','В этом эксперименте нет исходного вопроса.')
    q=load(root,ref)
    revision,inventory,docs,data,stored=region_context(root,q,archives,cancel=cancel)
    B.current(request,inventory,q,docs,data,selected=part['items'],cancel=cancel)
    value=B.receipt(request,part)
    old=B.Received(q,stored)
    now=B.Received(q,[*stored,value])
    check_cancel(cancel)
    if all(v['id']!=value['id'] for v in stored):
        publish(root,value,expected=revision,computed=True)
    status=B.counts(part)
    reused=sum(item['signal'] is not None and key in old.values for key,item in part['items'].items())
    return dict(question=q,receipt=value['id'],accepted=status.pop('ACCEPTED',0)-reused,reused=reused,
                fields=sorted({r['field_id'] for r in request['rows'] if r['id'] in part['items']
                               and part['items'][r['id']]['signal'] is not None}),
                waiting=dict(status),outstanding=sum(r['id'] not in now.values for r in request['rows']))


def calculate_regions(root,q,request,*,archives=(),directories=(),assets=(),cancel=None,
                      progress=lambda *_:None,fixture=None,areas=None):
    from . import experiment_region_backfill as B
    require(fixture is None or q['environment']=='SYNTHETIC','FLUORO_NATIVE_BINDING','Реальный расчёт читает CZI.')
    _,inventory,docs,data,stored=region_context(root,q,archives,cancel=cancel)
    already=B.Received(q,stored).values
    addresses={r['id'] for r in request['rows']}
    require(areas is None or set(areas)<=addresses,'FLUORO_REGION_SCOPE','Область отсутствует в запросе.')
    selected=(addresses if areas is None else set(areas))-already.keys()
    return B.calculate(request,inventory,q,docs,data,fixture or Raw.NativePlanes(directories),
                       assets=assets,selected=selected,cancel=cancel,progress=progress)


def run(root,q,*,archives=(),directories=(),cancel=None,progress=lambda *_:None,fixture=None,recompute=False,
        mask_assets=(),read_roi_missing=True):
    state,revision=context(root)
    require(q.get('inventory_id') in state.get(I.SLOT,{}),
            'FLUORO_DEPENDENCY','Сначала закрепите паспорт RAW.')
    inventory=I.load(root,state[I.SLOT][q['inventory_id']])
    publish(root,q,expected=revision)
    state,revision=context(root)
    docs=eligible_documents(root,state,q)
    value=F.analyze(inventory,q,docs,archives=archives,directories=directories,root=root,reader=fixture,
                    recompute_missing=recompute,cancel=cancel,progress=progress,
                    region_returns=region_returns(root,state,q),mask_assets=mask_assets,
                    read_roi_missing=read_roi_missing)
    check_cancel(cancel)
    publish(root,value,expected=revision,computed=True)
    return value


def calibration(value,evidence_ref,source_family,root_family):
    """D07 /2 interchange. The M06b acquisition gate stays mandatory."""
    from .experiment_measurement import CALIBRATION, normalization
    P.validate(value)
    require(value['schema']==P.BRIDGE and value['state']=='VALIDATED',
            'FLUORO_BRIDGE_RECEIPT','Сначала нужен пройденный независимый CHECK повтора.')
    fit=value['fit']
    require(fit['uncertainty'] is not None,'FLUORO_D07_UNCERTAINTY','Для D07 нужен оценённый разброс переноса по участкам.')
    a,b=fit['a'],fit['b']
    ranges=fit['uncertainty']['predicted_bounds_ADU']
    uncertainty=max(abs(m-a*x-b) for x,bounds in zip(fit['range_adu'],ranges) for m in bounds)
    plan=value['plan']
    common=dict(target=value['target'],maximum_saturation_fraction=plan['maximum_saturation_fraction'])
    source=dict(common,family=source_family,a=a,b=b,range_ADU=fit['range_adu'],
                detector=plan['source_configuration'],acquisition=plan['scopes'],uncertainty=uncertainty)
    root=dict(common,family=root_family,a=1.,b=0.,range_ADU=plan['root_range_adu'],
              detector=plan['root_configuration'],acquisition=value['direct_profile']['scopes'],uncertainty=0.)
    provenance=dict(transfer_id=value['id'], plan_id=plan['id'],inventory_id=value['inventory_id'],
                    raw_pairs=sorted({a for pair in value['pairs'] for a in pair['native_addresses']}),
                    registrations=sorted(pair['registration'] for pair in value['pairs']),
                    partition=identity([(p['id'],p['site'],p['role']) for p in value['pairs']]),
                    verification=identity(fit))
    cal=sealed(dict(schema=CALIBRATION,qualification='VERIFIED_REPEAT_TRANSFER',scope_policy='M06B_ONLY',
                    evidence=evidence_ref,repeat_proof=provenance,scale_unit='ADU',
                    background_policy=value['direct_profile'].get('background') or 'NONE',
                    families=[source,root]))
    normalization(dict(raw_calibration=cal))
    return cal


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest='command',required=True)
    for name in ('repeat','measure','plan-regions','measure-regions','accept-regions'):
        sub=commands.add_parser(name)
        sub.add_argument('experiment',type=Path)
        sub.add_argument('source')
        sub.add_argument('output',type=Path)
        sub.add_argument('--raw-dir',type=Path,action='append',default=[])
        if name!='repeat':
            sub.add_argument('--archive',type=Path,action='append',default=[])
        if name in ('measure','measure-regions'):
            sub.add_argument('--mask-dir',type=Path,action='append',default=[])
        if name=='measure':
            sub.add_argument('--read-missing-raw',action='store_true')
        elif name=='plan-regions':
            sub.add_argument('--field',action='append')
        elif name=='accept-regions':
            sub.add_argument('--part',type=Path,required=True)
        elif name=='measure-regions':
            sub.add_argument('--area',action='append')
    args=parser.parse_args(argv)
    if args.command=='repeat':
        value=transfer(args.experiment,args.source,directories=args.raw_dir)
    elif args.command in ('measure','plan-regions'):
        question=verify_sealed(read(args.source),P.QUESTION)
        if args.command=='plan-regions':
            value=plan_regions(args.experiment,question,archives=args.archive,fields=args.field)['request']
        else:
            value=run(args.experiment,question,archives=args.archive,directories=args.raw_dir,
                      mask_assets=args.mask_dir,recompute=args.read_missing_raw)
    else:
        from .experiment_region_backfill import validate_request
        request=read(args.source)
        validate_request(request)
        if args.command=='measure-regions':
            state,_=context(args.experiment)
            ref=state.get(SLOT,{}).get(request['question_id'])
            require(ref and ref['schema']==P.QUESTION,'FLUORO_DEPENDENCY','В каталоге нет исходного вопроса.')
            question=load(args.experiment,ref)
            value=calculate_regions(args.experiment,question,request,archives=args.archive,
                                    directories=args.raw_dir,assets=args.mask_dir,areas=args.area)
        else:
            value=accept_regions(args.experiment,request,read(args.part),archives=args.archive)
    atomic_json(args.output,value)


if __name__=='__main__':
    main()
