"""CPU-only adapters. Existing REAL CUDA admission stays strict for older work."""
from pathlib import Path
from ..core import file_hash
from ..remote_contracts import require,read_json
from ..xy_volume_remote import OPERATIONS

def execute(ctx,operation):
    require(operation in OPERATIONS,'XV_OPERATION','Неизвестная CPU операция.');args=ctx.request['request'];task=args['task'];profile=ctx.request['profile'];folder=ctx.folder/'volume';python=profile.get('useg_python')
    if args.get('blockers'):return dict(state='BLOCKED',blockers=args['blockers'],output_files=[])
    if operation=='ASSEMBLE_XY_3D':
        from ..xy_volume_runtime import assemble
        from ..xy_volume_input import read
        from ..xy_qc_diagnostics import source_folder
        inp=ctx.file(task['input']);source=read(inp,False)
        require(all(source[k]==args[k] for k in ('project_id','scene_id','target')) and source['environment_kind']==ctx.request['environment_kind'],'XV_BINDING','Чужой input в CPU worker.')
        result=assemble(inp,read_json(ctx.file(task['profile'])),folder,python=python,boundary=ctx.boundary,progress=ctx.progress)
        sidecar=source_folder(inp)
        if sidecar.exists():
            require((sidecar/'commit.json').is_file() and (sidecar/'source.json').is_file()
                    and result['files'].get('qc_diagnostics/source.json')==file_hash(sidecar/'source.json'),
                    'XV_RETURN_CLOSURE','Объём не сохранил исходную XY-диагностику.')
    elif operation=='SELECT_XY_3D_METHOD':
        from ..xy_volume_selection import compare,POLICY_SHA
        require(task['policy_sha256']==POLICY_SHA,'XV_AUTO_POLICY_CHANGED','Другой рецепт межметодного выбора.')
        result=compare([ctx.file(n) for n in task['inputs']],[ctx.file(n) for n in task['GT']],folder,python=python,boundary=ctx.boundary,progress=ctx.progress)
        require(result['binding']['project_id']==args['project_id'] and result['binding']['target']==args['target'],'XV_AUTO_RETURN_BINDING','Чужой канал/проект сравнения.')
    elif operation=='CALIBRATE_XY_3D_PROFILE':
        from ..xy_volume_check import calibrate
        result=calibrate([ctx.file(n) for n in task['inputs']],[ctx.file(n) for n in task['GT']],task['method'],folder,python=python,boundary=ctx.boundary,progress=ctx.progress)
    elif operation=='EVALUATE_XY_3D':
        from ..xy_volume_check import evaluate
        result=evaluate(ctx.file(task['unit']),ctx.file(task['GT']),folder)
    else:
        from ..xy_volume_project import predict
        from ..xy_volume_input import read
        from ..xy_qc_diagnostics import source_files
        output=predict(ctx.file(task['image']),ctx.file(task['weights']),folder,python=profile.get('xy_python',profile['python']),model_folder=ctx.file(task['model_folder']).parent if task.get('model_folder') else None,reuse_input=ctx.file(task['reuse_input']) if task.get('reuse_input') else None,execution_profile=profile if profile.get('device')=='cuda' else None,boundary=ctx.boundary,progress=ctx.progress)
        neutral=read(output,False)
        logits=source_files(output,'neutral')
        require(logits,'XV_RETURN_CLOSURE','XY-прогноз завершён без исходных cellprob. Возврат удержан.')
        selected=[output.parent/n for n in ('input.json','commit.json',*neutral['files'])]+list(logits.values())
        result=dict(state='MASKS_READY',input_sha256=file_hash(output))
    if operation=='ASSEMBLE_XY_3D':
        selected=[folder/n for n in ('unit.json','commit.json',*result['files'])]
    elif operation=='CALIBRATE_XY_3D_PROFILE':
        selected=[folder/n for n in ('profile.json','selection.json','candidates.json','scores.json')]
    elif operation=='SELECT_XY_3D_METHOD':
        selected=[folder/n for n in ('method-report.json','method-report-commit.json')]
    elif operation=='EVALUATE_XY_3D':
        selected=[p for p in sorted(folder.rglob('*')) if p.is_file() and p.suffix not in ('.log','.npy') and 'pieces' not in p.parts and not p.name.startswith('.')]
    result=dict(result,output_files=[ctx.output(p) for p in selected],scientific_qualification=False)
    return result
