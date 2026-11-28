"""One user action for a durable, TRAIN-only automatic assembly campaign."""

from .ui_text import ui, join_text, diagnostic
import json,threading,os
from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView
from .qt_text import text_value, QDialog, QFormLayout, QLabel, QPushButton, QCheckBox, QSpinBox, QComboBox, QTableWidget, QTableWidgetItem, QPlainTextEdit, QFileDialog, QTextBrowser
from .adaptive_ui import Task
from .core import TARGETS
from .remote_contracts import read_json,new_id
from . import xy_volume_auto as A,xy_volume_presentation as H,xy_volume_workflow as W

STAGES={'BASE_TRAIN':ui('Предсказания BASE двух TRAIN'),'COMPARE_TRAIN':ui('Сравнение G0/G1/uSegment3D на TRAIN'),'FROZEN':ui('Заморозка комплекта по каналам'),'CHECK':ui('Отчёт четырёх CHECK'),'CHECK_RAW':ui('XY A/B/C · BASE на native RAW'),'PROJECT':ui('Применение к датасету проекта'),'REPORT':ui('Итоговый отчёт')}
STATES={**H.STATE_NAMES,'READY':ui('Готово к запуску'),'COMPLETE':ui('Цикл завершён'),'PAUSED_LIMIT':ui('Пауза: исчерпан общий лимит'),'OUTCOME_UNKNOWN':ui('Связь потеряна: нужно сверить прежние задания'),'BLOCKED':ui('Нужны входы или исправление ошибки'),'RECEIVING_PAUSED':ui('Получение приостановлено')}

class AutoDialog(QDialog):
    def __init__(self,xy_run=None,parent=None,*,source=None,authority_bundle=None,provider=None,nn_provider=None,python=A.SIDECAR,server=False):
        super().__init__(parent);self.setWindowTitle(ui('COMPASS · Авто: TRAIN → весь проект'));self.resize(1360,940);self.xy_run=Path(xy_run) if xy_run else None;self.source=source;self.authority=authority_bundle;self.provider=provider;self.nn_provider=nn_provider;self.python=str(python);self.root=None;self.task=None;self.poll_task=None;self.view_task=None;self.value=None;self.pending_pause=threading.Event();self.pending_cancel=threading.Event()
        layout=QVBoxLayout(self);intro=QLabel(ui('Два TRAIN · BASE → лучший допустимый G0/G1/uSegment3D каждого канала → заморозка → CHECK → весь проект. Веса Cellpose не обучаются. CHECK не выбирает метод.'));intro.setWordWrap(True);layout.addWidget(intro)
        form=QFormLayout();layout.addLayout(form);self.xy_label=QLabel(str(self.xy_run) if self.xy_run else ui('Выберите готовые поканальные XY-модели'));self.xy_label.setWordWrap(True);form.addRow(ui('XY-модели'),self.xy_label);self.channels={};row=QHBoxLayout();initial=read_json(self.xy_run/'launch-plan.json')['targets'] if self.xy_run else []
        self.available_targets=initial;self.loaded_root=None
        for target in TARGETS:b=QCheckBox(H.TARGET_NAMES[target]);b.setChecked(target in initial);b.setEnabled(target in initial);row.addWidget(b);self.channels[target]=b
        form.addRow(ui('Каналы'),row);self.where=QComboBox();self.where.addItem(ui('На этом компьютере · CPU'),'LOCAL');self.where.addItem(ui('Выбранный сервер · CPU сборка / отдельный neural профиль'),'SERVER');self.where.model().item(1).setEnabled(bool(provider));self.where.setCurrentIndex(1 if server and provider else 0);form.addRow(ui('Выполнение'),self.where);self.minutes=QSpinBox();self.minutes.setRange(1,10080);self.minutes.setValue(120);self.minutes.setSuffix(ui(' мин на весь цикл'));form.addRow(ui('Общий лимит'),self.minutes)
        self.abc=QCheckBox(ui('Сравнить BASE на RAW и W с adaptive на W'))
        self.abc.setChecked(True);self.abc.setToolTip(ui('Только четыре CHECK. Метод сборки остаётся замороженным по TRAIN.'))
        form.addRow(ui('Контроль XY'),self.abc)
        row=QHBoxLayout();self.pick=QPushButton(ui('Открыть XY-модели…'));self.check=QPushButton(ui('Проверить готовность'));self.start=QPushButton(ui('Подобрать и обработать проект'));self.open=QPushButton(ui('Открыть сохранённый цикл…'))
        for b in (self.pick,self.check,self.start,self.open):row.addWidget(b)
        layout.addLayout(row);self.readiness=QPlainTextEdit();self.readiness.setReadOnly(True);self.readiness.setMaximumHeight(110);self.readiness.setPlaceholderText(ui('Перед запуском: оба TRAIN и 3D GT, final XY-модели, все три метода, среда uSegment3D, диск и ресурсы.'));layout.addWidget(self.readiness)
        self.state=QLabel(ui('Автоматический цикл не создан.'));self.state.setWordWrap(True);layout.addWidget(self.state);self.phase=QLabel(ui('Этап: —'));self.phase.setWordWrap(True);layout.addWidget(self.phase);self.receive=QLabel(ui('Получение: готовые объёмы принимаются параллельно вычислению.'));self.receive.setWordWrap(True);layout.addWidget(self.receive);self.error=QLabel();self.error.setWordWrap(True);self.error.setStyleSheet('color:#8c281d');layout.addWidget(self.error)
        self.winners=QTableWidget(0,4);self.winners.setHorizontalHeaderLabels([ui('Канал'),ui('Замороженный метод'),ui('Средний AP50 TRAIN'),ui('Решение')]);self.winners.setEditTriggers(QTableWidget.NoEditTriggers);self.winners.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);self.winners.horizontalHeader().setStretchLastSection(True);self.winners.setMaximumHeight(130);layout.addWidget(self.winners)
        self.methods=QTableWidget(0,6);self.methods.setHorizontalHeaderLabels([ui('Канал'),ui('Метод'),'TRAIN A · AP50 / AP75','TRAIN B · AP50 / AP75',ui('Средний AP50'),ui('Допуск / причина')]);self.methods.setEditTriggers(QTableWidget.NoEditTriggers);self.methods.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);self.methods.horizontalHeader().setStretchLastSection(True);layout.addWidget(self.methods,1)
        row=QHBoxLayout();self.pause=QPushButton(ui('Пауза'));self.resume=QPushButton(ui('Продолжить'));self.cancel=QPushButton(ui('Отменить'));self.rx=QPushButton(ui('Пауза получения'))
        for b in (self.pause,self.resume,self.cancel,self.rx):row.addWidget(b)
        layout.addLayout(row);row=QHBoxLayout();self.view_check=QPushButton(ui('CHECK · объекты и оценки'));self.view_project=QPushButton(ui('Проект · очередь и готовые объёмы'));self.report=QPushButton(ui('Итоговый отчёт'))
        for b in (self.view_check,self.view_project,self.report):row.addWidget(b)
        self.analysis=QPushButton(ui('Анализ полученного проекта →'));self.analysis.clicked.connect(lambda:self.guard(self.open_analysis));row.addWidget(self.analysis)
        layout.addLayout(row);self.note=QLabel(ui('Среднее двух TRAIN — результат подбора, а не независимая оценка. Комплект общий для BASE/fixed100/adaptive. Биологическое n=1; измеряется объём масок.'));self.note.setWordWrap(True);layout.addWidget(self.note)
        for b,fn in ((self.pick,self.choose_xy),(self.check,self.preflight),(self.start,self.start_run),(self.open,self.open_run),(self.pause,lambda:self.control('PAUSE')),(self.resume,self.resume_run),(self.cancel,lambda:self.control('CANCEL')),(self.rx,self.receive_control),(self.view_check,lambda:self.open_child('check')),(self.view_project,lambda:self.open_child('project')),(self.report,self.open_report)):
            b.setAutoDefault(False);b.clicked.connect(lambda checked=False,fn=fn:self.guard(fn))
        self.timer=QTimer(self);self.timer.timeout.connect(self.poll);self.timer.start(1000);self.refresh()
    def busy(self):return bool(self.task and self.task.isRunning())
    def fail(self,e):self.error.setText(diagnostic(e));self.error.setToolTip(getattr(e,'code',type(e).__name__));self.refresh()
    def guard(self,fn):
        try:return fn()
        except Exception as e:self.fail(e)
    def execute(self,fn,done):
        if self.busy():return
        self.error.clear();self.task=Task(fn,self);self.task.done.connect(lambda v:self.guard(lambda:done(v)));self.task.failed.connect(self.fail);self.task.finished.connect(self.refresh);self.task.start();self.refresh()
    def execution(self):
        provider=(self.provider() if callable(self.provider) else self.provider) if self.where.currentData()=='SERVER' else None
        nn=(self.nn_provider() if callable(self.nn_provider) else self.nn_provider) if provider else None
        return provider,nn
    def selected(self):return [t for t in TARGETS if self.channels[t].isChecked()]
    def choose_xy(self):
        p,_=QFileDialog.getOpenFileName(self,ui('model-collection.json готового XY-запуска'),'','JSON (*.json)')
        if not p:return
        self.xy_run=Path(p).parent;plan=read_json(self.xy_run/'launch-plan.json');self.xy_label.setText(str(self.xy_run));self.root=None;self.value=None;self.loaded_root=None
        self.available_targets=plan['targets']
        for t,b in self.channels.items():b.setChecked(t in plan['targets'])
        self.refresh()
    def preflight(self):
        if not self.xy_run:return
        provider,nn=self.execution();xy=self.xy_run;targets=self.selected();abc=self.abc.isChecked()
        self.execute(lambda:A.preflight(xy,targets,source=self.source,authority_bundle=self.authority,python=self.python,provider=provider,nn_provider=nn,check_abc=abc),self.show_ready)
    def show_ready(self,v):
        text=ui('Проект: ')+v['project_id']+' · '+(ui('SYN · инженерный') if v['environment_kind']=='SYNTHETIC' else 'REAL')+'\nTRAIN: '+join_text(', ', (v['TRAIN']))+ui('\nКаналы: ')+join_text(', ', (H.TARGET_NAMES[t] for t in v['targets']))+ui(' · G0 / G1 / uSegment3D\nКандидатов: до ')+str(v['candidate_limit'])+ui('; проект: ')+str(v['scene_count'])+ui(' сцен / ')+str(v['expected_project_units'])+ui(' объёмов\nДиск: предварительно ')+format(v['estimated_local_bytes']/1024**3,'.2f')+ui(' ГиБ; свободно ')+format(v['free_local_bytes']/1024**3,'.2f')+ui(' ГиБ. Общий лимит: ')+str(self.minutes.value())+ui(' мин.\nМодели: ')+join_text(', ', (H.TARGET_NAMES[t]+' · '+str(m['epochs'])+ui(' эпох · ')+m['checkpoint_sha256'][:12] for t,m in v['application']['models'].items()))
        abc=v.get('check_abc',{})
        if abc.get('state') in ('PLANNED','PARTIAL_RAW'):
            text+='\nXY A/B/C · '+str(abc['expected_RAW_units'])+ui(' BASE на RAW · четыре CHECK')
            if abc.get('missing_RAW'):text+=ui(' · требуют оригинала: ')+join_text(', ', (abc['missing_RAW']))
        elif abc.get('state')=='UNAVAILABLE':text+='\nXY A/B/C · '+abc['reason']
        self.readiness.setPlainText(text)
    def start_run(self):
        if not self.xy_run or self.busy():return
        provider,nn=self.execution();xy=self.xy_run;targets=self.selected();seconds=self.minutes.value()*60;abc=self.abc.isChecked();self.root=xy.parent/'xy_auto_runs'/new_id();root=self.root;self.pending_pause.clear();self.pending_cancel.clear();self.state.setText(ui('Проверка входов нового автоматического цикла…'))
        def start():
            A.create(root,xy,targets,source=self.source,authority_bundle=self.authority,python=self.python,provider=provider,nn_provider=nn,maximum_seconds=seconds,check_abc=abc)
            if self.pending_cancel.is_set():A.control(root,'CANCEL')
            elif self.pending_pause.is_set():A.control(root,'PAUSE')
            return A.run(root,provider=provider,nn_provider=nn)
        self.execute(start,lambda _:self.poll())
    def control(self,intent):
        if not self.root or not (self.root/'auto-plan-commit.json').exists():
            (self.pending_cancel if intent=='CANCEL' else self.pending_pause).set();return
        A.control(self.root,intent);self.state.setText(ui('Запрошена ')+(ui('отмена') if intent=='CANCEL' else ui('пауза'))+ui('; сохраняется текущий этап.'))
    def resume_run(self):
        if not self.root or self.busy():return
        root=self.root;p=A.plan(root);provider,nn=self.execution()
        if p['remote'] and provider is None:self.fail(Exception(ui('Для продолжения выберите исходный сервер.')));return
        require(A.remaining(root)>0,'XV_AUTO_LIMIT',ui('Общий лимит исчерпан; сохранённые результаты доступны для просмотра. Для нового запуска задайте новый лимит явно.'));A.control(root,'RUN');self.execute(lambda:A.run(root,provider=provider,nn_provider=nn),lambda _:self.poll())
    def receive_control(self):
        if not self.root:return
        path=self.root/'receive-control.json';value=read_json(path);value['intent']='RUN' if value['intent']=='PAUSE' else 'PAUSE';__import__('czi_route.core',fromlist=['atomic_json']).atomic_json(path,value);self.rx.setText(ui('Получать результаты') if value['intent']=='PAUSE' else ui('Пауза получения'))
        if value['intent']=='RUN' and not self.busy():self.resume_run()
    def open_run(self):
        path,_=QFileDialog.getOpenFileName(self,ui('auto-plan.json или auto-report.json сохранённого цикла'),'','JSON (*.json)')
        if path:self.root=Path(path).parent;self.value=None;self.poll()
    def poll(self):
        if not self.root or not (self.root/'auto-plan-commit.json').exists() or self.poll_task and self.poll_task.isRunning():return
        root=self.root;self.poll_task=Task(lambda:A.status(root),self)
        def show(value):
            if self.root==root:self.value=value;self.fill(value)
        self.poll_task.done.connect(lambda v:self.guard(lambda:show(v)));self.poll_task.failed.connect(self.fail);self.poll_task.start()
    def fill(self,v):
        s=v['state'];p=v['plan'];self.xy_label.setText(p['xy_run'])
        if self.loaded_root!=self.root:
            self.loaded_root=self.root;self.available_targets=p['targets']
            for t,b in self.channels.items():b.setChecked(t in p['targets'])
            self.where.setCurrentIndex(1 if p['remote'] else 0)
        self.show_ready(p['readiness']);self.state.setText(STATES.get(s['state'],s['state'])+ui(' · осталось ')+str(v['remaining_seconds']//60)+ui(' мин · ')+str(self.root));progress=v['progress'];self.phase.setText(ui('Этап: ')+STAGES.get(s['stage'],s['stage'])+' · '+str(progress.get('method',''))+' · '+str(progress.get('completed',progress.get('done','—')))+' / '+str(progress.get('total','—')))
        selected=v['selected'];self.winners.setRowCount(len(p['targets']))
        for i,t in enumerate(p['targets']):
            row=selected['selected'][t] if selected else None
            d=v.get('decisions',{}).get(t,{});reason=ui('Равенство AP50 (допуск 1e-8): приоритет G0 → G1 → uSegment3D') if d.get('reason')=='FIXED_METHOD_PRIORITY' else ui('Максимальное равновесное среднее AP50 двух TRAIN')
            for j,x in enumerate([H.TARGET_NAMES[t],row['method'] if row else '—',H.shown(row['mean_AP50']) if row else '—',ui('Лучший допустимый на TRAIN · заморожено. ')+reason if row else ui('Победитель ещё не заморожен')]):self.winners.setItem(i,j,QTableWidgetItem(x))
        self.methods.setRowCount(len(v['method_rows']))
        for i,row in enumerate(v['method_rows']):
            scores=row['scores'];cells=[H.TARGET_NAMES[row['target']],row['method'],*(H.shown(x['AP50'])+' / '+H.shown(x['AP75']) for x in scores)] if scores else [H.TARGET_NAMES[row['target']],row['method'],'—','—'];cells += [H.shown(row['mean_AP50']),(ui('Ограничения соблюдены на обоих TRAIN · ')+str(len(row['results']))+ui(' профилей') if row['state']=='ELIGIBLE' else ui('Не допущен: ')+str(row['reason']) if row['state']=='INELIGIBLE' else ui('Ожидает расчёта'))]
            for j,x in enumerate(cells):item=QTableWidgetItem(text_value(x));item.setToolTip(json.dumps(row['results'],ensure_ascii=False,indent=2));self.methods.setItem(i,j,item)
        messages=[]
        self.rx.setText(ui('Получать результаты') if v.get('receive_intent')=='PAUSE' else ui('Пауза получения'))
        for rx in v.get('transfers',[]):messages.append((ui('Подбор TRAIN') if rx['stage']=='selection' else ui('Предсказания CHECK'))+ui(': получено ')+str(rx.get('received_units','—'))+'/'+str(rx.get('expected_units','—'))+' · '+format(rx.get('verified_bytes',rx.get('received_bytes',0))/1024**2,'.1f')+ui(' МиБ'))
        for key,child in v['children'].items():
            state=child['state'];messages.append({'check':'CHECK W','check-raw':'CHECK RAW','project':'PROJECT'}[key]+': '+str(state.get('completed','—'))+'/'+str(state.get('expected','—')))
            rx=child['receive']
            if rx:messages.append(ui('получено ')+str(rx.get('received_units','—'))+'/'+str(rx.get('expected_units','—'))+' · '+format(rx.get('verified_bytes',rx.get('received_bytes',0))/1024**2,'.1f')+ui(' МиБ'))
        self.receive.setText(ui('Вычисление / получение: ')+join_text(' · ', (messages)) if messages else ui('Получение: готовые объёмы будут доступны по мере расчёта.'))
        self.error.setText(s.get('message',''))
        self.refresh()
    def refresh(self):
        busy=self.busy();writable=bool(self.root and self.root.exists() and os.access(self.root,os.W_OK) and (not (self.root/'control.json').exists() or os.access(self.root/'control.json',os.W_OK)));state=self.value['state']['state'] if self.value else None;pending=busy and self.root is not None and not (self.root/'auto-plan-commit.json').exists()
        expired=bool(self.value and self.value.get('remaining_seconds')==0 and state not in ('COMPLETE','CANCELLED'));self.resume.setText(ui('Продолжить · ещё ')+str(self.minutes.value())+ui(' мин') if expired else ui('Продолжить'))
        for t,b in self.channels.items():b.setEnabled(not busy and t in self.available_targets)
        for b in (self.pick,self.check,self.start,self.open):b.setEnabled(not busy and (b not in (self.check,self.start) or bool(self.xy_run)))
        self.abc.setEnabled(not busy)
        self.where.setEnabled(not busy);self.minutes.setEnabled(not busy);self.pause.setEnabled(busy and (writable or pending));self.cancel.setEnabled((busy or state in ('READY','PAUSED','PAUSED_LIMIT','BLOCKED','OUTCOME_UNKNOWN','PARTIAL','RESOURCE_WAIT')) and (writable or pending));self.resume.setEnabled(not busy and writable and state not in (None,'COMPLETE','CANCELLED') and bool(self.value and A.remaining(self.root)>0));self.rx.setEnabled(writable and bool(self.value and self.value['plan']['remote']))
        for key,b in [('check',self.view_check),('project',self.view_project)]:b.setEnabled(bool(self.root and (self.root/key/'report-commit.json').exists()))
        self.report.setEnabled(bool(self.root and (self.root/'auto-report-commit.json').exists()))
    def open_child(self,key):
        if not self.root or self.view_task and self.view_task.isRunning():return
        from .xy_volume_ui import VolumeDialog
        root=self.root/key;self.view_task=Task(lambda:W.read_report(root/'report.json'),self)
        def show(value):self.viewer=VolumeDialog(parent=self);self.viewer.managed_view();self.viewer.adopt_report(root,value);self.viewer.show()
        self.view_task.done.connect(lambda v:self.guard(lambda:show(v)));self.view_task.failed.connect(self.fail);self.view_task.start()
    def open_report(self):
        if not self.root or self.view_task and self.view_task.isRunning():return
        self.view_task=Task(lambda:A.read_report(self.root/'auto-report.json'),self)
        def show(value):
            dialog=QDialog(self);dialog.resize(1050,700);dialog.setWindowTitle(ui('Автоматическая сборка · проверенный итог'));layout=QVBoxLayout(dialog);text=QTextBrowser();body=ui('<h2>TRAIN → заморозка → проект</h2><p>Лучший допустимый на двух TRAIN; независимая оценка показана отдельно в CHECK. Веса моделей не подбирались по CHECK.</p>')+H.table([ui('Канал'),ui('Метод'),'TRAIN AP50'],[[H.TARGET_NAMES[t],r['method'],r['mean_AP50']] for t,r in value['selected'].items()])+H.table([ui('Этап'),ui('Готово'),ui('Ожидается'),ui('Оценено по GT')],[[k,value[k]['completed_units'],value[k]['expected_units'],value[k]['evaluated_units']] for k in ('check','project')]);text.setHtml(H.page(body+ui('<p>n=1. Объём масок не равен измеренному объёму ткани. Научная квалификация не присвоена.</p>')));layout.addWidget(text);dialog.show();self.report_dialog=dialog
        self.view_task.done.connect(lambda v:self.guard(lambda:show(v)));self.view_task.failed.connect(self.fail);self.view_task.start()
    def open_analysis(self):
        from .remote_contracts import require
        require(self.root and (self.root/'project/report.json').is_file(),'ANALYSIS_SOURCE',ui('Нужен полученный состав PROJECT; текущий серверный цикл не меняется.'))
        from .analysis_ui import show_analysis
        auto=self.root/'auto-report.json'
        return show_analysis(self,auto if (self.root/'auto-report-commit.json').is_file() else self.root/'project/report.json')

    def closeEvent(self,event):
        if any(t.isRunning() for t in self.findChildren(Task)):self.state.setText(ui('Нажмите «Пауза» и дождитесь сохранения/завершения чтения.'));event.ignore();return
        self.timer.stop();event.accept()
