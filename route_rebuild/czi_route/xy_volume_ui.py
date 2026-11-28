"""Assembly step in the XY route; no JSON authoring and no automatic execution."""

from .ui_text import ui, join_text, diagnostic
import json,time,os
from pathlib import Path
from PySide6.QtCore import Qt,QTimer
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView, QScrollArea
from PySide6 import QtWidgets
from .qt_text import QDialog, QFormLayout, QLabel, QComboBox, QPushButton, QCheckBox, QLineEdit, QFileDialog, QTableWidget, QTableWidgetItem, QPlainTextEdit, QTextBrowser, QSpinBox, QTabWidget, QWidget
from .adaptive_ui import Task
from .core import TARGETS
from .remote_contracts import read_json,require,new_id
from . import xy_volume_profiles as P,xy_volume_workflow as W,xy_volume_route as route
from . import xy_volume_presentation as presentation
from .xy_volume_presentation import MODE_NAMES,TARGET_NAMES,STATE_NAMES
STAGE_NAMES={'VERIFY_INPUT':ui('Проверка входов'),'GRAPH_COMMITTED':ui('Граф сохранён'),'SOLVE':ui('Поиск связей'),'ALTERNATIVES':ui('Проверка неоднозначных связей'),'USEG':'uSegment3D','USEGMENT3D':'uSegment3D','USEG_RECONSTRUCTION':ui('uSegment3D · сборка объёма'),'CALIBRATE_TRAIN':ui('Кандидаты по двум TRAIN'),'MASKS_READY':ui('Объём сохранён'),'TRAIN_CANDIDATE':ui('Кандидаты профиля TRAIN'),'XY_INFERENCE':ui('Предсказание XY'),'SOLVE_COMPONENT':ui('Решение компоненты'),'CANONICAL_SOLVE':ui('Уточнение связей')}

class VolumeDialog(QDialog):
    def __init__(self,xy_run=None,parent=None,*,source=None,provider=None):
        super().__init__(parent);self.resize(1220,880);self.setWindowTitle(ui('COMPASS · Собрать 3D из XY'));self.xy_run=Path(xy_run) if xy_run else None;self.source=source;self.provider=provider;self.root=None;self.task=None;self.report_task=None;self.view_task=None;self.profiles={};self.viewer=None;self.report=None
        outer=QVBoxLayout(self);body=QWidget();scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setWidget(body);outer.addWidget(scroll);layout=QVBoxLayout(body);note=QLabel(ui('Ручное исследование сборки после XY. G0/G1 сохраняют footprints; uSegment3D создаёт новую 3D-партицию. CHECK не выбирает профиль. Для автоматического выбора и всего проекта откройте «Авто».'));note.setWordWrap(True);layout.addWidget(note);self.auto=QPushButton(ui('Авто · подобрать по двум TRAIN и обработать проект…'));self.auto.setAutoDefault(False);self.auto.clicked.connect(lambda:self.guard(self.open_auto));layout.addWidget(self.auto)
        form=QFormLayout();layout.addLayout(form);self.scope=QComboBox();self.scope.addItem(ui('Те же четыре CHECK'),'CHECK');self.scope.addItem(ui('Все сцены проекта · без GT'),'PROJECT');form.addRow(ui('Область'),self.scope)
        self.method=QComboBox()
        for k,v in P.METHODS.items():self.method.addItem(k+' · '+v,[k])
        self.method.addItem(ui('G0 / G1 / U0 · отдельные результаты'),['G0','G1','U0']);self.method.setCurrentIndex(1);form.addRow(ui('Способ сборки'),self.method)
        self.calibration_root=None;self.active_kind='ASSEMBLY';self.profile_pending=False;self.preparing=False;self.pending_intent='RUN'
        self.channels={};row=QHBoxLayout()
        initial_targets=read_json(self.xy_run/'launch-plan.json')['targets'] if self.xy_run and (self.xy_run/'launch-plan.json').is_file() else TARGETS
        for t in TARGETS:
            b=QCheckBox(TARGET_NAMES[t]);b.setChecked(t in initial_targets);b.setEnabled(t in initial_targets);self.channels[t]=b;row.addWidget(b)
        form.addRow(ui('Каналы'),row);self.where=QComboBox();self.where.addItem(ui('На этом компьютере · CPU'),'LOCAL');self.where.addItem(ui('Выбранный сервер · отдельная CPU-очередь'),'SERVER');form.addRow(ui('Выполнение'),self.where)
        self.minutes=QSpinBox();self.minutes.setRange(1,10080);self.minutes.setValue(120);self.minutes.setSuffix(ui(' мин'));form.addRow(ui('Лимит нового запуска'),self.minutes)
        self.server_profiles=QComboBox();form.addRow(ui('CPU-профиль сервера'),self.server_profiles)
        self.prediction_profiles=QComboBox();form.addRow(ui('Профиль недостающих XY'),self.prediction_profiles)
        if not provider:self.where.model().item(1).setEnabled(False)
        if provider:
            try:
                client,project,selected=provider() if callable(provider) else provider
                for profile in (client.snapshot or {}).get('profiles',[]):
                    if 'ASSEMBLE_XY_3D' in profile.get('operations',[]):self.server_profiles.addItem(profile.get('title',profile['id']),profile)
                    if 'PREDICT_XY_FOR_ASSEMBLY' in profile.get('operations',[]):self.prediction_profiles.addItem(profile.get('title',profile['id']),profile)
            except (TypeError,AttributeError):pass
        self.sidecar=QLineEdit(str(Path('/home/ivan/Projects/czi-route-rebuild-20261028/environments/useg-017-py312-v1/bin/python')));choose=QPushButton(ui('Выбрать…'));choose.clicked.connect(self.choose_sidecar);row=QHBoxLayout();row.addWidget(self.sidecar,1);row.addWidget(choose);form.addRow(ui('Среда uSegment3D'),row)
        self.xy_label=QLabel(str(self.xy_run) if self.xy_run else ui('Выберите готовый XY-результат'));self.xy_label.setWordWrap(True);form.addRow(ui('XY / модель'),self.xy_label)
        self.result_context=QLabel(ui('Объёмный результат не открыт. Форма выше задаёт новый запуск.'));self.result_context.setWordWrap(True);form.addRow(ui('Просмотр'),self.result_context)
        row=QHBoxLayout();self.pick=QPushButton(ui('Открыть XY-результат…'));self.preflight=QPushButton(ui('Проверить входы'));self.calibrate=QPushButton(ui('Подготовить профиль по двум TRAIN'));self.load=QPushButton(ui('Открыть готовые профили…'))
        for b in (self.pick,self.preflight,self.calibrate,self.load):row.addWidget(b)
        layout.addLayout(row);row=QHBoxLayout();self.start=QPushButton(ui('Собрать 3D'));self.pause=QPushButton(ui('Пауза'));self.resume=QPushButton(ui('Продолжить'));self.cancel=QPushButton(ui('Отменить'));self.open=QPushButton(ui('Открыть объёмный результат…'))
        for b in (self.start,self.pause,self.resume,self.cancel,self.open):row.addWidget(b)
        layout.addLayout(row);self.state=QLabel(ui('Очередь не создана.'));self.state.setWordWrap(True);layout.addWidget(self.state);self.feedback=QLabel();self.feedback.setWordWrap(True);self.feedback.setStyleSheet('color:#8c281d;background:#fff0eb;padding:6px');self.feedback.hide();layout.addWidget(self.feedback);self.action_error=False
        self.recover_profile=QPushButton(ui('Продолжить сохранённый подбор TRAIN-профиля…'));self.recover_profile.clicked.connect(lambda:self.guard(self.open_profile_run));layout.addWidget(self.recover_profile)
        self.compute=QLabel(ui('Вычисление: —'));self.receive=QLabel(ui('Получение: локальные результаты публикуются по готовности.'));layout.addWidget(self.compute);layout.addWidget(self.receive)
        self.pipeline_details=QPushButton(ui('Конвейер · приёмка и возврат…'));layout.addWidget(self.pipeline_details);self.pipeline_details.clicked.connect(lambda:self.guard(self.open_pipeline))
        filters=QHBoxLayout();self.find=QLineEdit();self.find.setClearButtonEnabled(True);self.find.setPlaceholderText(ui('Найти сцену, канал, модель или причину…'));self.visibility=QComboBox()
        for label,kind in [(ui('Все строки'),'ALL'),(ui('Готовые маски'),'READY'),(ui('Нужно внимание'),'ATTENTION'),(ui('Ожидают расчёта'),'WAITING')]:self.visibility.addItem(label,kind)
        self.filter_count=QLabel();filters.addWidget(self.find,1);filters.addWidget(self.visibility);filters.addWidget(self.filter_count);layout.addLayout(filters)
        self.table=QTableWidget(0,10);self.table.setHorizontalHeaderLabels([ui('Сцена'),ui('Канал'),ui('Модель'),ui('Метод'),ui('Состояние'),ui('Объекты 3D'),ui('Неопределённые связи'),'AP50','AP75',ui('Причина')]);self.table.setSelectionBehavior(QTableWidget.SelectRows);self.table.setSelectionMode(QTableWidget.SingleSelection);self.table.setEditTriggers(QTableWidget.NoEditTriggers);self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);self.table.horizontalHeader().setStretchLastSection(True);layout.addWidget(self.table,1)
        row=QHBoxLayout();self.view=QPushButton(ui('Объекты · XY / XZ / YZ'));self.gt=QPushButton(ui('Проверить на оригинальной 3D GT…'));self.show_report=QPushButton(ui('Отчёт и сравнения'));self.details=QPushButton(ui('Профиль и происхождение'));self.rx=QPushButton(ui('Пауза получения'))
        for b in (self.view,self.gt,self.show_report,self.details,self.rx):row.addWidget(b)
        layout.addLayout(row);self.reason=QPlainTextEdit();self.reason.setReadOnly(True);self.reason.setMaximumHeight(110);layout.addWidget(self.reason)
        self.compare=QPushButton(ui('Сопоставить с другим 3D XY-результатом · без пересчёта…'));self.measurements=QPushButton(ui('Измерения · экспорт…'));self.analysis=QPushButton(ui('Анализ →'));self.analysis.clicked.connect(lambda:self.guard(self.open_analysis));self.variants=QPushButton(ui('Выбрать варианты просмотра…'));row=QHBoxLayout();row.addWidget(self.compare,1);row.addWidget(self.variants);row.addWidget(self.measurements);row.addWidget(self.analysis);layout.addLayout(row)
        for button,fn in [(self.pick,self.choose_xy),(self.preflight,self.check_inputs),(self.calibrate,self.prepare_profiles),(self.load,self.load_profiles),(self.start,self.start_run),(self.pause,lambda:self.control('PAUSE')),(self.cancel,lambda:self.control('CANCEL')),(self.resume,self.resume_run),(self.open,self.open_result),(self.view,self.open_viewer),(self.gt,self.evaluate),(self.show_report,self.open_report),(self.details,self.profile_details),(self.rx,self.receive_control),(self.compare,self.compare_result),(self.measurements,self.export_measurements),(self.variants,self.choose_variants)]:button.clicked.connect(lambda checked=False,fn=fn:self.guard(fn))
        for button in self.findChildren(QtWidgets.QPushButton):button.setAutoDefault(False);button.setDefault(False)
        self.find.textChanged.connect(self.filter_rows);self.visibility.currentIndexChanged.connect(self.filter_rows);self.table.itemSelectionChanged.connect(self.selected_details);self.table.cellDoubleClicked.connect(lambda *_:self.guard(self.open_viewer));self.timer=QTimer(self);self.timer.timeout.connect(lambda:self.guard(self.refresh));self.timer.start(800);self.refresh()
        self.new_form=form;self.intro=note
        from .route_layout import fit_available,guard_form_wheels
        fit_available(self,1220,880);guard_form_wheels(self)
    def managed_view(self):
        self.managed_by_auto=True;self.auto.hide();self.intro.setText(ui('Результаты автоматического цикла. Для каждого канала применяется один замороженный метод. Управление расчётом и получением — в окне автоматического цикла.'))
        def hide(item):
            if item.widget():item.widget().hide()
            elif item.layout():
                for j in range(item.layout().count()):hide(item.layout().itemAt(j))
        for i in range(self.new_form.count()):
            item=self.new_form.itemAt(i)
            if item.widget() is self.result_context:continue
            hide(item)
        for b in (self.pick,self.preflight,self.calibrate,self.load,self.start,self.pause,self.resume,self.cancel,self.open,self.recover_profile):b.hide()
    def busy(self):return bool(self.task and self.task.isRunning())
    def view_busy(self):return bool(self.view_task and self.view_task.isRunning())
    def fail(self,error):
        self.action_error=True;code=getattr(error,'code',type(error).__name__);self.feedback.setText(ui('Действие не выполнено: ')+(presentation.reason(code) if code in presentation.REASONS else diagnostic(error)));self.feedback.setToolTip(code+'\n'+diagnostic(error));self.feedback.show();self.reason.setPlainText(code+'\n'+diagnostic(error))
    def clear_feedback(self):
        self.feedback.hide()
        if self.action_error:self.reason.clear()
        self.action_error=False
    def guard(self,fn):
        try:return fn()
        except Exception as error:self.fail(error)
    def execute(self,fn,done):
        require(not self.busy(),'XV_BUSY',ui('Текущая операция ещё работает.'));self.task=Task(fn,self)
        def accepted(v):self.clear_feedback();self.guard(lambda:done(v));QTimer.singleShot(0,lambda:self.guard(self.refresh))
        def failed(e):self.preparing=False;self.fail(e);QTimer.singleShot(0,lambda:self.guard(self.refresh))
        self.task.done.connect(accepted);self.task.failed.connect(failed);self.task.start();self.start.setEnabled(False)
    def execute_view(self,fn,done):
        """Completed immutable units remain readable while compute/RX continue."""
        if self.view_busy():return
        self.view_task=Task(fn,self)
        self.view_task.done.connect(lambda value:(self.clear_feedback(),self.guard(lambda:done(value))))
        self.view_task.failed.connect(self.fail)
        self.view_task.start()
    def choose_sidecar(self):
        p,_=QFileDialog.getOpenFileName(self,ui('Python отдельной среды uSegment3D'),self.sidecar.text())
        if p:self.sidecar.setText(p)
    def open_auto(self):
        from .xy_volume_auto_ui import AutoDialog
        def cpu():return self.selected_provider()
        def nn():
            provider=cpu();profile=self.prediction_profiles.currentData();return (provider[0],provider[1],profile) if profile else None
        self.auto_dialog=AutoDialog(self.xy_run,self,source=self.source,authority_bundle=self.authority_bundle(),provider=cpu if self.provider else None,nn_provider=nn,python=self.sidecar.text(),server=self.where.currentData()=='SERVER');self.auto_dialog.show()
    def choose_xy(self):
        p,_=QFileDialog.getOpenFileName(self,ui('Откройте check-report.json готового XY-маршрута'),'','JSON (*.json)')
        if p:
            root=Path(p).parent
            def show(plan):
                self.xy_run=root;self.xy_label.setText(str(root));selected=plan['targets']
                for t,b in self.channels.items():b.setEnabled(t in selected);b.setChecked(t in selected)
                QTimer.singleShot(0,lambda:self.guard(self.check_inputs))
            self.execute(lambda:read_json(root/'launch-plan.json'),show)
    def selected_targets(self):return [t for t,b in self.channels.items() if b.isChecked()]
    def selected_provider(self):
        require(self.provider,'XV_REMOTE_REQUIRED',ui('Откройте эту форму из вкладки подключённого сервера.'))
        client,project,profile=self.provider() if callable(self.provider) else self.provider
        profile=self.server_profiles.currentData() or profile;return client,project,profile
    def authority_bundle(self):
        if not self.source:return None
        from .xy_ui import current_bundle
        return current_bundle(self.source)
    def check_inputs(self):
        if not self.xy_run:return
        methods=self.method.currentData();python=self.sidecar.text();root=self.xy_run;provider=self.selected_provider() if self.where.currentData()=='SERVER' else None;targets=self.selected_targets();require(targets,'XV_SCOPE',ui('Выберите хотя бы один канал.'));pr=dict(self.profiles);authority=self.authority_bundle();scope=self.scope.currentData();source=self.source
        def probe():
            from .xy_check import read_report
            r=read_report(root/'check-report.json');plan=read_json(root/'launch-plan.json');result=dict(XY=f"{r['completed_units']}/{r['expected_units']}",core_context=ui('Сохранённые core; observed context достраивается отдельно'),environment=plan['environment_kind'],methods=methods,channels=targets,blockers=[])
            if scope=='PROJECT':
                require(source,'XV_PROJECT_REQUIRED',ui('Откройте проект для полной матрицы сцен.'))
                from .xy_models import validate_collection
                models=validate_collection(root/'model-collection.json',project_id=source['snapshot']['project_id'],environment='REAL')
                for target in targets:
                    if target not in models['models']:result['blockers'].append(TARGET_NAMES[target]+ui(': нет принятой XY-модели'))
                result['roster']=str(sum(r['kind']=='scene' for r in source['snapshot']['records']))+ui(' сцен × ')+str(len(targets))+ui(' каналов × ')+str(len(methods))+ui(' методов')
            if plan['environment_kind']=='REAL':
                from .xy_volume_check import profile_current
                for target in targets:
                    for method in methods:
                        profile=pr.get((target,method))
                        if not profile:result['blockers'].append(TARGET_NAMES[target]+' / '+method+ui(': нужен профиль двух TRAIN'));continue
                        try:
                            profile_current(profile,authority)
                            require(profile['environment_kind']=='REAL' and profile['calibration']['project_id']==plan['project_id'] and profile['calibration']['target']==target,'BLOCKED_ASSEMBLY_PROFILE',ui('Профиль другого проекта/канала или SYN данных.'))
                        except Exception as error:result['blockers'].append(TARGET_NAMES[target]+' / '+method+': '+str(error))
            if 'U0' in methods:
                if provider:
                    require(set(methods)<=set(provider[2].get('assembly_methods',[])),'XV_REMOTE_CAPABILITY',ui('У сервера нет готовности выбранных методов.'));result['uSegment3D']=ui('Сервер · ')+provider[2]['id']
                else:
                    from .xy_volume_useg import verify_environment
                    result['uSegment3D']=verify_environment(python)
            if plan['environment_kind']=='REAL':result['profile']=ui('Готов') if self.profiles else ui('BLOCKED_ASSEMBLY_PROFILE: сначала два TRAIN');result['GT']=ui('Объёмная GT проверяется отдельным загрузчиком; при неподтверждённых ID — GT_3D_ID_SCOPE_UNCONFIRMED')
            return result
        def show(v):
            text='XY: '+v['XY']+' · '+(ui('синтетические данные') if v['environment']=='SYNTHETIC' else ui('реальные данные'))+ui('\nМетоды: ')+join_text(', ', (v['methods']))+' · '+join_text(', ', (TARGET_NAMES[t] for t in v['channels']))+ui('\nСохранён приобретённый core; дополнительный контекст вычисляется отдельно.')
            if v['environment']=='REAL':text+='\n'+(ui('Профили TRAIN загружены; свежесть проверяется перед запуском.') if self.profiles else ui('Сначала подготовьте профиль по двум TRAIN.'))
            if 'U0' in v['methods']:text+=ui('\nuSegment3D: отдельная закреплённая CPU-среда проверена.')
            if v.get('roster'):text+=ui('\nПолная матрица: ')+v['roster']
            text+='\n'+(ui('Нужны входы:\n')+join_text('\n', (v['blockers'])) if v['blockers'] else ui('Выбранные входы готовы. Лимит нового запуска: ')+str(self.minutes.value())+ui(' мин.'))
            self.reason.setPlainText(text)
        self.execute(probe,show)
    def prepare_profiles(self):
        if not self.xy_run or self.busy():return
        require(self.selected_targets(),'XV_SCOPE',ui('Выберите хотя бы один канал.'))
        root=self.xy_run;dest=root.parent/'xy_volume_profiles'/new_id();dest.mkdir(parents=True,exist_ok=False)
        from .core import atomic_json
        configuration=dict(xy_run=str(root),methods=list(self.method.currentData()),targets=self.selected_targets(),python=self.sidecar.text(),authority_bundle=self.authority_bundle(),execution=self.where.currentData())
        atomic_json(dest/'request.json',configuration);atomic_json(dest/'control.json',dict(intent='RUN'));self.calibration_root=dest;self.active_kind='CALIBRATION';self.profile_pending=True;self.resume_profiles()
    def open_profile_run(self):
        if self.busy():return
        path,_=QFileDialog.getOpenFileName(self,ui('request.json сохранённого TRAIN-подбора'),'','JSON (*.json)')
        if path:self.calibration_root=Path(path).parent;self.active_kind='CALIBRATION';self.profile_pending=True;self.resume_profiles()
    def resume_profiles(self):
        from .core import atomic_json,file_hash
        from .server.qualification import code_identity
        root=self.calibration_root;cfg=read_json(root/'request.json');old=read_json(root/'control.json')['intent'];require(old!='CANCEL','XV_CANCELLED',ui('Отменённый подбор не возобновляется.'))
        provider=self.selected_provider() if cfg['execution']=='SERVER' else None
        nn=(provider[0],provider[1],self.prediction_profiles.currentData()) if provider and self.prediction_profiles.currentData() else None
        binding=dict(request_sha256=file_hash(root/'request.json'),xy_plan_sha256=file_hash(Path(cfg['xy_run'])/'launch-plan.json'),source_hash=code_identity(),server_id=provider[0].expected_server if provider else None,workspace_id=provider[0].expected_workspace if provider else None,project_id=provider[1]['id'] if provider else None,profile_id=provider[2]['id'] if provider else None,nn_profile_id=nn[2]['id'] if nn else None)
        bp=root/'execution-binding.json'
        if bp.exists():require(read_json(bp)==binding,'XV_CALIBRATION_CHANGED',ui('Изменились исходные версия/сервер/профиль; intent не изменён.'))
        else:atomic_json(bp,binding)
        atomic_json(root/'control.json',dict(intent='RUN'));start=time.monotonic()
        def boundary():
            intent=read_json(root/'control.json')['intent']
            if intent!='RUN':raise W.Held('PAUSED' if intent=='PAUSE' else 'CANCELLED')
            if time.monotonic()-start>7200:atomic_json(root/'control.json',dict(intent='PAUSE'));raise W.Held('PAUSED_LIMIT')
        def progress(**v):atomic_json(root/'progress.json',v)
        def execute():
            if provider:
                from .xy_volume_calibration_remote import run
                return run(provider,nn,cfg['xy_run'],root,cfg['methods'],authority_bundle=cfg['authority_bundle'],targets=cfg['targets'],boundary=boundary,progress=progress)
            return route.calibrate_project(cfg['xy_run'],root,cfg['methods'],python=cfg['python'],authority_bundle=cfg['authority_bundle'],selected=cfg['targets'],boundary=boundary,progress=progress)
        def complete(v):self.profiles.update(v);self.profile_pending=False;self.active_kind='ASSEMBLY';self.state.setText(ui('Профили TRAIN закреплены. CHECK не участвовал.'))
        self.execute(execute,complete)
    def load_profiles(self):
        folder=QFileDialog.getExistingDirectory(self,ui('Папка готовых TRAIN профилей'))
        if folder:self.execute(lambda:route.load_profiles(folder),lambda v:(self.profiles.update(v),self.state.setText(ui('Проверены профили: ')+str(len(v)))))
    def start_run(self):
        if self.busy() or not self.xy_run:return
        require(self.selected_targets(),'XV_SCOPE',ui('Выберите хотя бы один канал.'))
        self.active_kind='ASSEMBLY';self.preparing=True;self.pending_intent='RUN'
        self.clear_feedback();self.root=None;self.report=None;self.table.setRowCount(0);self.state.setText(ui('Подготовка новой очереди: проверка входов и сохранение плана.'));self.result_context.setText(ui('Новая очередь готовится. Сохранённые результаты будут доступны по мере расчёта.'));self.compute.setText(ui('Вычисление: подготовка входов'));self.filter_count.setText(ui('Нет строк'))
        methods=list(self.method.currentData());selected=self.selected_targets();source=self.xy_run;pr=dict(self.profiles);scope=self.scope.currentData();target=source.parent/'xy_volume_runs'/new_id();target.parent.mkdir(parents=True,exist_ok=True);where=self.where.currentData()
        authority=self.authority_bundle();maximum_seconds=self.minutes.value()*60
        def prepare():
            if scope=='CHECK':root=route.prepare_check(source,target,methods,profiles=pr,targets=selected,authority_bundle=authority,maximum_seconds=maximum_seconds)
            else:
                require(self.source,'XV_PROJECT_REQUIRED',ui('Откройте текущий проект для полной scene×channel матрицы.'))
                from .xy_volume_project import prepare_project
                root=prepare_project(self.source,source,target,methods,selected,pr,authority_bundle=authority,maximum_seconds=maximum_seconds)
            __import__('czi_route.core',fromlist=['atomic_json']).atomic_json(root/'execution-mode.json',dict(mode=where));return root
        def launch(root):
            self.preparing=False;self.root=Path(root)
            if self.pending_intent=='RUN':QTimer.singleShot(50,self.resume_run)
            else:W.control(self.root,self.pending_intent);self.refresh()
        self.execute(prepare,launch)
    def resume_run(self):
        if self.active_kind=='CALIBRATION' and self.profile_pending and self.calibration_root and not self.busy():self.resume_profiles();return
        if not self.root or self.busy():return
        root=self.root;python=self.sidecar.text()
        saved=root/'execution-mode.json';mode=read_json(saved)['mode'] if saved.exists() else 'SERVER' if (root/'remote-submit.json').exists() or (root/'pipeline.json').exists() else self.where.currentData()
        p=W.plan(root)
        fast=p['scope']=='PROJECT' and all('WAIT_XY_PREDICTION' not in r['blockers'] and not r.get('GT') for r in p['units'])
        if mode=='SERVER':
            from .xy_volume_remote import resume
            provider=self.selected_provider()
            if fast:
                from .xy_volume_coordinator import run_ready
                from .xy_volume_remote import binding
                binding(provider,root);W.control(root,'RUN');self.execute(lambda:run_ready(provider,root),lambda v:self.refresh());return
            if (root/'prediction-roster.json').exists():
                require(self.prediction_profiles.currentData(),'XV_PREDICTION_NOT_QUALIFIED',ui('На сервере нет отдельного профиля GT-free XY inference.'))
                nn=(provider[0],provider[1],self.prediction_profiles.currentData())
                from .xy_volume_pipeline import run
                from .xy_volume_remote import binding
                binding(provider,root);W.control(root,'RUN');self.execute(lambda:run(provider,nn,root),lambda v:self.refresh());return
            self.execute(lambda:resume(provider,root),lambda v:self.refresh());return
        W.control(root,'RUN')
        if p['scope']=='PROJECT':
            from .xy_volume_local_pipeline import run
            self.execute(lambda:run(root,python=python),lambda v:self.refresh())
        else:self.execute(lambda:W.run(root,python=python),lambda v:self.refresh())
    def open_pipeline(self):
        require(self.root,'XV_RESULT',ui('Сначала создайте или откройте сборочный запуск.'))
        from .xy_volume_progress_ui import PipelineDialog
        dialog=PipelineDialog(self.root,self,busy=self.busy());self.pipeline_dialog=dialog;dialog.show()
    def control(self,intent):
        if self.preparing:self.pending_intent=intent;self.state.setText(ui('Подготовка: запрошено ')+intent);return
        if self.active_kind=='CALIBRATION' and self.calibration_root:
            from .core import atomic_json
            atomic_json(self.calibration_root/'control.json',dict(intent=intent));self.state.setText(ui('Профиль: запрошено ')+intent);return
        if not self.root:return
        W.control(self.root,intent);self.state.setText(ui('Запрошена пауза; завершается текущий сохраняемый этап.') if intent=='PAUSE' else ui('Запрошена отмена.'))
        # The remote watcher forwards the durable intent to its original binding.
    def receive_control(self):
        if not self.root:return
        p=self.root/'receive-control.json';v=read_json(p);v['intent']='RUN' if v['intent']=='PAUSE' else 'PAUSE';__import__('czi_route.core',fromlist=['atomic_json']).atomic_json(p,v);self.rx.setText(ui('Получать результаты') if v['intent']=='PAUSE' else ui('Пауза получения'))
        if v['intent']=='RUN' and not self.busy() and read_json(self.root/'state.json').get('state')=='RECEIVING_PAUSED':QTimer.singleShot(0,self.resume_run)
    def open_result(self):
        p,_=QFileDialog.getOpenFileName(self,ui('Переносимый report.json или unit.json · сервер не требуется'),'','JSON (*.json)')
        if p:
            root=Path(p).parent
            if Path(p).name=='unit.json':
                from .xy_volume_runtime import read
                from .xy_volume_view import VolumeViewer
                def load_unit():
                    u=read(p);row=dict(unit='unit.json',evaluation=None,scene_id=u['scene_id'],target=u['target'],mode=u['mode'],method=u['method']);return row,VolumeViewer.load([row],root)
                def show_unit(value):
                    from .xy_volume_view import VolumeViewer
                    row,arrays=value;self.viewer=VolumeViewer([row],root,self,prepared=arrays);self.viewer.show()
                self.execute(load_unit,show_unit);return
            def load():
                if read_json(p).get('schema')=='compass.xy-volume-measurement-export/1':
                    from .xy_volume_measure import read_export
                    return 'MEASUREMENTS',read_export(p),(root/'report.html').read_text()
                return 'VOLUME',W.read_report(p),None
            def show(value):
                kind,v,text=value
                if kind=='MEASUREMENTS':self.show_measurements(p,v,text)
                else:self.adopt_report(root,v)
            self.execute(load,show)
    def adopt_report(self,root,value):
        self.clear_feedback();self.root=Path(root);self.active_kind='ASSEMBLY';self.profile_pending=False;self.stamp=None
        if not self.xy_run:
            targets={r['target'] for r in value['rows']}
            for t,b in self.channels.items():b.setChecked(t in targets);b.setEnabled(t in targets)
            self.scope.setCurrentIndex(self.scope.findData(value['scope']))
            methods=list(dict.fromkeys(r['method'] for r in value['rows']));index=next((i for i in range(self.method.count()) if self.method.itemData(i)==methods),None)
            if index is not None:self.method.setCurrentIndex(index)
        self.compute.setText(ui('Вычисление: архив открыт без нового расчёта.'));self.receive.setText(ui('Получение: сервер для просмотра не требуется.'));self.fill(value)
    def refresh(self):
        state=read_json(self.root/'state.json') if self.root and (self.root/'state.json').exists() else {}
        writable=bool(self.root and os.access(self.root,os.W_OK) and (not (self.root/'control.json').exists() or os.access(self.root/'control.json',os.W_OK)))
        self.start.setEnabled(not self.busy() and bool(self.xy_run) and bool(self.selected_targets()));self.calibrate.setEnabled(not self.busy() and bool(self.xy_run) and bool(self.selected_targets()));self.preflight.setEnabled(not self.busy());self.resume.setEnabled(not self.busy() and (state.get('state') in ('READY','PAUSED','PAUSED_LIMIT','PARTIAL','RECEIVING','RECEIVING_PAUSED','RUNNING','RECOVERING','REMOTE_OUTCOME_UNKNOWN','RESOURCE_WAIT') or self.profile_pending));self.pause.setEnabled(self.busy());self.cancel.setEnabled(self.busy() or state.get('state') in ('READY','PAUSED','PAUSED_LIMIT','PARTIAL','RESOURCE_WAIT'))
        if self.root and not writable and self.active_kind!='CALIBRATION':
            self.resume.setEnabled(False);self.pause.setEnabled(False);self.cancel.setEnabled(False)
        row=self.selected_row();self.gt.setEnabled(writable and not self.busy() and bool(row and row['unit'] and row['state']!='PARTIAL_SOLUTION'));self.rx.setEnabled(writable and (self.root/'remote-binding.json').exists() and (self.busy() or not self.report or self.report['completed_units']<self.report['expected_units']) if self.root else False)
        if getattr(self,'managed_by_auto',False):
            for b in (self.resume,self.pause,self.cancel,self.gt,self.rx):b.setEnabled(False)
        self.view.setEnabled(not self.view_busy() and bool(row and row['unit']));self.variants.setEnabled(self.view.isEnabled());self.measurements.setEnabled(not self.busy() and bool(row and row['unit'] and row['state']!='PARTIAL_SOLUTION'));self.details.setEnabled(not self.view_busy() and row is not None)
        self.compare.setEnabled(not self.busy() and bool(self.root));self.show_report.setEnabled(not self.view_busy() and bool(self.root))
        for b in (self.pick,self.open,self.load,self.recover_profile):b.setEnabled(not self.busy())
        if self.active_kind=='CALIBRATION' and self.calibration_root:
            pp=self.calibration_root/'progress.json'
            if pp.exists():v=read_json(pp);self.compute.setText(ui('TRAIN профиль: ')+STAGE_NAMES.get(v.get('stage'),v.get('stage',''))+' · '+str(v.get('completed',v.get('done','—')))+'/'+str(v.get('total','—')))
            return
        if not self.root:return
        self.result_context.setText((ui('CHECK · те же четыре сцены') if self.report and self.report['scope']=='CHECK' else ui('PROJECT · все запланированные сцены'))+' · '+str(self.root)+'\n'+(ui('Только чтение. Экспорт можно сохранить в другую папку.') if not writable else ui('Параметры формы выше относятся к новому запуску.')))
        self.compute.setText(ui('Вычисление: —'));p=self.root/'progress.json'
        if p.exists():
            v=read_json(p);parts=[ui('Вычисление: ')+STAGE_NAMES.get(v.get('stage'),v.get('stage','—')),v.get('scene_id') or '',v.get('method') or '',str(v.get('completed',v.get('done','—')))+'/'+str(v.get('total','—'))]
            for k,label in [('nodes',ui('узлы')),('edges',ui('связи')),('gap',ui('разрыв решения')),('elapsed_seconds',ui('секунд')),('peak_RSS_bytes',ui('пик памяти, байт'))]:
                if v.get(k) is not None:parts.append(label+': '+(format(v[k],'.2f') if isinstance(v[k],float) else str(v[k])))
            self.compute.setText(join_text(' · ', (x for x in parts if x)))
        if state:
            done=self.report['completed_units'] if self.report else state.get('completed',0);expected=self.report['expected_units'] if self.report else state.get('expected','—');evaluated=self.report['evaluated_units'] if self.report else state.get('evaluated','—')
            title=ui('Расчёт завершён; ожидается получение') if state['state']=='SUCCEEDED' and done!=expected else STATE_NAMES.get(state['state'],state['state'])
            self.state.setText(title+ui(' · готово локально ')+str(done)+'/'+str(expected)+' · 3D GT '+str(evaluated)+(ui(' · архив только для чтения') if not writable else ''))
        processing=self.root/'processing.json'
        if processing.exists():
            scope=read_json(processing).get('scope',{});self.compute.setText(ui('Обработка: заданий ')+str(scope.get('done','—'))+'/'+str(scope.get('total','—'))+' · '+self.compute.text())
        stamp=(self.root/'report-commit.json').stat().st_mtime_ns if (self.root/'report-commit.json').exists() else None
        if stamp!=getattr(self,'stamp',None) and not (self.report_task and self.report_task.isRunning()):
            root=self.root;self.report_task=Task(lambda:W.read_report(root/'report.json'),self)
            def show(v):
                if self.root==root:self.fill(v);self.stamp=stamp
            self.report_task.done.connect(show);self.report_task.failed.connect(lambda e:self.reason.setPlainText(ui('Результат не принят: ')+diagnostic(e)));self.report_task.start()
        rp=self.root/'receive.json'
        if rp.exists():
            v=read_json(rp);known=v.get('known_bytes',0);received=v.get('verified_bytes',v.get('received_bytes',0));percent=f'{100*received/known:.1f}%' if known else '—';rate=v.get('bytes_per_second');speed=ui('{0:.2f} МиБ/с', (rate / 1024 ** 2)) if rate else ui('скорость пока неизвестна')
            self.receive.setText((ui('Получение: ') if self.busy() else ui('Последний приём: '))+str(v.get('received_units',0))+'/'+str(v.get('expected_units','—'))+ui(' объёмов · ')+percent+ui(' уже готовых байт · ')+speed+ui(' · проверено ')+format(received/1024**2,'.1f')+ui(' МиБ'))
    def fill(self,v):
        selected=self.selected_row();key=selected['key'] if selected else None;self.report=v;self.table.blockSignals(True);self.table.setRowCount(len(v['rows']))
        for i,r in enumerate(v['rows']):
            scores=[r['metrics']['metrics'][k]['value'] if r['metrics'] else None for k in ('AP50','AP75')];reason=presentation.reason(r.get('reason'));values=[r['scene_id'],TARGET_NAMES.get(r['target'],r['target']),MODE_NAMES.get(r['mode'],r['mode']),r['method'],STATE_NAMES.get(r['state'],r['state']),r.get('objects'),r.get('ambiguous'),*scores,reason]
            for j,x in enumerate(values):item=QTableWidgetItem('—' if x is None else f'{x:.3f}' if isinstance(x,float) else str(x));item.setToolTip(presentation.row_text(r));self.table.setItem(i,j,item)
        if key:
            index=next((i for i,r in enumerate(v['rows']) if r['key']==key),None)
            if index is not None:self.table.selectRow(index)
        self.table.blockSignals(False);self.filter_rows();self.selected_details()
        self.state.setText(ui('Готовые объёмы {0}/{1} · 3D GT {2} · ', (v['completed_units']), (v['expected_units']), (v['evaluated_units']))+(ui('синтетические данные') if v['environment_kind']=='SYNTHETIC' else ui('реальные данные')))
    def filter_rows(self,*_):
        if not self.report:self.filter_count.setText(ui('Нет строк'));return
        text=self.find.text().strip().casefold();kind=self.visibility.currentData();shown=0
        for i,row in enumerate(self.report['rows']):
            ready=bool(row['unit'] and row['state']!='PARTIAL_SOLUTION');attention=bool(row.get('reason') or row['state'] in ('FAILED','BLOCKED','UNSUPPORTED','PARTIAL_SOLUTION','CANCELLED'));waiting=not row['unit'] and row['state']=='WAIT_XY_3D'
            visible=(not text or text in (presentation.row_text(row)+' '+str(row.get('reason'))).casefold()) and (kind=='ALL' or kind=='READY' and ready or kind=='ATTENTION' and attention or kind=='WAITING' and waiting)
            self.table.setRowHidden(i,not visible);shown+=int(visible)
        if self.table.currentRow()>=0 and self.table.isRowHidden(self.table.currentRow()):self.table.clearSelection();self.table.setCurrentCell(-1,-1)
        self.filter_count.setText(ui('Показано {0} / всего {1}', (shown), (len(self.report['rows']))))
    def selected_row(self):
        i=self.table.currentRow();return self.report['rows'][i] if self.report and 0<=i<len(self.report['rows']) and not self.table.isRowHidden(i) else None
    def selected_details(self):
        r=self.selected_row()
        if r:self.reason.setPlainText(presentation.row_text(r))
        elif not self.action_error:self.reason.clear()
    def open_viewer(self):
        r=self.selected_row()
        if not r or not r['unit'] or self.view_busy():return
        from .xy_volume_view import default_variants
        self.open_variants(default_variants(self.report['rows'],r))
    def choose_variants(self):
        r=self.selected_row()
        if not r or not r['unit'] or self.view_busy():return
        from .xy_volume_view import VariantDialog
        dialog=VariantDialog(self.report['rows'],r,self)
        if dialog.exec()==QDialog.Accepted:self.open_variants(dialog.selected_rows())
    def open_variants(self,group):
        from .xy_volume_view import VolumeViewer
        root=self.root
        def show(arrays):
            if self.root==root:self.viewer=VolumeViewer(group,root,self,prepared=arrays);self.viewer.show()
        self.execute_view(lambda:VolumeViewer.load(group,root),show)
    def evaluate(self):
        r=self.selected_row()
        if not r or not r['unit'] or self.busy():return
        p,_=QFileDialog.getOpenFileName(self,ui('Оригинальная 3D GT · reference.json'),'','JSON (*.json)')
        if not p:return
        root=self.root
        def calculate():
            from .xy_volume_check import evaluate
            from .core import file_hash,atomic_json
            u=root/r['unit'];dest=u.parent/'evaluations'/file_hash(p);evaluate(u,p,dest);return W.publish_change(root,lambda:atomic_json(u.parent/'evaluation-pointer.json',dict(file=str((dest/'evaluation.json').relative_to(root)),sha256=file_hash(dest/'evaluation.json'))))
        self.execute(calculate,lambda v:self.fill(v))
    def open_report(self):
        if not self.root or self.view_busy():return
        root=self.root
        def show(value):
            if self.root!=root:return
            dialog=QDialog(self);dialog.resize(1180,760);dialog.setWindowTitle(('3D CHECK' if value['scope']=='CHECK' else ui('3D проекта'))+ui(' · проверенный отчёт'));v=QVBoxLayout(dialog);text=QTextBrowser();text.setHtml(presentation.report_html(value));v.addWidget(text);dialog.show();self.report_dialog=dialog
        self.execute_view(lambda:W.read_report(root/'report.json'),show)
    def profile_details(self):
        r=self.selected_row()
        if not r or not self.root or self.view_busy():return
        root=self.root
        def load():
            plan=W.plan(root);row=next(x for x in plan['units'] if x['key']==r['key']);profile=read_json(root/row['profile']) if row.get('profile') else None;details=dict(row=r,profile=profile,model_origin=W.model_origin(root))
            if r['unit']:
                from . import xy_volume_runtime as R
                path=root/r['unit'];u=R.read(path);details['unit']=u;details['runtime']=read_json(R.checked(path.parent,'runtime.json',u['files']['runtime.json']))
            return profile,details
        def show(value):
            if self.root!=root:return
            profile,details=value;dialog=QDialog(self);dialog.resize(950,720);dialog.setWindowTitle(ui('Профиль и происхождение · только чтение'));layout=QVBoxLayout(dialog);tabs=QTabWidget();layout.addWidget(tabs);plain=QPlainTextEdit();plain.setReadOnly(True);plain.setPlainText(presentation.profile_text(profile,r));tabs.addTab(plain,ui('Профиль'));technical=QPlainTextEdit();technical.setReadOnly(True);technical.setPlainText(json.dumps(details,ensure_ascii=False,indent=2));tabs.addTab(technical,ui('Технические сведения'));dialog.show();self.profile_dialog=dialog
        self.execute_view(load,show)
    def compare_result(self):
        if not self.root or self.busy():return
        p,_=QFileDialog.getOpenFileName(self,ui('Другой report.json · тот же проект'),'','JSON (*.json)')
        if not p:return
        from .xy_volume_compare import combine
        folder=QFileDialog.getExistingDirectory(self,ui('Куда сохранить сравнение · исходные архивы не меняются'),str(Path.home()))
        if not folder:return
        source=self.root;dest=Path(folder)/('xy-comparison-'+new_id())
        self.execute(lambda:(combine([source,Path(p).parent],dest),W.read_report(dest/'report.json')),lambda value:self.adopt_report(*value))
    def export_measurements(self):
        row=self.selected_row()
        if not row or not row['unit'] or self.busy():return
        folder=QFileDialog.getExistingDirectory(self,ui('Куда сохранить измерения выбранного объёма'),str(Path.home()))
        if not folder:return
        from .xy_volume_measure import export,read_export
        source=self.root/row['unit'];destination=Path(folder)/('xy-measurements-'+new_id())
        def calculate():
            path=export(source,destination);return path,read_export(path),(destination/'report.html').read_text()
        self.execute(calculate,lambda value:self.show_measurements(*value))
    def show_measurements(self,path,value,page):
        dialog=QDialog(self);dialog.resize(1050,720);dialog.setWindowTitle(ui('COMPASS · измерения 3D из XY'));layout=QVBoxLayout(dialog)
        label=QLabel(ui('Проверенный переносимый экспорт: ')+str(path)+ui('\nМаски и глобальные ID сохранены; нативный RAW не подменён обработанным W.'));label.setWordWrap(True);layout.addWidget(label);text=QTextBrowser();text.setHtml(presentation.measurement_html(value));layout.addWidget(text,1);dialog.show();self.measurement_dialog=dialog
    def open_analysis(self):
        require(self.root and (self.root/'report.json').is_file(),'ANALYSIS_SOURCE',ui('Нужен полученный PROJECT/CHECK состав.'))
        from .analysis_ui import show_analysis
        return show_analysis(self,self.root/'report.json')

    def closeEvent(self,event):
        if any(task.isRunning() for task in self.findChildren(Task)):self.state.setText(ui('Для вычисления нажмите «Пауза»; дождитесь сохранения, чтения или построения поверхности.'));event.ignore();return
        event.accept()
