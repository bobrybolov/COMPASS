"""Derived pipeline diagnostics; never scientific acceptance or poweroff authority."""
import csv,html,io,os,platform,resource,statistics,time
from contextlib import contextmanager
from datetime import datetime,timezone
from pathlib import Path
from czi_route.core import atomic_json,atomic_bytes,file_hash
from czi_route.remote_contracts import read_json,digest,require

STAGES=('QUEUE','ASSEMBLY','VERIFICATION','PUBLICATION','RETURN','FINAL_SHA')


def io_usage():
    p=Path('/proc/self/io')
    return {k:int(v) for line in p.read_text().splitlines() for k,v in [line.split(':',1)]} if p.exists() else {}


def summary(values):
    values=sorted(values)
    return dict(n=len(values),median=statistics.median(values) if values else None,minimum=min(values) if values else None,
                maximum=max(values) if values else None,p95=values[min(len(values)-1,int(.95*len(values)))] if len(values)>=20 else None,
                p95_reason=None if len(values)>=20 else 'FEWER_THAN_20_OBSERVATIONS')


class Performance:
    def __init__(self,source_hash,*,pins=None,condition='COLD_START_THEN_WARM',boot_id=None):
        self.source_hash=source_hash;self.pins=pins or {};self.condition=condition;self.samples=[]
        self.initial_completed_cycles=0;self.started=time.monotonic();self.cpu=time.process_time();self.io=io_usage();self.boot_id=boot_id or (Path('/proc/sys/kernel/random/boot_id').read_text().strip() if Path('/proc/sys/kernel/random/boot_id').exists() else None)
    @contextmanager
    def stage(self,name):
        started=time.monotonic();cpu=time.process_time()
        try:yield
        finally:self.samples.append(dict(stage=name,seconds=time.monotonic()-started,CPU_seconds=time.process_time()-cpu))
    def write(self,folder,*,completed_cycles=0,correctness='NOT_RUN',cache=None,http=None,completed_batches=0):
        groups={s:summary([v['seconds'] for v in self.samples if v['stage']==s]) for s in sorted({v['stage'] for v in self.samples})}
        elapsed=time.monotonic()-self.started;usage=resource.getrusage(resource.RUSAGE_SELF);now_io=io_usage()
        value=dict(schema='compass.xy-volume-performance/1',source_hash=self.source_hash,pins=self.pins,boot_id=self.boot_id,
                   environment=dict(Python=platform.python_version(),machine=platform.machine(),OS=platform.platform(),CPU_threads=os.cpu_count()),
                   condition=self.condition,OS_page_cache='NOT_CONTROLLED_NOT_DROPPED',samples=self.samples,stages=groups,
                   wall_seconds=elapsed,CPU_seconds=time.process_time()-self.cpu,peak_RSS_bytes=usage.ru_maxrss*(1 if platform.system()=='Darwin' else 1024),
                   IO={k:now_io.get(k,0)-v for k,v in self.io.items()},HTTP=http,cache=dict(cache.stats) if cache else None,
                   completed_cycles=completed_cycles,initial_completed_cycles=self.initial_completed_cycles,completed_cycles_in_session=max(0,completed_cycles-self.initial_completed_cycles),completed_batches=completed_batches,throughput_per_hour=3600*(completed_cycles-self.initial_completed_cycles)/elapsed if completed_cycles>self.initial_completed_cycles and elapsed>0 else None,
                   correctness=correctness,scientific_qualification=False,bottleneck=max(groups,key=lambda s:sum(v['seconds'] for v in self.samples if v['stage']==s)) if groups else None)
        folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);atomic_json(folder/'performance.json',value)
        output=io.StringIO();writer=csv.writer(output,lineterminator='\n');writer.writerow(['stage','n','median_seconds','minimum_seconds','maximum_seconds','p95_seconds'])
        for stage,v in groups.items():writer.writerow([stage,v['n'],v['median'],v['minimum'],v['maximum'],v['p95']])
        text=output.getvalue();atomic_bytes(folder/'performance.csv',text.encode())
        def seconds(number):return f'{number:.3f}' if number is not None else '—'
        labels=dict(CPU_ASSEMBLY='Сборка',VERIFICATION='Проверка результата',PUBLICATION='Публикация',RECEIVER_SHA='Проверка на принимающей машине',FINAL_SHA='Финальная полная проверка')
        bars=''.join('<tr><td>'+html.escape(labels.get(s,s))+'</td><td>'+str(v['n'])+'</td><td>'+seconds(v['median'])+'</td><td>'+str(seconds(v['p95']) if v['p95'] is not None else '—: менее 20 наблюдений')+'</td></tr>' for s,v in groups.items())
        rate=f"{value['throughput_per_hour']:.1f} объёмов/ч" if value['throughput_per_hour'] is not None else 'ещё нет завершённых приёмок'
        checked=dict(NOT_RUN='не выполнялся',EXACT_NATIVE_RECEIPTS='исходные файлы проверены').get(correctness,correctness)
        atomic_bytes(folder/'performance.html',('<meta charset="utf-8"><style>body{font-size:12px}h3{font-size:15px}td,th{padding:3px 9px;text-align:left}</style><h3>Измерения этой сессии</h3><p>Контроль артефактов: '+html.escape(checked)+'. Скорость завершения приёмки: '+rate+'. Это не прогноз скорости всего проекта.</p><table><tr><th>Стадия</th><th>Наблюдений</th><th>Медиана, с</th><th>p95, с</th></tr>'+bars+'</table><p>Кэш ОС не сбрасывался. Полные измерения и условия: performance.json и performance.csv.</p>').encode())
        return value


def write_progress(root,context,*,report=None,computed=None,queued=None,running=None,errors=None):
    root=Path(root);context.validate(root);rows=context.rows
    if report is None:report=read_json(root/'report.json')
    require(report['plan_sha256']==context.plan_sha256,'XV_PROGRESS_BINDING','Отчёт другого плана.')
    pending_units=[]
    for p in (root/'pending').glob('*/prepared.json'):
        if not (p.parent/'accepted.json').exists():pending_units.append(read_json(p))
    accepted={r['key'] for r in report['rows'] if r.get('unit') is not None and r['state']!='PARTIAL_SOLUTION'}
    index=read_json(root/'return-index.json') if (root/'return-index.json').exists() else None
    from .xy_volume_execution_context import same_run
    if index:require(same_run(index['identity'],context.identity),'XV_PROGRESS_BINDING','Return index другого плана/source binding.')
    by_key={r['key']:r for r in report['rows']}
    verified={k for k,v in (index or {}).get('units',{}).items() if k in accepted and v['files'].get('unit.json')==by_key[k].get('unit_sha256')}
    complete_scenes=0
    from czi_route.core import TARGETS
    for scene in {r['scene_id'] for r in rows}:
        group=[r for r in rows if r['scene_id']==scene]
        if {r['target'] for r in group}==set(TARGETS) and all(r['key'] in verified for r in group):complete_scenes+=1
    journal=read_json(root/'publication-journal.json') if (root/'publication-journal.json').exists() else None
    now=time.time();intent=read_json(root/'control.json')['intent'];deadline=context.deadline()
    history_path=root/'return-cycles.json';history=read_json(history_path) if history_path.exists() else None
    if history:require(same_run(history['identity'],context.identity),'XV_PROGRESS_BINDING','История циклов другого плана/source.')
    samples=(history or {}).get('samples',[])
    if history is None or history['intent']!=intent:samples=[dict(at=now,count=len(verified))]
    elif samples and samples[-1]['count']!=len(verified):
        require(len(verified)>=samples[-1]['count'],'XV_PROGRESS_BINDING','Число проверенных объёмов уменьшилось.')
        if now>samples[-1]['at']:samples=[*samples,dict(at=now,count=len(verified))][-32:]
    atomic_json(history_path,dict(schema='compass.xy-volume-return-cycles/1',identity=context.identity,intent=intent,samples=samples))
    # One sample represents a completed publication/return interval. Unit
    # timestamps within the same burst are never treated as complete cycles.
    seconds_per_unit=[(b['at']-a['at'])/(b['count']-a['count']) for a,b in zip(samples,samples[1:]) if b['count']>a['count'] and b['at']>a['at']]
    barrier=(index or {}).get('final_barrier_seconds');remaining=max(0,len(rows)-len(verified));eta=None;reason='NEED_COMPLETE_RETURN_CYCLES'
    if len(seconds_per_unit)>=3 and barrier is not None:
        times=sorted(seconds_per_unit);eta=[remaining*times[len(times)//4]+barrier,remaining*times[min(len(times)-1,3*len(times)//4)]+barrier];reason=None
    elif seconds_per_unit:reason='WAIT_INDEPENDENT_FINAL_SHA_MEASUREMENT' if barrier is None else 'NEED_COMPLETE_RETURN_CYCLES'
    if remaining==0 and (index or {}).get('state')=='RETURN_VERIFIED':eta=[0,0];reason=None
    elif intent!='RUN':eta=None;reason='PAUSED_OR_CANCELLED'
    value=dict(schema='compass.xy-volume-progress/1',identity=context.identity,environment_kind=context.plan['environment_kind'],observed_at=now,observed_UTC=datetime.fromtimestamp(now,timezone.utc).isoformat(),deadline_utc=deadline,
               expected_units=len(rows),expected_stacks=len({r['scene_id'] for r in rows}),computed_units=computed,pending_units=len(pending_units),
               accepted_units=len(accepted),exported_units=len((index or {}).get('units',{})),verified_on_receiver=len(verified),complete_three_channel_stacks=complete_scenes,
               stages=dict(QUEUE=queued,ASSEMBLY=running,VERIFICATION=len(pending_units),PUBLICATION=0 if not journal or journal['state']=='COMMITTED' else len(journal['units']),RETURN=len(accepted-verified),FINAL_SHA=(index or {}).get('state','NOT_RUN')),
               pending_bytes=sum(v['bytes'] for v in pending_units),return_backlog=len(accepted-verified),report_generation=file_hash(root/'report-commit.json'),
               eta_seconds_range=eta,eta_reason=reason,eta_observed_at=samples[-1]['at'] if samples else None,eta_cycle_intervals=len(seconds_per_unit),eta_after_deadline=None if eta is None else now+eta[1]>deadline,
               receiver_label=(index or {}).get('receiver_label','принимающей машине'),analysis_payload=(index or {}).get('analysis_payload'),errors=errors or [],intent=intent,
               publication_state=journal['state'] if journal else 'IDLE',shutdown_gate='SEPARATE_STRICT_GATE_REQUIRED',progress_is_acceptance=False)
    atomic_json(root/'pipeline-progress.json',value);return value


def read_progress(path):
    v=read_json(path);require(v.get('schema')=='compass.xy-volume-progress/1' and v.get('progress_is_acceptance') is False,'XV_PROGRESS_SCHEMA','Неизвестный pipeline progress.')
    return v
