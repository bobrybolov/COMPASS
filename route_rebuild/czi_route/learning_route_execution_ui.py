"""One monitor for unified training; expensive reads never run in Qt."""
from pathlib import Path
from PySide6.QtCore import Qt,QTimer
from PySide6.QtWidgets import QHBoxLayout,QVBoxLayout,QHeaderView
from .qt_text import (QDialog,QLabel,QTableWidget,QTableWidgetItem,
                      QTabWidget,QPlainTextEdit,QFileDialog,QSpinBox,QMessageBox)
from .ui_text import ui,diagnostic
from .branding import style_action
from .route_layout import fit_available
from .learning_ui import NAMES,STATES,STAGES,button,keep_dialog
from .adaptive_ui import Task
from . import learning_route_execution as X


def _table(headers):
    t=QTableWidget(0,len(headers));t.verticalHeader().hide()
    t.setHorizontalHeaderLabels(headers);t.setEditTriggers(QTableWidget.NoEditTriggers)
    t.setSelectionBehavior(QTableWidget.SelectRows)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    t.horizontalHeader().setSectionResizeMode(len(headers)-1,QHeaderView.Stretch)
    return t


def _row(table,i,values):
    for j,x in enumerate(values):
        item=QTableWidgetItem('—' if x is None else str(x));item.setToolTip(item.text())
        table.setItem(i,j,item)


def _size(value):
    return '—' if value is None else '{:.2f} GiB'.format(value/1024**3)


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
        self.python=None;self.view=None;self.last_error=None;self.speed_samples={};self.followups=[]
        self.setObjectName('routeRunDialog');self.setWindowTitle(ui('COMPASS · выполнение закреплённого обучения'))
        self.resize(1160,760);outer=QVBoxLayout(self);self.heading=QLabel(op);outer.addWidget(self.heading)
        self.state=QLabel(ui('Чтение состояния…'));self.state.setObjectName('routeRunState');self.state.setWordWrap(True);outer.addWidget(self.state)
        self.clock=QLabel();outer.addWidget(self.clock);self.receive=QLabel();outer.addWidget(self.receive)
        self.tabs=QTabWidget();outer.addWidget(self.tabs,1)
        self.progress=_table([ui('Канал'),ui('Этап'),ui('Выполнено / этап'),ui('Зафиксировано'),ui('План · поиск / финал'),
                              ui('Факт · поиск / финал'),'ETA',ui('Исход / модель')]);self.progress.setObjectName('routeExecutionProgress')
        self.tabs.addTab(self.progress,ui('Ход обучения'))
        self.profiles=_table([ui('Канал'),ui('Профиль'),ui('Fit / validation TRAIN'),ui('Параметры'),
                              ui('Нормирование W / идентичность')]);self.profiles.setObjectName('routeExecutionProfiles')
        self.tabs.addTab(self.profiles,ui('Калибровка'))
        self.details=QPlainTextEdit();self.details.setReadOnly(True);self.tabs.addTab(self.details,ui('Ресурсы и отчёт'))
        self.info=QLabel();self.info.setWordWrap(True);self.info.setTextInteractionFlags(Qt.TextSelectableByMouse);outer.addWidget(self.info)
        row=QHBoxLayout();outer.addLayout(row)
        self.runtime_button=button(ui('Среда Python…'),self.choose_python,row)
        self.prepare_button=button(ui('Проверить W, профиль и ресурсы'),self.prepare,row);self.prepare_button.setObjectName('routeExecutionPreflight')
        self.start_button=button(ui('Начать дообучение'),self.start,row);self.start_button.setObjectName('routeExecutionStart');style_action(self.start_button,primary=True)
        self.pause_button=button(ui('Пауза'),lambda:self.action('PAUSE'),row);self.pause_button.setObjectName('routeExecutionPause')
        self.cancel_button=button(ui('Отменить запуск'),self.cancel,row);self.cancel_button.setObjectName('routeExecutionCancel')
        bottom=QHBoxLayout();outer.addLayout(bottom)
        self.extend=QSpinBox();self.extend.setRange(1,168);self.extend.setValue(1)
        bottom.addWidget(QLabel(ui('Явное продление, часов')));bottom.addWidget(self.extend)
        self.extend_button=button(ui('Продлить и продолжить'),lambda:self.start(extend=True),bottom)
        self.reconcile_button=button(ui('Сверить завершение'),self.reconcile,bottom);bottom.addStretch(1)
        self.fixed_button=button(ui('Новый fixed100 с теми же TRAIN'),self.fixed,bottom)
        self.fixed_button.setObjectName('routeExecutionFixedFollowup');self.fixed_button.hide()
        self.close_button=button(ui('Закрыть'),self.reject,bottom)
        self.timer=QTimer(self);self.timer.setInterval(1000);self.timer.timeout.connect(self.refresh)
        fit_available(self,1160,760);self.enable()
        self.work(lambda:X._open(self.experiment,self.op),self.loaded)

    def busy(self):return self.task is not None or self.pending_action is not None or any(d.busy() for d in self.followups)

    def work(self,fn,accept=lambda _:None,*,refresh=False):
        if self.task is not None:
            # A 1 Hz metadata poll must not eat a user's start/pause action.
            # Queue one explicit operation behind the in-flight read only.
            if not refresh and self.task_kind=='refresh' and self.pending_action is None:
                self.pending_action=(fn,accept);self.enable()
            return
        if any(d.busy() for d in self.followups):return
        task=Task(fn,self);self.task=task;self.task_kind='refresh' if refresh else 'action';values=[];errors=[]
        task.done.connect(values.append);task.failed.connect(errors.append)
        if not refresh:self.last_error=None;self.info.setText(ui('Проверка и чтение данных…'))
        self.enable()
        def finish():
            self.task=None;self.task_kind=None;task.deleteLater()
            if errors:
                self.last_error=diagnostic(errors[0]);self.info.setText(self.last_error)
            elif values:
                try:accept(values[0])
                except Exception as e:self.last_error=diagnostic(e);self.info.setText(self.last_error)
            pending=self.pending_action;self.pending_action=None
            if pending:self.work(*pending)
            else:self.enable()
        task.finished.connect(finish);task.start()

    def loaded(self,value):
        self.root,self.intent,self.plan=value
        environment=self.intent['request']['environment']
        self.heading.setText(environment+' · '+self.intent['request']['model_engine']+' · '+self.intent['route']+' · '+self.intent['mode']+' · '+self.intent['recipe_id']+' · '+self.op[:12])
        self.timer.start();QTimer.singleShot(0,self.refresh)

    def refresh(self):
        if self.root is not None and not self.busy():
            self.work(lambda:X.snapshot(self.root,self.intent,self.plan),self.show_view,refresh=True)

    def enable(self):
        v=self.view or {};terminal=v.get('terminal');state=v.get('state');active=bool(v.get('active'));unknown=bool(v.get('unknown'))
        operation_busy=(self.task is not None and self.task_kind!='refresh') or self.pending_action is not None or any(d.busy() for d in self.followups)
        ready=bool(v.get('preflight'));usable=bool(self.intent and not operation_busy and not unknown and not terminal)
        current=bool(self.plan and self.plan.get('route_execution_contract')==X.SCHEMA)
        usable=usable and current
        frozen=state=='FROZEN';cancelled=v.get('control',{}).get('intent')=='CANCEL'
        self.runtime_button.setEnabled(usable and not active and not v.get('admitted') and self.intent['request']['model_engine']=='FULL_CPSAM' and self.intent['execution_intent']['location']=='LOCAL')
        self.prepare_button.setEnabled(usable and not active and not cancelled and state not in ('WAIT_TERMINAL_RECONCILIATION','ARCHIVED_PLAN_ONLY'))
        self.start_button.setEnabled(usable and not active and ready and not cancelled and state not in ('WAIT_TERMINAL_RECONCILIATION','ARCHIVED_PLAN_ONLY') and (v.get('remaining_seconds') is None or v['remaining_seconds']>0))
        self.start_button.setText(ui('Продолжить этот запуск') if v.get('admitted') else ui('Начать дообучение'))
        self.pause_button.setEnabled(usable and active and not cancelled)
        self.cancel_button.setEnabled(usable and state!='ARCHIVED_PLAN_ONLY')
        self.extend_button.setEnabled(usable and not active and bool(v.get('admitted')) and not cancelled and state!='WAIT_TERMINAL_RECONCILIATION')
        self.extend.setEnabled(self.extend_button.isEnabled())
        self.reconcile_button.setEnabled(not operation_busy and bool(terminal or usable and state=='WAIT_TERMINAL_RECONCILIATION'))
        retry=bool(terminal and self.intent['recipe_id'] in ('MULTI_N_2','LOCAL_XY_0_2') and
                   any(x['state']=='NO_INNER_GAIN' for x in terminal['targets'].values()))
        self.fixed_button.setVisible(retry);self.fixed_button.setEnabled(retry and not operation_busy)
        self.close_button.setEnabled(not self.busy())

    def choose_python(self):
        name,_=QFileDialog.getOpenFileName(self,ui('Выберите Python полной совместимой среды для продолжения.'))
        if name:
            self.python=name;self.view['preflight']=None;self.enable()

    def prepare(self):
        self.work(lambda:X.preflight(self.experiment,self.op,python=self.python),lambda _:QTimer.singleShot(0,self.refresh))

    def start(self,checked=False,*,extend=False):
        seconds=self.extend.value()*3600 if extend else None
        self.work(lambda:X.launch(self.experiment,self.op,python=self.python,extend_seconds=seconds),lambda _:QTimer.singleShot(0,self.refresh))

    def action(self,command):
        self.work(lambda:X.control(self.experiment,self.op,command),lambda _:QTimer.singleShot(0,self.refresh))

    def cancel(self):
        if QMessageBox.question(self,ui('Отменить запуск'),ui('Отменить только этот запуск? Сохранённые результаты и история останутся.'))==QMessageBox.Yes:
            self.action('CANCEL')

    def reconcile(self):
        fn=X.verify_receipt if (self.view or {}).get('terminal') else X.reconcile
        self.work(lambda:fn(self.experiment,self.op),lambda _:self.info.setText(ui('Контрольные суммы полученного результата подтверждены.')))

    def fixed(self):
        def opened(result):
            op=result['intent']['operation_id']
            d=keep_dialog(self.followups,RouteRunDialog(self.experiment,op,self))
            d.show();d.raise_()
        self.work(lambda:X.fixed_after_no_gain(self.experiment,self.op),opened)

    def show_view(self,v):
        self.view=v;state=v['state'];intent=self.intent
        other={'NO_INNER_GAIN':ui('Нет прироста по TRAIN'),'WAIT_TERMINAL_RECONCILIATION':ui('Расчёт закончен · сверить результат'),
               'OUTCOME_UNKNOWN':ui('Состояние сервиса неизвестно'),'WEIGHTS_MISSING_OR_CHANGED':ui('Веса отсутствуют или изменены')}
        self.state.setText(str(STATES.get(state,other.get(state,state))))
        if not self.last_error:
            self.info.setText(diagnostic(v['engine_state'].get('reason') or v['engine_state'].get('error') or ui('CHECK не используется при обучении.')))
        self.clock.setText(ui('Остаток общего лимита: {0}',_duration(v['remaining_seconds'])))
        receive=v.get('receive')
        self.receive.setText(ui('Получение: {0} / {1}',_size(receive.get('received_bytes')),_size(receive.get('total_bytes'))) if receive else '')
        self.progress.setRowCount(len(intent['targets']))
        for i,t in enumerate(intent['targets']):
            p=v['rows'][t]['progress'];term=v['rows'][t]['terminal'] or {};d=intent['dose'][t]
            actual=term.get('dose') or v['rows'][t]['committed_dose'] or {}
            stage=p.get('stage',p.get('phase'))
            count=p.get('update',p.get('completed'));total=p.get('total',p.get('total_updates'))
            committed=p.get('committed',p.get('committed_update'))
            if term.get('state') in ('FINAL_MODEL_READY','NO_INNER_GAIN') and actual:
                count=total=committed=actual['final'] if term['state']=='FINAL_MODEL_READY' else actual['search']
            key=(stage,p.get('fold'));old=self.speed_samples.get(t);eta=None
            if v['active'] and stage in ('INNER','FINAL') and count is not None and total is not None and p.get('at'):
                if old and old[0]==key and count>old[1] and p['at']>old[2]:eta=(total-count)*(p['at']-old[2])/(count-old[1])
                elif old and old[0]==key and count==old[1]:eta=old[3]
                self.speed_samples[t]=(key,count,p['at'],eta)
            _row(self.progress,i,(NAMES[t],STAGES.get(stage,stage),f'{count} / {total}' if count is not None else None,
                committed,f"{d['maximum_search_updates']} / {d['maximum_final_updates']}",
                f"{actual['search']} / {actual['final']}" if actual else None,
                _duration(eta),
                (term.get('state','')+' · '+((term.get('weights') or {}).get('sha256') or '')[:16]) if term else p.get('stop_reason')))
        pre=v.get('preflight')
        if pre and getattr(self,'_preflight_id',None)!=pre['id']:
            self._preflight_id=pre['id'];rows=[];tooltips=[]
            for t,c in pre['profiles'].items():
                sources=c['sources'];norm=[s.get('normalization',{}).get('state') or s.get('normalization',{}).get('operator','—') for s in sources]
                norm_text=', '.join(sorted(set(norm))) if norm else ui('Штатный профиль старого рецепта')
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
            self.profiles.setRowCount(len(rows))
            for i,r in enumerate(rows):
                _row(self.profiles,i,r)
                self.profiles.item(i,2).setToolTip(tooltips[i][0]);self.profiles.item(i,3).setToolTip(tooltips[i][1])
        lines=[]
        if pre:
            res=pre['resources']
            lines=[ui('W и GT проверены. Профили закреплены до первого обновления.'),
                ui('Диск · доступно / требуется: {0} / {1}',_size(res['local_free_bytes']),_size(res['local_required_bytes'])),
                ui('RAM · доступно / минимум: {0} / {1}',_size(res['available_RAM_bytes']),_size(res['minimum_RAM_bytes'])),
                ui('ETA градиента: неизвестно до измерения скорости.'),
                ui('Объёмная сборка Z: ')+res['Z_state'],ui('CHECK: отдельная редакция.'),
                ui('Внутренние inference · верхняя граница: ')+', '.join(f'{NAMES[t]} {n}' for t,n in pre['maximum_validation_inferences'].items())]
            if pre['server']:lines.append(ui('Доступный диск сервера: ')+_size(pre['server']['available_disk_bytes']))
        done=v.get('terminal')
        if done:
            lines.append(ui('Общий прошедший срок: {0}',_duration(done['elapsed_wall_seconds'])))
            for t,r in done['targets'].items():
                lines.append(str(NAMES[t])+' · '+r['state']+' · '+str(r.get('model_id') or '—'))
                if r.get('weights'):lines.append('SHA-256: '+r['weights']['sha256'])
                if r.get('current_TRAIN') is not None:lines.append('  TRAIN '+str(len(r['current_TRAIN']))+' · '+ui('Повторно использованные TRAIN: ')+str(len(r['replay_TRAIN']))+' · '+ui('Исходные веса')+' '+str(r['initial_sha256'])[:16])
                if r.get('parent'):lines.append('  Parent: '+r['parent'])
        text='\n'.join(lines)
        if self.details.toPlainText()!=text:self.details.setPlainText(text)
        self.enable()

    def reject(self):
        if not self.busy() and not any(d.busy() for d in self.followups):
            for d in list(self.followups):d.close()
            self.timer.stop();super().reject()

    def closeEvent(self,event):
        if self.busy() or any(d.busy() for d in self.followups):event.ignore()
        else:
            for d in list(self.followups):d.close()
            self.timer.stop();super().closeEvent(event)
