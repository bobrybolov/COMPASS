"""One monitor for unified training; expensive reads never run in Qt."""
from pathlib import Path
from PySide6.QtCore import Qt,QTimer,QSignalBlocker
from PySide6.QtWidgets import QHBoxLayout,QVBoxLayout,QHeaderView
from .qt_text import (QDialog,QLabel,QTableWidget,QTableWidgetItem,
                      QTabWidget,QPlainTextEdit,QFileDialog,QSpinBox,QMessageBox,QComboBox,QWidget)
from .ui_text import ui,diagnostic,join_text
from .branding import style_action
from .route_layout import fit_available
from .learning_ui import NAMES,STATES,STAGES,button,keep_dialog
from .adaptive_ui import Task
from . import learning_route_execution as X
from .learning_gui_support import PageRows,bounded_header,language_bar,label,reason,cell
from .learning_training_plot import TrainingPlot


def _table(headers):
    t=QTableWidget(0,len(headers));t.verticalHeader().hide()
    t.setHorizontalHeaderLabels(headers);t.setEditTriggers(QTableWidget.NoEditTriggers)
    t.setSelectionBehavior(QTableWidget.SelectRows)
    bounded_header(t,len(headers)-1)
    return t


def _row(table,i,values):
    for j,x in enumerate(values):
        item=cell(x)
        table.setItem(i,j,item)


def _size(value):
    return '—' if value is None else '{:.2f} GiB'.format(value/1024**3)


def _reason(error):
    details=getattr(error,'details',{})
    code=getattr(error,'code',None)
    if code not in ('LEARNING_DISK','LEARNING_MEMORY_WAIT') or 'required_bytes' not in details:
        return diagnostic(error)
    available=_size(details.get('available_bytes'))
    required=_size(details['required_bytes'])
    usage=(ui('Диск · доступно / требуется: {0} / {1}',available,required) if code=='LEARNING_DISK'
           else ui('RAM · доступно / минимум: {0} / {1}',available,required))
    return join_text(' · ',(label(details.get('location','LOCAL')),diagnostic(error),usage))


def _duration(seconds):
    return '—' if seconds is None else '{:02d}:{:02d}:{:02d}'.format(int(seconds)//3600,int(seconds)//60%60,int(seconds)%60)


def _profile(row):
    profile=row.get('profile') or {}
    if 'D_reference' in profile:
        d=profile['D_reference']
        if d['D_y_um'] is None:return ui('Размер недоступен · плотный маршрут')
        return 'Dᵧ {:.3f}, Dₓ {:.3f} µm'.format(d['D_y_um'],d['D_x_um'])
    inference=profile.get('inference',profile)
    if 'flow_threshold' in inference:
        return 'XY · flow={} · cellprob={} · niter={} · normalize={}'.format(inference['flow_threshold'],
                inference['cellprob_threshold'],inference['niter'],str(inference['normalize']).lower())
    return profile.get('kind','—')


class RouteRunDialog(QDialog):
    def __init__(self,experiment,op,parent=None):
        super().__init__(parent)
        self.experiment=Path(experiment);self.op=op;self.task=None;self.task_kind=None;self.pending_action=None;self.root=None;self.intent=None;self.plan=None
        self.verified_stamp=None;self.verification_failed=False
        self.python=None;self.view=None;self.last_error=None;self.speed_samples={};self.followups=[];self.close_pending=False
        from .experiment_metadata import Client
        self.reader=Client();reader=self.reader;self.destroyed.connect(lambda *_:reader.close());self._refresh_error=False
        self.setObjectName('routeRunDialog');self.setWindowTitle(ui('COMPASS · выполнение закреплённого обучения'))
        self.resize(1160,760);outer=QVBoxLayout(self);self.language_selector=language_bar(self,outer)
        self.heading=QLabel(op);self.heading.setWordWrap(True);outer.addWidget(self.heading)
        self.state=QLabel(ui('Чтение состояния…'));self.state.setObjectName('routeRunState');self.state.setWordWrap(True);outer.addWidget(self.state)
        self.clock=QLabel();outer.addWidget(self.clock);self.receive=QLabel();outer.addWidget(self.receive)
        self.tabs=QTabWidget();outer.addWidget(self.tabs,1)
        titles=[ui('Канал'),ui('Этап'),ui('Fold / веса'),ui('Эпоха / max'),ui('Обновления этапа'),
                'LR',ui('Сохр. / след.'),ui('План S/F'),ui('Факт S/F'),'ETA',ui('Исход')]
        tips=[titles[0],titles[1],ui('Fold / исходные веса'),ui('Эпоха / предел'),ui('Выполнено / этап'),
              'LR',ui('Последнее / следующее сохранение'),ui('План · поиск / финал'),
              ui('Факт · поиск / финал'),'ETA',ui('Исход / модель')]
        self.progress=_table(titles);self.progress.setObjectName('routeExecutionProgress')
        self.tabs.addTab(self.progress,ui('Ход обучения'))
        for col,width in enumerate((100,110,125,91,99,66,113,108,105,70,129)):
            self.progress.setColumnWidth(col,width)
            self.progress.horizontalHeaderItem(col).setToolTip(tips[col])
        self.stages=_table([ui('Этап'),ui('Состояние'),ui('Подтверждённая готовность')])
        self.tabs.addTab(self.stages,ui('Маршрут и готовность'))
        self.profiles=_table([ui('Канал'),ui('Профиль'),ui('Fit / validation TRAIN'),ui('Параметры'),
                              ui('Нормирование W / идентичность')]);self.profiles.setObjectName('routeExecutionProfiles')
        profiles_page=QWidget();profiles_layout=QVBoxLayout(profiles_page);profiles_layout.addWidget(self.profiles)
        self.profile_pager=PageRows(self.profiles,profiles_layout,key=lambda r:r[0],cells=self.profile_cells)
        self.tabs.addTab(profiles_page,ui('Калибровка'))
        plots=QWidget();plot_layout=QVBoxLayout(plots);filters=QHBoxLayout();plot_layout.addLayout(filters)
        self.plot_target=QComboBox();self.plot_candidate=QComboBox()
        filters.addWidget(QLabel(ui('Канал')));filters.addWidget(self.plot_target,1)
        filters.addWidget(QLabel(ui('Исходный вариант')));filters.addWidget(self.plot_candidate,1)
        self.plot=TrainingPlot();plot_layout.addWidget(self.plot,1)
        self.plot_events=_table([ui('Эпоха'),'AP50','AP75',ui('Пределы'),ui('Решение')]);plot_layout.addWidget(self.plot_events,1)
        self.tabs.addTab(plots,ui('Кривые TRAIN'))
        self.plot_target.currentIndexChanged.connect(self.change_curve)
        self.plot_candidate.currentIndexChanged.connect(self.draw_curve)
        jobs_page=QWidget();jobs_layout=QVBoxLayout(jobs_page)
        self.jobs=_table([ui('Операция'),ui('Канал'),ui('Задание'),ui('Состояние'),ui('Получено')]);jobs_layout.addWidget(self.jobs)
        self.job_pager=PageRows(self.jobs,jobs_layout,key=lambda pair:pair[0],cells=self.job_cells)
        self.tabs.addTab(jobs_page,ui('Очередь и получение'))
        self.details=QPlainTextEdit();self.details.setReadOnly(True);self.tabs.addTab(self.details,ui('Ресурсы и отчёт'))
        self.info=QLabel();self.info.setWordWrap(True);self.info.setTextInteractionFlags(Qt.TextSelectableByMouse);outer.addWidget(self.info)
        row=QHBoxLayout();outer.addLayout(row)
        self.runtime_button=button(ui('Среда Python…'),self.choose_python,row)
        self.prepare_button=button(ui('Проверить W, профиль и ресурсы'),self.prepare,row);self.prepare_button.setObjectName('routeExecutionPreflight')
        self.start_button=button(ui('Начать дообучение'),self.start,row);self.start_button.setObjectName('routeExecutionStart');style_action(self.start_button,primary=True)
        self.pause_button=button(ui('Приостановить'),lambda:self.action('PAUSE'),row);self.pause_button.setObjectName('routeExecutionPause')
        self.cancel_button=button(ui('Отменить запуск'),self.cancel,row);self.cancel_button.setObjectName('routeExecutionCancel')
        bottom=QHBoxLayout();outer.addLayout(bottom)
        self.extend=QSpinBox();self.extend.setRange(1,168);self.extend.setValue(1)
        bottom.addWidget(QLabel(ui('Явное продление, часов')));bottom.addWidget(self.extend)
        self.extend_button=button(ui('Продлить и продолжить'),lambda:self.start(extend=True),bottom)
        self.reconcile_button=button(ui('Сверить завершение'),self.reconcile,bottom);bottom.addStretch(1)
        self.reconcile_button.setToolTip(ui('Сверить план, калибровку, журнал эпох, отчёт и SHA-256 весов каждого канала.'))
        self.fixed_button=button(ui('Новый fixed100 с теми же TRAIN'),self.fixed,bottom)
        self.fixed_button.setObjectName('routeExecutionFixedFollowup');self.fixed_button.hide()
        self.close_button=button(ui('Закрыть'),self.reject,bottom)
        downstream=QHBoxLayout();outer.addLayout(downstream)
        self.results_button=button(ui('Модели, CHECK и применение…'),self.open_results,downstream)
        self.results_button.setObjectName('routeResults')
        self.catalog_button=button(ui('Открыть каталог полученных моделей…'),self.open_catalog,downstream)
        self.z_button=button(ui('Общая Z-калибровка…'),self.open_z,downstream)
        downstream.addStretch(1)
        self.timer=QTimer(self);self.timer.setInterval(500);self.timer.timeout.connect(self.refresh)
        fit_available(self,1160,760);self.enable()
        def load():
            from .server.qualification import code_identity
            root,intent,p=X._open(self.experiment,self.op)
            return root,intent,p,intent['source_hash']==code_identity()
        self.work(load,self.loaded)

    def busy(self):return self.task is not None or self.pending_action is not None or any(getattr(d,'busy',lambda:False)() for d in self.followups)

    def work(self,fn,accept=lambda _:None,failed=None,*,refresh=False):
        if self.task is not None:
            # A 1 Hz metadata poll must not eat a user's start/pause action.
            # Queue one explicit operation behind the in-flight read only.
            if not refresh and self.task_kind=='refresh' and self.pending_action is None:
                self.pending_action=(fn,accept,failed);self.enable()
            return
        if any(getattr(d,'busy',lambda:False)() for d in self.followups):return
        task=Task(fn,self);self.task=task;self.task_kind='refresh' if refresh else 'action';values=[];errors=[]
        task.done.connect(values.append);task.failed.connect(errors.append)
        if not refresh:self.last_error=None;self._refresh_error=False;self.info.setText(ui('Проверка и чтение данных…'))
        self.enable()
        def finish():
            self.task=None;self.task_kind=None;task.deleteLater()
            if errors:
                self.last_error=_reason(errors[0]);self._refresh_error=refresh;self.info.setText(self.last_error)
                if failed:failed()
                elif refresh and self.view and self.view.get('terminal'):self._unverified()
            elif values:
                if refresh and self._refresh_error:self.last_error=None;self._refresh_error=False
                try:accept(values[0])
                except Exception as e:self.last_error=diagnostic(e);self._refresh_error=refresh;self.info.setText(self.last_error)
            pending=self.pending_action;self.pending_action=None
            if self.close_pending and not pending:
                if self.busy():
                    self.close_pending=False;self.timer.start();self.enable()
                else:self.close()
            elif pending:self.work(*pending)
            else:self.enable()
        task.finished.connect(finish);task.start()

    def loaded(self,value):
        self.root,self.intent,self.plan,self.executor_current=value
        from .remote_contracts import digest
        self.route_binding=dict(plan_sha256=digest(self.plan),intent_id=self.intent['id'])
        environment=self.intent['request']['environment']
        self.heading.setText(label(environment)+' · '+label(self.intent['request']['model_engine'])+' · '+label(self.intent['route'])+' · '+label(self.intent['mode'])+' · '+self.intent['recipe_id']+' · '+self.op[:12])
        with QSignalBlocker(self.plot_target):
            for t in self.intent['targets']:self.plot_target.addItem(NAMES[t],t)
        self.timer.start();QTimer.singleShot(0,self.refresh)

    def refresh(self):
        if self.root is not None and not self.busy() and not self.close_pending:
            self.work(lambda:self.reader.request(self.experiment,route_operation=self.op,route_binding=self.route_binding)['view'],
                      self.show_view,refresh=True)

    def enable(self):
        v=self.view or {};terminal=v.get('terminal');state=v.get('state');active=bool(v.get('active'));unknown=bool(v.get('unknown'))
        operation_busy=(self.task is not None and self.task_kind!='refresh') or self.pending_action is not None or any(getattr(d,'busy',lambda:False)() for d in self.followups)
        ready=bool(v.get('preflight'));usable=bool(self.intent and not operation_busy and not unknown and not terminal)
        current=bool(self.plan and self.plan.get('route_execution_contract')==X.SCHEMA and getattr(self,'executor_current',False))
        usable=usable and current
        frozen=state=='FROZEN';cancelled=v.get('control',{}).get('intent')=='CANCEL'
        self.runtime_button.setEnabled(usable and not active and not v.get('admitted') and self.intent['request']['model_engine']=='FULL_CPSAM' and self.intent['execution_intent']['location']=='LOCAL')
        self.prepare_button.setEnabled(usable and not active and not cancelled and state not in ('WAIT_TERMINAL_RECONCILIATION','ARCHIVED_PLAN_ONLY'))
        self.start_button.setEnabled(usable and not active and ready and not cancelled and state not in ('WAIT_TERMINAL_RECONCILIATION','ARCHIVED_PLAN_ONLY') and (v.get('remaining_seconds') is None or v['remaining_seconds']>0))
        self.start_button.setText(ui('Запуск завершён') if terminal else label('RUNNING') if active else
                                  ui('Продолжить этот запуск') if v.get('admitted') else ui('Начать дообучение'))
        self.pause_button.setEnabled(usable and active and not cancelled)
        self.cancel_button.setEnabled(usable and state!='ARCHIVED_PLAN_ONLY')
        self.extend_button.setEnabled(usable and not active and bool(v.get('admitted')) and not cancelled and state!='WAIT_TERMINAL_RECONCILIATION')
        self.extend.setEnabled(self.extend_button.isEnabled())
        self.reconcile_button.setEnabled(not operation_busy and bool(terminal or usable and state=='WAIT_TERMINAL_RECONCILIATION'))
        retry=bool(terminal and self.intent['recipe_id'] in ('MULTI_N_2','LOCAL_XY_0_2') and
                   any(x['state']=='NO_INNER_GAIN' for x in terminal['targets'].values()))
        available=not operation_busy and not self.verification_failed and state!='WEIGHTS_MISSING_OR_CHANGED'
        self.fixed_button.setVisible(retry);self.fixed_button.setEnabled(retry and available)
        self.close_button.setEnabled(not operation_busy and not self.close_pending)
        ready_models=bool(terminal and any((x.get('terminal') or {}).get('state')=='FINAL_MODEL_READY' for x in v.get('rows',{}).values()))
        self.results_button.setEnabled(available and ready_models)
        self.catalog_button.setEnabled(available and ready_models and any((x.get('terminal') or {}).get('model_id') for x in v.get('rows',{}).values()))
        self.z_button.setEnabled(bool(self.intent and self.intent['route']=='XY' and not operation_busy))

    def choose_python(self):
        name,_=QFileDialog.getOpenFileName(self,ui('Выберите Python полной совместимой среды для продолжения.'))
        if name:
            self.python=name
            if self.view:self.show_view(dict(self.view,preflight=None))

    def prepare(self):
        # Do not keep a stale success on screen while the user is rechecking.
        if self.view and not self.view.get('admitted'):
            self.show_view(dict(self.view,preflight=None))
        self.work(lambda:X.preflight(self.experiment,self.op,python=self.python),lambda _:QTimer.singleShot(0,self.refresh),
                  lambda:QTimer.singleShot(0,self.refresh))

    def start(self,checked=False,*,extend=False):
        seconds=self.extend.value()*3600 if extend else None
        self.work(lambda:X.launch(self.experiment,self.op,python=self.python,extend_seconds=seconds),lambda _:QTimer.singleShot(0,self.refresh))

    def action(self,command):
        self.work(lambda:X.control(self.experiment,self.op,command),lambda _:QTimer.singleShot(0,self.refresh))

    def cancel(self):
        if QMessageBox.question(self,ui('Отменить запуск'),ui('Отменить только этот запуск? Сохранённые результаты и история останутся.'))==QMessageBox.Yes:
            self.action('CANCEL')

    def _unverified(self):
        self.verified_stamp=None
        self.verification_failed=True
        self.state.setText(ui('Целостность результата не подтверждена.'))
        self.receive.setText(ui('Повторите сверку после восстановления файлов.'))

    def reconcile(self):
        has_terminal=bool((self.view or {}).get('terminal'))
        def verify():
            if not has_terminal:X.reconcile(self.experiment,self.op)
            stamp=X.verify_for_monitor(self.experiment,self.op)
            view=self.reader.request(self.experiment,route_operation=self.op,route_binding=self.route_binding)['view']
            return stamp,view
        def confirmed(value):
            self.verified_stamp,view=value
            self.verification_failed=False
            self.show_view(view)
        self.work(verify,confirmed,self._unverified)

    def fixed(self):
        def opened(result):
            op=result['intent']['operation_id']
            d=keep_dialog(self.followups,RouteRunDialog(self.experiment,op,self))
            d.show();d.raise_()
        self.work(lambda:X.fixed_after_no_gain(self.experiment,self.op),opened)

    def show_view(self,v):
        if self.python and not v.get('admitted') and (v.get('preflight') or {}).get('python')!=self.python:
            v=dict(v,preflight=None)
        self.view=v;state=v['state'];intent=self.intent
        if self.verified_stamp and self.verified_stamp!=v.get('receipt_stamp'):
            self._unverified()
            self.last_error=ui('Файлы изменились после сверки. Повторите проверку результата.')
            self.info.setText(self.last_error)
        self.state.setText(ui('Целостность результата не подтверждена.') if self.verification_failed else label(state))
        if not getattr(self,'executor_current',False) and not v.get('terminal'):
            self.info.setText(ui('Для продолжения нужна исходная immutable-сборка. План и результаты остаются доступны.'))
        elif self.verified_stamp:
            self.info.setText(ui('Контрольные суммы полученного результата подтверждены.'))
        elif v.get('preflight_conflict') and not self.last_error:
            self.info.setText(ui('Отчёт другого плана.'))
        elif not self.last_error:
            self.info.setText(diagnostic(v['engine_state'].get('reason') or v['engine_state'].get('error') or ui('CHECK не используется при обучении.')))
        self.clock.setText(ui('Остаток лимита обучения: {0}',_duration(v['remaining_seconds'])))
        receive=v.get('receive')
        if receive and not v.get('terminal'):
            done_bytes=receive.get('received_bytes');total_bytes=receive.get('total_bytes');rate=receive.get('bytes_per_second')
            percent=100*done_bytes/total_bytes if isinstance(total_bytes,(int,float)) and total_bytes>0 and isinstance(done_bytes,(int,float)) else None
            self.receive.setText(ui('Получение: {0} / {1} · {2} · {3} MiB/s · ETA {4}',_size(done_bytes),_size(total_bytes),
                '{:.1f}%'.format(percent) if percent is not None else '—','{:.2f}'.format(rate/1024**2) if rate is not None else '—',_duration(receive.get('eta_seconds'))))
        else:
            total=len(intent['targets'])
            received=sum((r.get('terminal') or {}).get('state')=='FINAL_MODEL_READY' for r in v['rows'].values())
            if self.verification_failed or state=='WEIGHTS_MISSING_OR_CHANGED':
                self.receive.setText(ui('Повторите сверку после восстановления файлов.'))
            elif self.verified_stamp:
                self.receive.setText(ui('Подтверждённые модели: {0}/{1}',received,total))
            elif v.get('terminal'):
                self.receive.setText(ui('По квитанции получено моделей: {0}/{1}. Для проверки файлов нажмите «Сверить завершение».',received,total))
            else:
                computed=sum(r['progress'].get('stage')=='FINAL_MODEL_READY' for r in v['rows'].values())
                self.receive.setText(ui('Готово по журналам каналов: {0}/{1}. Общая сверка после завершения.',computed,total))
        self.progress.setRowCount(len(intent['targets']))
        for i,t in enumerate(intent['targets']):
            p=v['rows'][t]['progress'];term=v['rows'][t]['terminal'] or {};d=intent['dose'][t]
            actual=term.get('dose') or v['rows'][t]['committed_dose'] or {}
            stage=p.get('stage',p.get('phase'))
            count=p.get('update',p.get('completed'));total=p.get('total',p.get('total_updates'))
            committed=p.get('committed',p.get('committed_update'))
            if (term.get('state') in ('FINAL_MODEL_READY','NO_INNER_GAIN') or stage=='FINAL_MODEL_READY') and actual:
                count=total=committed=actual['search'] if term.get('state')=='NO_INNER_GAIN' else actual['final']
            key=(stage,p.get('fold'));old=self.speed_samples.get(t);eta=None
            if v['active'] and stage in ('INNER','FINAL') and count is not None and total is not None and p.get('at'):
                if old and old[0]==key and count>old[1] and p['at']>old[2]:eta=(total-count)*(p['at']-old[2])/(count-old[1])
                elif old and old[0]==key and count==old[1]:eta=old[3]
                self.speed_samples[t]=(key,count,p['at'],eta)
            evidence=v['rows'][t].get('evidence',{})
            saved=evidence.get('checkpoint_update',committed)
            n=p.get('updates_per_epoch',p.get('sections_per_epoch'))
            interval=evidence.get('checkpoint_interval_updates') or (10*n if type(n) is int and n>0 else None)
            training_stage=stage in ('FINAL','INNER','CHECKPOINT_SAVED','SAVE_GPU_CHECKPOINT','TRAIN_XY')
            next_save=min(total,(int(count)//interval+1)*interval) if interval and type(count) is int and type(total) is int and count<total and training_stage else None
            epochs=p.get('epochs') or (total/n if type(total) is int and type(n) is int and n else None)
            if term.get('state')=='FINAL_MODEL_READY':epochs=term.get('epochs')
            elif stage=='FINAL_MODEL_READY':epochs=p.get('epoch')
            epoch=p.get('epoch',term.get('epochs'))
            if training_stage and type(n) is int and n and type(count) is int:
                if epoch is None:epoch=count/n
                if p.get('fold') not in (None,'FINAL') and intent['mode']=='ADAPTIVE':epochs=d.get('epochs',100)
            ep=lambda x:'—' if x is None else '{:.3g}'.format(x)
            parent=intent['initializations'][t].get('model_id') or 'BASE'
            lr=p.get('lr')
            if lr is None:lr=evidence.get('checkpoint_LR')
            _row(self.progress,i,(NAMES[t],STAGES.get(stage,label(stage)),(p.get('fold') or '—')+' · '+parent[:12],
                ep(epoch)+' / '+ep(epochs),
                f'{count} / {total}' if count is not None and total is not None else None,
                '{:.4g}'.format(lr) if isinstance(lr,(int,float)) else None,
                str(saved if saved is not None else '—')+' / '+str(next_save if next_save is not None else '—'),
                f"{d['maximum_search_updates']} / {d['maximum_final_updates']}",
                f"{actual['search']} / {actual['final']}" if actual else None,_duration(eta),
                (label(term.get('state'))+' · '+((term.get('weights') or {}).get('sha256') or '')[:16]) if term else reason(p.get('stop_reason'))))
            if evidence.get('checkpoint_sha256'):self.progress.item(i,6).setToolTip(evidence['checkpoint_sha256'])
        pre=v.get('preflight')
        if not pre and getattr(self,'_preflight_id',None):
            self._preflight_id=None
            self.profile_pager.set([])
        if pre and getattr(self,'_preflight_id',None)!=pre['id']:
            self._preflight_id=pre['id'];rows=[];tooltips=[]
            for t,c in pre['profiles'].items():
                sources=c['sources'];norm=[s.get('normalization',{}).get('state') or s.get('normalization',{}).get('operator','—') for s in sources]
                norm_text=join_text(', ',(label(x) for x in sorted(set(norm)))) if norm else ui('Штатный профиль старого рецепта')
                for key,r in [('FINAL',c['final']),*c['folds'].items()]:
                    fit,validation=r.get('fit',[]),r.get('validation',[])
                    rows.append((NAMES[t],key,f"{len(fit)} / {len(validation)}",_profile(r),norm_text+' · '+r['profile_sha256'][:16]))
                    tooltips.append((f"fit: {', '.join(fit)}\nvalidation: {', '.join(validation)}",
                        '\n'.join(f'{k}: {v}' for k,v in (r.get('profile') or {}).items())))
                for s in sources:
                    n=s.get('normalization',{})
                    if 'P1' in n:
                        rows.append((NAMES[t],ui('Нормирование W'),(s.get('source_id') or s.get('source',''))[:12],
                                     f"P1={n['P1']:.6g} · P99.8={n['P99_8']:.6g}",str(n.get('source_z',[]))))
                        tooltips.append(((s.get('source_id') or s.get('source','')),str(n)))
            self.profile_pager.set([(i,r,tooltips[i]) for i,r in enumerate(rows)])
        lines=[]
        if pre:
            res=pre['resources']
            lines=[ui('W и GT проверены. Профили закреплены до первого обновления.'),
                ui('Диск · доступно / требуется: {0} / {1}',_size(res['local_free_bytes']),_size(res['local_required_bytes'])),
                ui('RAM · доступно / минимум: {0} / {1}',_size(res['available_RAM_bytes']),_size(res['minimum_RAM_bytes'])),
                ui('ETA градиента: неизвестно до измерения скорости.'),
                ui('Объёмная сборка Z: ')+label(res['Z_state']),ui('CHECK: отдельная редакция.'),
                ui('Внутренние inference · верхняя граница: ')+join_text(', ',(NAMES[t]+' '+str(n) for t,n in pre['maximum_validation_inferences'].items()))]
            if pre['server']:
                server=pre['server']
                lines.append(ui('Доступный диск сервера: ')+_size(server['available_disk_bytes']))
                lines.append(ui('RAM сервера: ')+_size(server.get('available_RAM_bytes')))
                for gpu in server.get('GPU',[]):
                    lines.append(ui('GPU {0} · доступно VRAM {1}',gpu.get('name',gpu.get('uuid','—')),_size(gpu.get('free_VRAM_bytes'))))
            lines.append(ui('Передача до запуска: {0}',_size(res.get('traffic_bytes'))))
            lines.append(ui('ETA проверки: {0}',_duration(res.get('validation_ETA_seconds'))))
        done=v.get('terminal')
        if done:
            lines.append(ui('Общий прошедший срок: {0}',_duration(done['elapsed_wall_seconds'])))
            for t,r in done['targets'].items():
                lines.append(NAMES[t]+' · '+label(r['state'])+' · '+str(r.get('model_id') or '—'))
                if r.get('weights'):lines.append('SHA-256: '+r['weights']['sha256'])
                if r.get('current_TRAIN') is not None:lines.append('  TRAIN '+str(len(r['current_TRAIN']))+' · '+ui('Повторно использованные TRAIN: ')+str(len(r['replay_TRAIN']))+' · '+ui('Исходные веса')+' '+str(r['initial_sha256'])[:16])
                if r.get('parent'):lines.append('  Parent: '+r['parent'])
        text=join_text('\n',lines)
        if text!=getattr(self,'_shown_details',None):
            self.details.setPlainText(text);self._shown_details=text
        self.draw_stages(v)
        jobs=list(sorted(v.get('remote',{}).items()))
        if jobs!=getattr(self,'_shown_jobs',None):
            self.job_pager.set(jobs);self._shown_jobs=jobs
        self.change_curve()
        self.enable()

    def profile_cells(self,record):
        _,values,tips=record
        items=[cell(v) for v in values]
        items[2].setToolTip(tips[0]);items[3].setToolTip(tips[1])
        return items

    def job_cells(self,pair):
        key,r=pair
        return (r.get('operation') or key,NAMES.get(r.get('target'),r.get('target','—')),
            r.get('id','—'),label(r.get('server_state')),ui('да') if r.get('received') else ui('нет'))

    def draw_stages(self,v):
        terminal=v.get('terminal')
        outcomes=[(r.get('terminal') or {}).get('state') for r in v['rows'].values()]
        ready=outcomes.count('FINAL_MODEL_READY')
        mode=self.intent['mode'];active=v.get('active')
        all_ready=ready==len(self.intent['targets'])
        no_gain=bool(terminal and all(x=='NO_INNER_GAIN' for x in outcomes))
        terminal_state=terminal['state'] if terminal else None
        search='NOT_APPLICABLE' if mode!='ADAPTIVE' else (
            'COMPLETE' if terminal and all(x in ('FINAL_MODEL_READY','NO_INNER_GAIN') for x in outcomes)
            else terminal_state if terminal else 'RUNNING' if any(r['progress'].get('stage') in ('INNER','TRAIN_SELECTION','TRAIN_VALIDATION') for r in v['rows'].values()) else 'PENDING')
        dose='NOT_APPLICABLE' if mode!='ADAPTIVE' else (
            'NO_INNER_GAIN' if no_gain else 'COMPLETE' if all_ready else 'PARTIAL' if ready else terminal_state if terminal else 'PENDING')
        final='COMPLETE' if all_ready else 'NOT_APPLICABLE' if no_gain else (
            'PARTIAL' if terminal and ready else terminal_state if terminal else 'RUNNING' if active and any(r['progress'].get('stage')=='FINAL' for r in v['rows'].values()) else 'PENDING')
        if not terminal and not active and v.get('state') in ('PAUSED','PAUSED_DISK','PAUSED_LIMIT'):
            in_final=any((r['progress'].get('fold')=='FINAL' or r['progress'].get('stage')=='FINAL'
                          or (r.get('committed_dose') or {}).get('final',0)>0) for r in v['rows'].values())
            if mode!='ADAPTIVE' or in_final:final=v['state']
            else:search=v['state']
        states=[
            (ui('Закреплённый план'),label('READY'),self.op[:12]),
            (ui('Калибровка TRAIN'),label('READY' if v.get('preflight') else 'WAIT_FIT_PROFILE'),''),
            (ui('Внутренние TRAIN-folds'),label(search),''),
            (ui('Выбор дозы'),label(dose),''),
            (ui('Финальное обучение'),label(final),''),
            (ui('Приём моделей'),label('COMPLETE' if all_ready else 'PARTIAL' if ready else 'NOT_APPLICABLE' if no_gain else 'WAIT_RETURN'),str(ready)+' / '+str(len(self.intent['targets']))),
            (ui('Общая Z-калибровка'),label('NOT_APPLICABLE' if self.intent['route']!='XY' else 'SEPARATE_GENERATION'),ui('Откройте общий комплект Z.') if self.intent['route']=='XY' else ''),
            ('CHECK',label('SEPARATE_GENERATION'),ui('Отчёт сохранён') if v.get('evaluation_head') else ui('Отдельная проверка после модели.')),
            (ui('Допуск и применение'),label('SEPARATE_GENERATION'),ui('Допуск отдельно по CHECK'))]
        if terminal:
            verification=ui('Контрольные суммы полученного результата подтверждены.') if self.verified_stamp else (
                ui('Целостность результата не подтверждена.') if self.verification_failed else ui('Сверить завершение'))
            states.insert(6,('SHA-256',label('COMPLETE' if self.verified_stamp else 'FAILED' if self.verification_failed else 'NOT_RUN'),verification))
        if states!=getattr(self,'_shown_stages',None):
            self.stages.setRowCount(len(states))
            for i,r in enumerate(states):_row(self.stages,i,r)
            self._shown_stages=states

    def change_curve(self,*_):
        if not self.view:return
        t=self.plot_target.currentData();data=self.view['rows'].get(t,{}).get('evidence',{}).get('curves',[])
        preferred=self.plot_candidate.currentData()
        choices=[r['candidate'] for r in data]
        if choices!=[self.plot_candidate.itemData(i) for i in range(self.plot_candidate.count())]:
            with QSignalBlocker(self.plot_candidate):
                self.plot_candidate.clear()
                for key in choices:self.plot_candidate.addItem(str(key),key)
                idx=self.plot_candidate.findData(preferred)
                self.plot_candidate.setCurrentIndex(max(0,idx))
        self.draw_curve()

    def draw_curve(self,*_):
        if not self.view:return
        data=self.view['rows'].get(self.plot_target.currentData(),{}).get('evidence',{}).get('curves',[])
        curve=next((r for r in data if r['candidate']==self.plot_candidate.currentData()),None)
        if curve==getattr(self,'_shown_curve',None):return
        self._shown_curve=curve;self.plot.set_curve(curve)
        events=(curve or {}).get('events',[])
        self.plot_events.setRowCount(len(events))
        for i,r in enumerate(events):_row(self.plot_events,i,(r['epoch'],r.get('AP50'),r.get('AP75'),
            ui('Пройдены') if r.get('admissible') is True else ui('Не пройдены') if r.get('admissible') is False else '—',reason(r.get('action'))))

    def open_z(self):
        from .learning_z_ui import CommonZDialog
        d=keep_dialog(self.followups,CommonZDialog(self.experiment,self,run_path=self.root if self.intent and self.intent['recipe_id']==X.R.MULTI else None))
        d.show()

    def open_catalog(self):
        from .learning_catalog_versions_ui import Catalog
        models=[r['model_id'] for r in (self.view or {}).get('terminal',{}).get('targets',{}).values() if r.get('model_id')]
        d=keep_dialog(self.followups,Catalog(self.experiment,self))
        if models:d.preferred_model=models[0]
        d.show()

    def open_results(self):
        if not self.root or not self.view:return
        if self.intent['recipe_id']==X.R.MULTI:
            from .learning_ui import RunDialog
            d=keep_dialog(self.followups,RunDialog(self.root,self,python=self.python))
            d.show()
        else:
            from .learning_legacy_results_ui import LegacyResults
            d=keep_dialog(self.followups,LegacyResults(self.experiment,self.root,self.intent,self.view['terminal'],self))
            d.show()

    def reject(self):
        if self.task_kind=='refresh' and self.pending_action is None:
            self.close_pending=True;self.timer.stop();self.enable();return
        if not self.busy():
            for d in list(self.followups):d.close()
            self.timer.stop();self.reader.close();super().reject()

    def closeEvent(self,event):
        if self.task_kind=='refresh' and self.pending_action is None:
            self.close_pending=True;self.timer.stop();event.ignore();return
        if self.busy():event.ignore()
        else:
            for d in list(self.followups):d.close()
            self.timer.stop();self.reader.close();super().closeEvent(event)
