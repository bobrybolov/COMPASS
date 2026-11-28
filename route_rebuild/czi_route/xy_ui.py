"""Optional XY training and CHECK GUI. All expensive work stays off the UI thread."""

from .ui_text import ui, join_text, diagnostic
import html,json,sys,time
from pathlib import Path
import numpy as np
from PySide6.QtCore import Qt,Signal,QTimer
from PySide6.QtGui import QImage,QPixmap,QShortcut,QKeySequence
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView, QSlider, QScrollArea
from .qt_text import source_text, QWidget, QDialog, QFormLayout, QLabel, QComboBox, QCheckBox, QSpinBox, QPushButton, QLineEdit, QFileDialog, QTableWidget, QTableWidgetItem, QProgressBar, QTextBrowser, QTabWidget
from .remote_contracts import read_json,require
from .core import TARGETS,file_hash
from .adaptive_ui import Task
from .xy_protocol import FIXED,ADAPTIVE,RECIPE,PROFILE,recipe_for,CHECK
from .comparison_ui import Canvas

NAMES={'488_soma':ui('AF488 · сомы'),'647_soma':ui('AF647 · сомы'),'DAPI_nucleus':ui('DAPI · ядра')}
STATES={'PENDING':ui('Готов к запуску'),'PREPARING':ui('Подготовка'),'RUNNING':ui('Выполняется'),'COMPLETE':ui('Завершено'),
    'PAUSED':ui('Пауза'),'PAUSING':ui('Сохранение и переход на паузу'),'CANCELLING':ui('Ожидание отмены'),'PARTIAL':ui('Частичный результат'),'PAUSED_DISK':ui('Пауза: диск'),'CANCELLED':ui('Отменено'),'FAILED':ui('Ошибка'),'INTERRUPTED':ui('Прервано'),'OUTCOME_UNKNOWN':ui('Исход не подтверждён'),'WAIT_RESOURCE':ui('Ресурс занят')}
STAGES={'FINAL':ui('Финальное обучение'),'INNER':ui('Взаимное обучение TRAIN'),'VALIDATE_PAIR':ui('Парная проверка TRAIN'),'XY_INFERENCE':ui('Послойная сегментация'),'PREPARE_XY':ui('Подготовка XY'),'CHECKPOINT_SAVED':ui('Состояние сохранено'),'CHECK_STACK_COMMITTED':ui('CHECK сохранён'),'FINAL_MODEL_READY':ui('Модель принята'),'NO_INNER_GAIN':ui('Нет улучшения TRAIN')}
STAGES.update(BASELINE=ui('Исходная модель на TRAIN'),WAIT_TRAIN_CACHE=ui('Ожидание общего кеша TRAIN'),PREPARE_SHARED_XY=ui('Общая подготовка TRAIN'),TRAIN_CACHE_READY=ui('Общий кеш готов'),WAIT_MODEL_RECEIVE=ui('Модель на сервере · ожидает получения'),FAILED=ui('Ошибка'),CANCELLED=ui('Отменено'),PENDING=ui('Ожидается'))

def context(project):
    from .remote_inputs import snapshot
    snap=snapshot(project);bundles=project.list('owner_data_bundle');bundle=None
    active=project.get('owner_data_bundle',project.setting('owner_data_bundle_id',''))
    if active or bundles:bundle=project.directory/(active or bundles[-1])['path']/'bundle.json'
    train=str(bundle) if bundle else project.setting('real_train_input_manifest','')
    base=project.setting('cellpose_checkpoint','') or str(Path.home()/'.local/share/compass-czi63x/model-inputs/cpsam_v2-0f1cc3f7ecdd8a03/cpsam_v2')
    return dict(snapshot=snap,directory=str(project.directory),training_manifest=train,check_manifest=str(bundle) if bundle else '',checkpoint=base)

def current_bundle(source):
    records=source['snapshot']['records'];sample=next((r['value'] for r in records if r['kind']=='sample' and r['id']=='current'),{})
    tasks={r['id'] for r in records if r['kind']=='annotation_task' and r['value'].get('sample_id')==sample.get('freeze_id')}
    owners=[r['value'] for r in records if r['kind']=='owner_data_bundle' and tasks and set(r['value'].get('annotation_task_ids',[]))==tasks]
    if len(owners)!=1:return None
    directory=Path(source['directory']).resolve();path=(directory/owners[0]['path']/'bundle.json').resolve()
    require(path.is_relative_to(directory),'XY_PROJECT_BINDING',ui('Пакет текущего проекта выходит за его каталог.'))
    return str(path) if path.is_file() else None

class XYTrainingPage(QWidget):
    failed=Signal(object)
    request_server=Signal()
    def __init__(self):
        super().__init__();self.project=None;self.source=None;self.busy=False;self.task=None;self.run=None;self.remote_provider=None;self._stamp=None;self.viewer=None;self.receiver=None;self.closing=False;self._rx_attempt=0;self.status_task=None;self._status_at=0
        self.environment_probe=None;self.report_task=None;self.verified_report=None;self.verified_root=None;self.report_error='';self.profile_dialog=None;self.archive_roots=set();self.card_rows=[]
        outer=QVBoxLayout(self);outer.setContentsMargins(0,0,0,0);scroll=QScrollArea();scroll.setWidgetResizable(True);body=QWidget();scroll.setWidget(body);outer.addWidget(scroll)
        layout=QVBoxLayout(body);self.intro=QLabel(ui('2D XY · два TRAIN · отдельные поканальные модели\nТолько 9 приобретённых XY на стек. CHECK не выбирает эпохи, LR или пороги. Исходная GT не изменяется.'));self.intro.setWordWrap(True);layout.addWidget(self.intro)
        self.toggle=QPushButton(ui('Скрыть настройки нового запуска'));layout.addWidget(self.toggle);self.setup=QWidget();form=QFormLayout(self.setup);layout.addWidget(self.setup)
        self.mode=QComboBox();self.mode.addItem(ui('Стандартное · 100 эпох · 1800 шагов/канал'),FIXED);self.mode.addItem(ui('Адаптивное · взаимные проверки двух TRAIN'),ADAPTIVE);form.addRow(ui('Режим XY'),self.mode)
        self.data_mode=QComboBox();self.data_mode.addItem(ui('Реальные данные проекта'),'REAL');self.data_mode.addItem(ui('Искусственные XY ·только проверка маршрута'),'SYNTHETIC');form.addRow(ui('Данные'),self.data_mode)
        channels=QHBoxLayout();self.targets={}
        for target in TARGETS:
            box=QCheckBox(NAMES[target]);box.setChecked(True);box.toggled.connect(self.update_actions);channels.addWidget(box);self.targets[target]=box
        form.addRow(ui('Обучаемые каналы'),channels)
        self.execution=QComboBox();self.execution.addItem(ui('Локально ·CPU'),'CPU');self.execution.addItem(ui('Сервер ·выбранное подключение'),'SERVER');form.addRow(ui('Вычисление'),self.execution)
        self.open_server=QPushButton(ui('Открыть сервер и очередь XY…'));self.open_server.clicked.connect(lambda:self.request_server.emit());form.addRow(self.open_server)
        self.seed=QSpinBox();self.seed.setRange(0,2**31-4097);self.seed.setValue(42);self.hours=QSpinBox();self.hours.setRange(1,168);self.hours.setValue(24)
        row=QHBoxLayout();row.addWidget(QLabel('Seed'));row.addWidget(self.seed);row.addWidget(QLabel(ui('Лимит, часов')));row.addWidget(self.hours);form.addRow(ui('Новый запуск'),row)
        self.auto=QCheckBox(ui('После финальной модели автоматически проверить 4 CHECK'));self.auto.setChecked(True);form.addRow(self.auto)
        self.python=QLineEdit(str(Path.home()/'.local/share/compass-czi63x/environments/cellpose-cpu-py312-candidate-v2/bin/python'))
        self.paths=QLabel();self.paths.setWordWrap(True);form.addRow(ui('Замороженные входы'),self.paths)
        self.advanced=QPushButton(ui('Вычислительная среда…'));self.advanced.clicked.connect(self.choose_python);form.addRow(self.advanced)
        self.environment=QLabel();self.environment.setWordWrap(True);form.addRow(ui('Готовность'),self.environment)
        self.probe=QPushButton(ui('Проверить среду CPU'));self.probe.clicked.connect(self.probe_environment);form.addRow(self.probe)
        self.profile_view=QPushButton(ui('Закреплённые настройки · только чтение'));self.profile_view.clicked.connect(self.show_profile);form.addRow(self.profile_view)
        self.recipe=QLabel();self.recipe.setWordWrap(True);form.addRow(self.recipe)
        row=QHBoxLayout();self.start=QPushButton(ui('Запустить XY-обучение'));self.pause=QPushButton(ui('Пауза с сохранением'));self.resume=QPushButton(ui('Продолжить'));self.cancel=QPushButton(ui('Отменить'))
        for w in (self.start,self.pause,self.resume,self.cancel):row.addWidget(w)
        layout.addLayout(row);self.runs=QComboBox();layout.addWidget(self.runs)
        self.summary=QLabel(ui('Выберите проект, режим и каналы.'));self.summary.setWordWrap(True);layout.addWidget(self.summary)
        self.progress=QProgressBar();self.progress.setRange(0,1000);self.progress.setFormat(ui('Обработка этапа · %p%'));layout.addWidget(self.progress);self.progress_note=QLabel();self.progress_note.setWordWrap(True);layout.addWidget(self.progress_note)
        self.download=QProgressBar();self.download.setRange(0,1000);self.download.setFormat(ui('Получение готовых файлов · %p%'));layout.addWidget(self.download);self.download_note=QLabel();self.download_note.setWordWrap(True);layout.addWidget(self.download_note)
        tabs=QTabWidget();layout.addWidget(tabs,1)
        overview=QWidget();v=QVBoxLayout(overview);self.models=QTableWidget(0,13);self.models.setHorizontalHeaderLabels([ui('Канал'),ui('Модель / исход'),ui('Итог:\nэпохи'),ui('Итог:\nшаги'),ui('CHECK\nздесь'),ui('Этап\nTRAIN'),ui('Эпоха'),ui('Сохранено:\nшаг / эпоха'),'LR',ui('XY здесь'),'GT',ui('Причина'),'SHA-256'])
        for index,label in enumerate((ui('Целевой канал'),ui('Модель и исход обучения'),ui('Эпохи финальной модели'),ui('Шаги финальной модели'),ui('Проверенные CHECK, полученные локально'),ui('Текущее направление TRAIN или финальное обучение'),ui('Текущая эпоха'),ui('Полное сохранённое состояние: шаг и эпоха'),ui('Текущая скорость обучения'),ui('Проверенные XY, полученные локально'),ui('Состояние проверочной разметки'),ui('Причина выбора или ошибки'),ui('Полный отпечаток весов'))):self.models.horizontalHeaderItem(index).setToolTip(label)
        self.models.setEditTriggers(QTableWidget.NoEditTriggers);self.models.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive);self.models.horizontalHeader().setStretchLastSection(True);v.addWidget(self.models)
        for index,width in enumerate((125,180,70,80,85,70,65,125,75,90,125,165,130)):self.models.setColumnWidth(index,width)
        self.models.setSelectionBehavior(QTableWidget.SelectRows);self.models.setSelectionMode(QTableWidget.SingleSelection)
        self.channel_details=QLabel(ui('Выберите канал для подробностей.'));self.channel_details.setWordWrap(True);self.channel_details.setTextInteractionFlags(Qt.TextSelectableByMouse);v.addWidget(self.channel_details)
        self.models.itemSelectionChanged.connect(self.show_channel_details)
        row=QHBoxLayout();self.check=QPushButton(ui('Проверить готовые модели на CHECK'));self.open_result=QPushButton(ui('Открыть результат с диска…'));self.compare=QPushButton(ui('Сопоставить с другим XY-результатом…'))
        for w in (self.check,self.open_result,self.compare):row.addWidget(w)
        v.addLayout(row);tabs.addTab(overview,ui('Модели и очередь'))
        self.repair=QPushButton(ui('Восстановить отчёт по сохранённым CHECK · без сегментации'));self.repair.clicked.connect(self.repair_report);v.addWidget(self.repair)
        self.compare3d=QPushButton(ui('Сопоставить со срезами готовых 3D масок…'));self.compare3d.clicked.connect(self.compare_3d);v.addWidget(self.compare3d)
        self.assemble3d=QPushButton(ui('Собрать 3D из XY · G0 / G1 / uSegment3D…'));self.assemble3d.clicked.connect(self.open_volume_assembly);v.addWidget(self.assemble3d)
        self.receive_pause=QPushButton(ui('Приостановить получение ·вычисления продолжаются'));self.receive_resume=QPushButton(ui('Получать результаты'));rx=QHBoxLayout();rx.addWidget(self.receive_pause);rx.addWidget(self.receive_resume);v.addLayout(rx)
        self.receive_pause.clicked.connect(lambda:self.receive_control('PAUSE'));self.receive_resume.clicked.connect(lambda:self.receive_control('RUN'))
        results=QWidget();v=QVBoxLayout(results);self.results=QTableWidget(0,9);self.results.setHorizontalHeaderLabels(['CHECK',ui('Канал'),'AP50','AP75',ui('Ошибка числа 2D'),ui('XY здесь'),ui('Состояние'),'GT',ui('Получение / причина')])
        self.results.setSelectionBehavior(QTableWidget.SelectRows);self.results.setSelectionMode(QTableWidget.SingleSelection);self.results.setEditTriggers(QTableWidget.NoEditTriggers);self.results.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);self.results.horizontalHeader().setStretchLastSection(True);v.addWidget(self.results)
        self.view=QPushButton(ui('Открыть выбранный CHECK ·маски / GT'));v.addWidget(self.view);tabs.addTab(results,'CHECK ·2D')
        self.report=QTextBrowser();self.report.setOpenExternalLinks(False);tabs.addTab(self.report,ui('Отчёт'))
        self.toggle.clicked.connect(lambda:self.show_setup(self.setup.isHidden()));self.start.clicked.connect(self.start_run);self.pause.clicked.connect(lambda:self.send_control('PAUSE'));self.cancel.clicked.connect(lambda:self.send_control('CANCEL'));self.resume.clicked.connect(self.resume_run)
        self.check.clicked.connect(self.check_run);self.open_result.clicked.connect(self.choose_result);self.compare.clicked.connect(self.compare_result);self.view.clicked.connect(self.open_viewer)
        self.results.doubleClicked.connect(lambda *_:self.open_viewer());self.runs.currentIndexChanged.connect(self.refresh)
        self.results.itemSelectionChanged.connect(self.update_actions)
        for w in (self.mode,self.data_mode,self.execution):w.currentIndexChanged.connect(self.update_actions)
        self.auto.toggled.connect(self.update_actions)
        self.timer=QTimer(self);self.timer.setInterval(1000);self.timer.timeout.connect(self.refresh);self.timer.start();self.refresh()
    def open_volume_assembly(self):
        from .xy_volume_ui import VolumeDialog
        self.volume_dialog=VolumeDialog(self.run,self,source=self.source,provider=self.remote_provider);self.volume_dialog.show()
    def show_setup(self,visible):self.setup.setVisible(visible);self.toggle.setText(ui('Скрыть настройки нового запуска') if visible else ui('Показать настройки нового запуска'))
    def show_channel_details(self):
        if not self.card_rows:return
        i=max(0,min(self.models.currentRow(),len(self.card_rows)-1));row=self.card_rows[i]
        fmt=lambda value:'—' if value is None else str(round(value,3)) if isinstance(value,float) else str(value)
        self.channel_details.setText(NAMES[row['target']]+' · '+STAGES.get(row['phase'],STATES.get(row['phase'],row['phase']))+ui(' · этап ')+fmt(row['fold'])
            +ui(' · эпоха ')+fmt(row['epoch'])+ui(' · сохранено ')+fmt(row['committed'])+ui(' шагов / ')+fmt(row['saved_epoch'])+ui(' эпох · LR ')+(f"{row['lr']:.3g}" if row['lr'] is not None else '—')
            +ui('\nПолучено XY ')+row['received_XY']+' · GT '+row['GT']+ui(' · причина: ')+fmt(row['reason'])+'\nSHA-256: '+fmt(row['sha256']))
    def choose_python(self):
        p,_=QFileDialog.getOpenFileName(self,ui('Python существующей среды Cellpose'),self.python.text())
        if p:self.python.setText(p);self.environment_probe=None;self.update_actions()
    def probe_environment(self):
        from .xy_readiness import probe_cpu
        checkpoint=(self.source or {}).get('checkpoint','');python=self.python.text()
        self.execute(lambda:probe_cpu(python,checkpoint),lambda value:self.accept_probe(value))
    def accept_probe(self,value):self.environment_probe=value;self.update_actions()
    def show_profile(self):
        from .xy_presenter import parameter_html
        recipe=recipe_for(read_json(self.run/'launch-plan.json')['recipe_sha256']) if self.run else RECIPE
        dialog=QDialog(self);dialog.setWindowTitle(ui('COMPASS · закреплённый XY профиль'));dialog.resize(850,650)
        layout=QVBoxLayout(dialog);tabs=QTabWidget();layout.addWidget(tabs)
        environment=read_json(self.run/'launch-plan.json')['environment_kind'] if self.run else self.data_mode.currentData()
        text=QTextBrowser();text.setHtml(parameter_html(recipe,environment));tabs.addTab(text,ui('Настройки'))
        raw=QTextBrowser();raw.setPlainText(json.dumps(recipe,ensure_ascii=False,indent=2));tabs.addTab(raw,ui('Все значения · только чтение'))
        if self.run:
            plan=QTextBrowser();plan.setPlainText(json.dumps(read_json(self.run/'launch-plan.json'),ensure_ascii=False,indent=2));tabs.addTab(plan,ui('Привязка запуска'))
        self.profile_dialog=dialog;dialog.show()
    def set_project(self,project):
        changed=project is not self.project;self.project=project
        self.source=context(project) if project else None
        if changed:self.refresh_runs()
        self.update_actions()
    def set_context(self,source,remote_provider=None):
        self.source=dict(source) if source else None;self.remote_provider=remote_provider
        bundle=current_bundle(source) if source else None
        if bundle:self.source.update(training_manifest=bundle,check_manifest=bundle)
        if self.source and not self.source.get('check_manifest'):
            records=source['snapshot']['records'];rows=[r['value'] for r in records if r['kind']=='owner_data_bundle']
            if len(rows)==1:self.source['check_manifest']=str(Path(source['directory'])/rows[0]['path']/'bundle.json')
        if self.source and not self.source.get('checkpoint'):
            self.source['checkpoint']=str(Path.home()/'.local/share/compass-czi63x/model-inputs/cpsam_v2-0f1cc3f7ecdd8a03/cpsam_v2')
        self.refresh_runs();self.update_actions()
    def set_busy(self,busy):self.busy=busy;self.update_actions()
    def root_directory(self):
        return Path.home()/'.local/share/compass-czi63x/xy-runs'/self.source['snapshot']['project_id'] if self.source else None
    def selected(self):return [t for t,b in self.targets.items() if b.isChecked()]
    def update_actions(self,*_):
        selected=self.selected();real=self.data_mode.currentData()=='REAL';adaptive=self.mode.currentData()==ADAPTIVE
        disk_ready=True;disk_reason=''
        self.recipe.setText((ui('9 XY на TRAIN · 18 XY на финальную эпоху · проверка каждые 10 эпох · до 100') if adaptive else ui('18 XY на эпоху · 100 эпох · 1800 шагов на канал'))+ui('\nПолное состояние сохраняется каждые 10 эпох. Независимые XY IDs не связываются между Z.'))
        if real and self.source and selected and self.execution.currentData()=='CPU':
            base=Path(self.source.get('checkpoint') or '')
            if base.is_file():
                from .xy_local import disk_budget
                import shutil
                budget=disk_budget(self.mode.currentData(),len(selected),base.stat().st_size)
                free=shutil.disk_usage(Path.home()).free;disk_ready=free>=budget['required_bytes']
                if not disk_ready:disk_reason=ui('Недостаточно диска для нового запуска. Выберите меньше каналов, другой диск или сервер.')
                self.recipe.setText(self.recipe.text()+ui('\nДиск: {0} · расчётный пик {1:.1f} ГиБ; свободно {2:.1f} ГиБ. CPU: 2 потока, один канал одновременно.',
                    (ui('запас есть') if disk_ready else ui('недостаточно места')), (budget['required_bytes'] / 1024 ** 3), (free / 1024 ** 3)))
        if self.source:
            train=self.source.get('training_manifest');check=self.source.get('check_manifest')
            self.paths.setText(ui('Искусственные XY: 2 TRAIN × 9 слоёв, 4 CHECK × 9 слоёв.') if not real else '2 TRAIN × 9 XY: '+(ui('источник выбран') if train and Path(train).is_file() else ui('входы не подготовлены'))+' · 4 CHECK: '+(ui('источник выбран') if check and Path(check).is_file() else ui('входы не подготовлены')))
            self.paths.setToolTip('TRAIN: '+str(train or '—')+'\nCHECK: '+str(check or '—'))
        else:self.paths.setText(ui('Откройте проект.'))
        ready=bool(self.source)
        input_reason=''
        if real and self.source:
            ready=bool(self.source.get('training_manifest') and Path(self.source['training_manifest']).is_file()
                and self.source.get('checkpoint') and Path(self.source['checkpoint']).is_file()
                and (not self.auto.isChecked() or self.source.get('check_manifest') and Path(self.source['check_manifest']).is_file()))
            if ready and selected:
                try:
                    from .xy_data import project_inputs
                    project_inputs(self.source,selected,self.auto.isChecked())
                except Exception as error:ready=False;input_reason=str(error)
        if input_reason:self.paths.setText(self.paths.text()+ui('\nВходы не приняты: ')+input_reason)
        from .xy_readiness import probe_matches,memory,human_bytes
        remote=self.execution.currentData()=='SERVER';environment_ready=not real
        if remote:
            try:
                client,project,profile=self.remote_provider() if self.remote_provider else (None,None,None)
                environment_ready=bool(client and client.online and project and profile and profile.get('qualified')
                    and self.mode.currentData() in profile.get('operations',[]) and (not self.auto.isChecked() or CHECK in profile.get('operations',[])))
                self.environment.setText((ui('Сервер · XY-операция проверена') if environment_ready else ui('Сервер · нет подключения или допуска выбранной XY-операции'))
                    +(' · '+str(profile.get('GPU_name') or profile.get('title',profile['id']))+' · VRAM '+human_bytes(profile.get('VRAM_bytes')) if profile else ''))
            except Exception:self.environment.setText(ui('Подключите исходный сервер и выберите проверенный XY профиль.'));environment_ready=False
        elif real:
            environment_ready=bool(self.source and probe_matches(self.environment_probe,self.python.text(),self.source.get('checkpoint') or ''))
            facts=memory();self.environment.setText((ui('CPU · среда проверена') if environment_ready else ui('CPU · среда ещё не проверена'))+ui(' · RAM доступно {0}; swap свободно {1}. Лимит сервиса: RAM6 / swap2 ГиБ. Замер до запуска не гарантирует свободный ресурс позже.',
                    (human_bytes(facts['available'])), (human_bytes(facts['swap_free']))))
        else:self.environment.setText(ui('Искусственные XY · проверка маршрута; полный Cellpose не выполняется.'))
        ready=ready and environment_ready and disk_ready
        self.probe.setVisible(real and not remote);self.probe.setEnabled(bool(self.source and Path(self.python.text()).is_file() and not self.busy))
        self.open_server.setVisible(remote and self.remote_provider is None)
        remote=self.execution.currentData()=='SERVER';self.start.setEnabled(bool(ready and selected and not self.busy and (not remote or self.remote_provider)))
        self.start.setToolTip(input_reason or disk_reason or (ui('Нужны текущая frozen выборка, TRAIN, веса, CHECK для auto-CHECK и проверенная вычислительная среда.') if real and not ready else ''))
        active=False;resume=False;ready_models=False;remote_run=bool(self.run and (self.run/'remote.json').exists())
        if self.run:
            try:
                state=read_json(self.run/'status.json');active=state['state'] in ('RUNNING','PENDING');resume=state['state'] in ('PAUSED','PAUSED_DISK','FAILED','INTERRUPTED','WAIT_RESOURCE');ready_models=state.get('models',0)>0
            except (OSError,ValueError):pass
        self.pause.setEnabled(bool(active and not self.busy));self.resume.setEnabled(bool(resume and not self.busy));self.cancel.setEnabled(bool(active and not self.busy))
        available=self.selected_result() is not None
        self.check.setEnabled(bool(self.run and ready_models and not active and not self.busy));self.view.setEnabled(bool(available and not self.busy));self.compare.setEnabled(bool(available and not self.busy))
        self.compare3d.setEnabled(bool(available and not self.busy));self.advanced.setVisible(real)
        self.repair.setEnabled(bool(self.run and not active and not self.busy and not (self.report_task and self.report_task.isRunning())))
        self.receive_pause.setVisible(remote_run);self.receive_resume.setVisible(remote_run)
        if self.run in self.archive_roots:
            for button in (self.pause,self.resume,self.cancel,self.check,self.receive_pause,self.receive_resume):button.setEnabled(False)
        for b in self.targets.values():b.setEnabled(not self.busy)
        for w in (self.mode,self.execution,self.data_mode,self.auto,self.seed,self.hours):w.setEnabled(not self.busy)
    def execute(self,fn,accept):
        if self.task and self.task.isRunning():return
        self.busy=True;self.update_actions();task=Task(fn,self);self.task=task
        def done(value):self.busy=False;accept(value);self.update_actions()
        def error(e):self.busy=False;self.summary.setText(ui('Операция не выполнена: ')+diagnostic(e));self.update_actions();self.failed.emit(e)
        task.done.connect(done);task.failed.connect(error);task.start()
    def start_run(self):
        if not self.source:return
        source=dict(self.source);directory=self.root_directory();mode=self.mode.currentData();selected=self.selected();synthetic=self.data_mode.currentData()=='SYNTHETIC';python=sys.executable if synthetic else self.python.text();seed=self.seed.value();hours=self.hours.value();auto=self.auto.isChecked();remote=self.execution.currentData()=='SERVER'
        provider=self.remote_provider() if remote else None
        def fn():
            from .xy_local import create,launch
            if not synthetic:
                from .comparison_inputs import _drafts
                _drafts(source)
            root=create(directory,source['snapshot']['project_id'],mode,selected,input_path=source.get('training_manifest'),check_path=source.get('check_manifest'),base=source.get('checkpoint'),synthetic=synthetic,seed=seed,auto_check=auto,wall_seconds=hours*3600,delay=.001 if synthetic else 0.,project_snapshot=source['snapshot'])
            if not synthetic:_drafts(source)
            if remote:
                from .xy_remote import submit_workflow
                submit_workflow(*provider,root)
            else:launch(root,python)
            return root
        def accepted(root):
            self.refresh_runs(root);self.show_setup(False)
            if remote:self.watch_remote()
        self.summary.setText(ui('Подготовка неизменяемого XY набора…'));self.execute(fn,accepted)
    def refresh_runs(self,prefer=None):
        old=str(prefer or self.runs.currentData() or '');self.runs.blockSignals(True);self.runs.clear()
        directory=self.root_directory()
        if directory:
            for path in sorted(directory.glob('*/launch-plan.json'),key=lambda p:p.stat().st_mtime):
                p=read_json(path);self.runs.addItem((ui('100 эпох') if p['mode']==FIXED else ui('Адаптивное'))+' ·'+join_text(',', (NAMES[t].split(' ·')[0] for t in p['targets']))+' ·'+path.parent.name[:8],str(path.parent))
                if str(path.parent)==old:self.runs.setCurrentIndex(self.runs.count()-1)
        self.runs.blockSignals(False);self.refresh()
    def send_control(self,intent):
        if not self.run:return
        from .xy_local import control
        if (self.run/'remote.json').exists():
            from .xy_remote import request_control
            root=self.run;provider=self.remote_provider();self.execute(lambda:request_control(provider,root,intent),lambda _:self.refresh())
        else:control(self.run,intent);self.summary.setText(ui('Команда ')+intent+ui(' записана; ожидается сохранение исполнителя.'))
    def resume_run(self,check_only=False):
        if not self.run:return
        root=self.run;plan=read_json(root/'launch-plan.json');python=sys.executable if plan['environment_kind']=='SYNTHETIC' else self.python.text()
        provider=self.remote_provider() if (root/'remote.json').exists() and self.remote_provider else None
        def fn():
            if (root/'remote.json').exists():
                from .xy_remote import resume_workflow
                require(provider,'XY_SERVER_REQUIRED',ui('Подключите исходный сервер.'));return resume_workflow(provider,root,check_only=check_only)
            from .xy_local import control,launch
            control(root,'RUN',auto_check=True if check_only else None);return launch(root,python,check_only=check_only)
        def accepted(_):
            self.summary.setText(ui('Продолжение исходного задания передано исполнителю.'))
            if provider:self.watch_remote()
        self.execute(fn,accepted)
    def receive_control(self,intent):
        if not self.run or not (self.run/'remote.json').exists():return
        from .core import atomic_json
        atomic_json(self.run/'receiving-intent.json',dict(intent=intent))
        if intent=='PAUSE' and self.receiver and self.receiver.isRunning():self.receiver.cancelled.set()
        if intent=='RUN':self.watch_remote()
    def watch_remote(self):
        if self.closing or not self.run or not self.remote_provider or self.receiver and self.receiver.isRunning():return
        from .remote_ui import ReceiveTask
        from .xy_remote import watch
        provider=self.remote_provider();root=self.run;self._rx_attempt=time.monotonic()
        self.receiver=ReceiveTask(lambda progress,cancel:watch(provider,root,cancel=cancel),self)
        def failed(e):
            from .core import atomic_json
            atomic_json(root/'receiving-intent.json',dict(intent='PAUSE',reason=str(e)));self.summary.setText(ui('Получение приостановлено: ')+diagnostic(e))
        self.receiver.failed.connect(failed)
        self.receiver.success.connect(lambda _:self.refresh());self.receiver.start()
    def observe_remote(self):
        if self.closing or not self.remote_provider or self.status_task and self.status_task.isRunning() or time.monotonic()-self._status_at<2:return
        provider=self.remote_provider()
        if not provider[0] or not provider[0].online:return
        root=self.run;self._status_at=time.monotonic()
        from .xy_remote import observe
        self.status_task=Task(lambda:observe(provider,root),self);self.status_task.failed.connect(lambda _:None);self.status_task.start()
    def check_run(self):self.resume_run(check_only=True)
    def result_stamp(self,root):
        names=['check-report.json','check-report.csv','check-summary.csv','check-report.html','check-report-commit.json']
        if self.verified_root==root and self.verified_report:
            for row in self.verified_report['rows']+self.verified_report.get('base_rows',[]):
                names.extend(row['relative_directory']+'/'+name for name in ('result.json','result-commit.json','preview.npz'))
        return (str(root),*((root/name).stat().st_mtime_ns if (root/name).exists() else None for name in names))
    def apply_report(self,root,value):
        from .xy_check import render_formats
        self.verified_report=value;self.verified_root=root;self.report_error='';self.result_rows=value['rows']
        self.fill_results(root,read_json(root/'launch-plan.json'),value)
        self.report.setHtml(render_formats(value)['check-report.html'].decode())
    def selected_result(self):
        if self.verified_root!=self.run or self.verified_report is None:return None
        rows=getattr(self,'visible_result_rows',[]);index=self.results.currentRow()
        return rows[index] if 0<=index<len(rows) else next((r for r in rows if r),None)
    def fill_results(self,root,plan,verified):
        from .xy_check import expected_sources
        ids=expected_sources(root,plan);units={(r['target'],r['scene_id']):r for r in verified['rows']} if verified else {}
        progress=read_json(root/'check-progress.json') if (root/'check-progress.json').exists() else {}
        remote=(root/'remote.json').exists();control=read_json(root/'control.json')
        items=[];self.visible_result_rows=[]
        for target in plan['targets']:
            report=root/'targets'/target/'training-report.json';training=read_json(report) if report.exists() else {};ready=bool(training.get('model'))
            for i,scene in enumerate(ids):
                row=units.get((target,scene));cp=progress.get('FT|'+target+'|'+scene,{})
                self.visible_result_rows.append(row)
                if row:
                    m=row['metrics'];values=[row['scene_name'],NAMES[target],m['AP50'],m['AP75'],m['count_error'],'9/9',ui('Принят'),ui('Проверена ·9/9'),ui('Hash/commit проверены')]
                else:
                    phase={'RUNNING':ui('Обрабатывается'),'QUEUED':ui('В очереди'),'PAUSED':ui('Пауза'),'PAUSING':ui('Сохраняется'),'FAILED':ui('Ошибка'),'CANCELLED':ui('Отменено'),'SUCCEEDED':ui('Готов на сервере') if remote else ui('Сохранён · ожидает проверки')}.get(cp.get('state'),ui('После принятия модели'))
                    reason=cp.get('error') or ''
                    if training.get('state')=='NO_INNER_GAIN':phase=ui('Модель не создана');reason=ui('Нет улучшения TRAIN')
                    elif not ready and not cp:reason=ui('Канал ещё обучается или ожидает приёма модели')
                    elif ready and not cp:phase=ui('Не запущено') if not control.get('auto_check') else ui('В очереди');reason=ui('Auto-CHECK выключен') if not control.get('auto_check') else ''
                    if not plan.get('check_input') and plan['environment_kind']=='REAL':phase=ui('Не подготовлено');reason=ui('Нет frozen CHECK')
                    if self.report_error.startswith('Отчёт не принят'):phase=ui('Не принят');reason=self.report_error
                    if isinstance(reason,(dict,list)):reason=json.dumps(reason,ensure_ascii=False)
                    gt=ui('Зафиксирована ·ожидает проверки') if plan.get('check_input') else 'SYN reference' if plan['environment_kind']=='SYNTHETIC' else ui('Не подготовлена')
                    values=[('CHECK '+str(i+1)) if plan['environment_kind']=='SYNTHETIC' else scene,NAMES[target],None,None,None,'0/9',phase,gt,reason]
                items.append(values)
        self.results.blockSignals(True);self.results.setRowCount(len(items))
        for i,values in enumerate(items):
            for j,value in enumerate(values):
                text='—' if value is None else str(value);old=self.results.item(i,j)
                if not old or source_text(old)!=text:
                    cell=QTableWidgetItem(text);cell.setToolTip(text);self.results.setItem(i,j,cell)
        self.results.blockSignals(False)
    def request_report(self,root,stamp):
        if self.report_task and self.report_task.isRunning():return
        from .xy_check import read_report
        self._stamp=stamp
        if self.verified_root!=root:
            self.verified_report=None;self.verified_root=None;self.result_rows=[];self.results.setRowCount(0)
        self.report_error=ui('Проверяется отчёт. Показаны только ранее подтверждённые результаты.')
        task=Task(lambda:read_report(root/'check-report.json'),self);self.report_task=task
        def done(value):
            if self.run==root:self.apply_report(root,value);self.update_actions()
        def failed(error):
            if self.run==root:
                self.verified_report=None;self.verified_root=None;self.result_rows=[];self.results.setRowCount(0)
                self.report_error=ui('Отчёт не принят: ')+str(error)
                self.report.setHtml('<p>'+html.escape(self.report_error)+ui('</p><p>Можно восстановить производный отчёт по сохранённым CHECK. Маски и модели не пересчитываются.</p>'));self.update_actions()
        task.done.connect(done);task.failed.connect(failed);task.start()
    def choose_result(self):
        path,_=QFileDialog.getOpenFileName(self,ui('Полученный XY отчёт'),str(self.root_directory() or Path.home()),ui('XY отчёт (check-report.json)'))
        if not path:return
        root=Path(path).parent
        def verify():
            from .xy_check import read_report
            return read_report(root/'check-report.json')
        def opened(value):
            self.runs.blockSignals(True);self.runs.addItem(ui('С диска ·')+root.name[:8],str(root));self.runs.setCurrentIndex(self.runs.count()-1);self.runs.blockSignals(False)
            self.run=root;self.archive_roots.add(root);self.results.setRowCount(0);self.visible_result_rows=[];self._stamp=self.result_stamp(root);self.apply_report(root,value);self.refresh()
        self.execute(verify,opened)
    def repair_report(self):
        if not self.run:return
        root=self.run
        def restore():
            from .xy_check import report_all,read_report
            report_all(root,read_json(root/'launch-plan.json'));return read_report(root/'check-report.json')
        def restored(value):
            if self.run==root:self._stamp=self.result_stamp(root);self.apply_report(root,value);self.refresh()
        self.execute(restore,restored)
    def refresh(self,*_):
        root=self.runs.currentData();self.run=Path(root) if root else None
        if not self.run:
            self.models.setRowCount(0);self.results.setRowCount(0);self.report.clear();self.summary.setText(ui('XY запусков пока нет.'));self.verified_report=None;self.verified_root=None;self.report_error=''
            for w in (self.progress,self.progress_note,self.download,self.download_note):w.hide()
            self.update_actions();return
        try:
            from .xy_local import reconcile
            plan=read_json(self.run/'launch-plan.json');state=read_json(self.run/'status.json') if (self.run/'remote.json').exists() else reconcile(self.run)
            progress=read_json(self.run/'progress.json') if (self.run/'progress.json').exists() else {}
            self.progress.show();self.progress_note.show()
            self.summary.setText(STATES.get(state.get('view_state',state['state']),state['state'])+ui(' ·моделей ')+str(state.get('models',0))+'/'+str(len(plan['targets']))+' ·CHECK '+str(state.get('completed_CHECK',0))+'/'+str(4*len(plan['targets']))+(ui(' ·SYN: не Cellpose') if plan['environment_kind']=='SYNTHETIC' else ui(' ·полный Cellpose-SAM')))
            if state.get('error'):self.summary.setText(self.summary.text()+'\n'+str(state['error']))
            if self.run in self.archive_roots:self.summary.setText(self.summary.text()+ui('\nАрхив · только просмотр · исходный проект ')+plan['project_id'])
            if (self.run/'processing.json').exists():
                server_check=read_json(self.run/'processing.json').get('xy_CHECK_server',{})
                if server_check.get('total'):self.summary.setText(self.summary.text()+ui(' · CHECK готовы на сервере {0}/{1}', (server_check['completed']), (server_check['total'])))
            if state.get('reason') or state.get('check_reason'):self.summary.setText(self.summary.text()+'\n'+str(state.get('reason') or state.get('check_reason')))
            if plan['environment_kind']=='REAL' and self.source and self.source['snapshot']['project_id']==plan['project_id']:
                from .xy_data import freshness
                notes=[]
                for role,key in [('TRAIN','training_manifest'),('CHECK','check_manifest')]:
                    frozen=plan['input_manifest'] if role=='TRAIN' else plan['check_input']
                    if not frozen:continue
                    result=freshness(frozen,self.source.get(key),role)
                    if result['state']=='STALE_TRAIN_WEIGHTS':notes.append(ui('TRAIN изменён: веса относятся к прежней версии. Создайте новый запуск.'))
                    elif result['state']=='STALE_CHECK_METRICS_WEIGHTS_UNCHANGED':notes.append(ui('CHECK GT/W изменены: метрики архивные, веса не изменены.'))
                    elif result['state'] in ('ORIGIN_UNAVAILABLE','ORIGIN_UNVERIFIED'):notes.append(role+ui(': актуальность исходного проекта сейчас не подтверждена; доступны сохранённые результаты.'))
                if notes:self.summary.setText(self.summary.text()+'\n'+join_text('\n', (notes)))
            remote=(self.run/'remote.json').exists();self.download.setVisible(remote);self.download_note.setVisible(remote)
            if remote:
                if state['state'] in ('RUNNING','PAUSING','PAUSED') and not (self.receiver and self.receiver.isRunning()):self.observe_remote()
                rx=read_json(self.run/'transfer.json') if (self.run/'transfer.json').exists() else {};total_bytes=rx.get('known_bytes',0);received=rx.get('received_bytes',0)
                self.download.setVisible(bool(total_bytes));self.download.setValue(int(1000*received/total_bytes) if total_bytes else 0)
                eta=rx.get('ready_queue_eta_seconds');self.download_note.setText(ui('Текущая партия: {0:.1f} / {1:.1f} МБ · {2:.2f} МБ/с', (received / 1024 ** 2), (total_bytes / 1024 ** 2), (rx.get('bytes_per_second', 0) / 1024 ** 2))+(' · ≈'+str(round(eta/60,1))+ui(' мин для готовых файлов') if eta is not None else '') if total_bytes else ui('Получение: ожидаются готовые файлы на сервере.'))
                waiting_control=state['state'] in ('PAUSING','CANCELLING')
                if self.remote_provider and (waiting_control or state['state']=='RUNNING' and read_json(self.run/'receiving-intent.json')['intent']=='RUN' and read_json(self.run/'control.json')['intent']=='RUN') and time.monotonic()-self._rx_attempt>(2 if waiting_control else 15):self.watch_remote()
                receiving=read_json(self.run/'receiving-intent.json')
                if receiving['intent']=='PAUSE':self.download_note.setText(ui('Получение на паузе. Состояние расчёта обновляется отдельно.')+(' '+receiving['reason'] if receiving.get('reason') else ''))
            n=progress.get('sections_per_epoch');step=progress.get('update');total=progress.get('total')
            if step is None:step=progress.get('completed')
            known=step is not None and total is not None and total>0
            self.progress.setRange(0,1000 if known else 0)
            if known:self.progress.setValue(min(1000,int(1000*step/total)))
            fmt=lambda v:'—' if v is None else str(v)
            self.progress_note.setText(STAGES.get(progress.get('stage'),progress.get('stage',ui('Ожидание сведений')))+' · '+NAMES.get(progress.get('target'),'')+' · '+fmt(step)+'/'+fmt(total)+(ui(' · эпоха ')+f'{step/n:.1f}'+ui(' · сохранено ')+fmt(progress.get('committed')) if n and step is not None else ''))
            if state['state']=='COMPLETE':
                self.progress.setRange(0,1000);self.progress.setValue(1000);self.progress_note.setText(ui('Цикл завершён · моделей ')+str(state.get('models',0))+'/'+str(len(plan['targets']))+' · CHECK '+str(state.get('completed_CHECK',0))+'/'+str(4*len(plan['targets'])))
            from .xy_presenter import cards
            verified=self.verified_report if self.verified_root==self.run else None
            self.models.setRowCount(len(plan['targets']))
            def show(value):
                if value is None:return '—'
                return f'{value:.2f}'.rstrip('0').rstrip('.') if isinstance(value,float) else str(value)
            self.card_rows=cards(self.run,plan,state,verified);self.models.blockSignals(True)
            for i,row in enumerate(self.card_rows):
                fields=[NAMES[row['target']],STAGES.get(row['phase'],STATES.get(row['phase'],row['phase'])),row['epochs'],row['updates'],row['CHECK'],row['fold'],show(row['epoch']),
                    show(row['committed'])+' / '+show(row['saved_epoch']),f"{row['lr']:.3g}" if row['lr'] is not None else '—',row['received_XY'],row['GT'],row['reason'],row['sha256']]
                for j,value in enumerate(fields):
                    label=show(value);item=QTableWidgetItem(label[:16]+'…' if j==12 and value else label);item.setToolTip(label);self.models.setItem(i,j,item)
            self.models.blockSignals(False);self.show_channel_details()
            self.fill_results(self.run,plan,verified)
            path=self.run/'check-report.json';stamp=self.result_stamp(self.run)
            if stamp!=self._stamp:
                if path.exists():self.request_report(self.run,stamp)
                else:
                    self._stamp=stamp;self.result_rows=[];self.results.setRowCount(0);self.verified_report=None;self.verified_root=None
                    self.report.setHtml(ui('<p>Отчёт появится после committed CHECK. Настройки по CHECK не подбираются.</p>'))
            if self.report_error:self.summary.setText(self.summary.text()+'\n'+self.report_error)
        except Exception as e:self.summary.setText(ui('Состояние не прочитано: ')+diagnostic(e))
        self.update_actions()
    def open_viewer(self):
        row=self.selected_result()
        if not self.run or not row:return
        root=self.run
        def verify():
            from .xy_check import read_report
            value=read_report(root/'check-report.json')
            selected=next(r for r in value['rows'] if r['scene_id']==row['scene_id'] and r['target']==row['target'])
            return value,selected
        def show(result):
            value,row=result;self.viewer=XYViewer(self.viewer_rows(row,value,root),self);self.viewer.show()
        self.execute(verify,show)
    def viewer_rows(self,row,report,root=None):
        root=root or self.run
        return [(root,row)]+[(root,b) for b in report.get('base_rows',[]) if b['scene_id']==row['scene_id'] and b['target']==row['target']]
    def compare_3d(self):
        selected=self.selected_result()
        if not self.run or not selected:return
        path,_=QFileDialog.getOpenFileName(self,ui('Принятые завершённые3D маски'),str(self.root_directory() or self.run or Path.home()),ui('Приём (operation-acceptance.json)'))
        if not path:return
        root=self.run
        def verify():
            from .xy_check import read_report
            from .xy_compare import project_3d
            value=read_report(root/'check-report.json');row=next(r for r in value['rows'] if r['scene_id']==selected['scene_id'] and r['target']==selected['target'])
            return self.viewer_rows(row,value,root)+[(root,project_3d(root,row,path))]
        self.execute(verify,self.show_comparison)
    def show_comparison(self,rows):self.viewer=XYViewer(rows,self);self.viewer.show()
    def compare_result(self):
        selected=self.selected_result()
        if not self.run or not selected:return
        path,_=QFileDialog.getOpenFileName(self,ui('Другой XY CHECK отчёт'),str(self.root_directory() or self.run or Path.home()),ui('XY отчёт (check-report.json)'))
        if not path:return
        root=self.run
        def verify():
            from .xy_check import read_report
            from .xy_compare import same_grid
            value=read_report(root/'check-report.json');other=read_report(Path(path))
            require(other['project_id']==value['project_id'],'XY_COMPARE_PROJECT',ui('Другой biological project.'))
            row=next(r for r in value['rows'] if r['scene_id']==selected['scene_id'] and r['target']==selected['target'])
            matches=[r for r in other['rows'] if r['scene_id']==row['scene_id'] and r['target']==row['target']]
            require(len(matches)==1,'XY_COMPARE_GT',ui('Нет той же сцены/канала/GT.'))
            pair=(Path(path).parent,matches[0]);same_grid((root,row),pair)
            return self.viewer_rows(row,value,root)+[pair]
        self.execute(verify,self.show_comparison)
    def shutdown_ready(self):
        self.closing=True
        if self.receiver and self.receiver.isRunning():self.receiver.cancelled.set();return False
        if self.task and self.task.isRunning():return False
        if self.status_task and self.status_task.isRunning():return False
        if self.report_task and self.report_task.isRunning():return False
        self.timer.stop();return True

class XYViewer(QDialog):
    def __init__(self,rows,parent=None):
        super().__init__(parent);self.setAttribute(Qt.WA_DeleteOnClose,True);self.setWindowTitle(ui('COMPASS ·XY маски / GT ·один acquired Z'));self.resize(1180,760);self.rows=rows;self.arrays=[];self.canvases=[];self.selected_ids={}
        prefix=ui('Искусственные данные · проверка маршрута; Cellpose не выполнялся.\n') if rows[0][1]['environment_kind']=='SYNTHETIC' else ui('Обработанный W; GT подготовлена на обработанном виде.\n')
        layout=QVBoxLayout(self);note=QLabel(prefix+ui('M — маски; G — GT; [ / ] — слой; щелчок — выбрать 2D объект. IDs разных Z не связываются.'));note.setWordWrap(True);layout.addWidget(note)
        actions=QHBoxLayout();self.masks=QCheckBox(ui('Маски ·M'));self.masks.setChecked(True);self.gt=QCheckBox('GT ·G');self.gt.setChecked(True);actions.addWidget(self.masks);actions.addWidget(self.gt);layout.addLayout(actions)
        views=QHBoxLayout();layout.addLayout(views,1)
        from .xy_compare import same_grid
        for other in rows[1:]:same_grid(rows[0],other)
        for root,row in rows:
            folder=Path(root)/row['relative_directory'];path=folder/'preview.npz';require(file_hash(path)==row['files']['preview.npz'],'XY_PREVIEW_CHANGED',ui('Изменён preview.'))
            with np.load(path,allow_pickle=False) as a:data={k:a[k] for k in a.files}
            title=ui('Исходная модель ·тот же W') if row.get('variant')=='BASE' else ui('Срезы готовых 3D масок') if row.get('variant')=='PROJECTED_3D' else ui('100 эпох') if row['mode']==FIXED else ui('Адаптивное')
            score=lambda v:ui('нет оценки') if v is None else f'{v*100:.2f}%'
            self.arrays.append(data);column=QVBoxLayout();label=QLabel(title+' · '+row['scene_name']+' · '+NAMES[row['target']]+'\nAP50 '+score(row['metrics']['AP50'])+' · AP75 '+score(row['metrics']['AP75'])+ui(' · по 9 XY'));label.setWordWrap(True);column.addWidget(label)
            canvas=Canvas();canvas.selected.connect(lambda x,y,i=len(self.canvases):self.select(i,x,y));self.canvases.append(canvas);column.addWidget(canvas,1);views.addLayout(column)
        self.z=QSlider(Qt.Horizontal);self.z.setRange(0,len(self.arrays[0]['image'])-1);layout.addWidget(self.z);self.position=QLabel();layout.addWidget(self.position);self.object=QLabel(ui('Объект не выбран.'));self.object.setWordWrap(True);layout.addWidget(self.object)
        self.contrast=QSlider(Qt.Horizontal);self.contrast.setRange(20,300);self.contrast.setValue(100);actions.addWidget(QLabel(ui('Общий контраст')));actions.addWidget(self.contrast);self.contrast.valueChanged.connect(self.render)
        self.z.valueChanged.connect(self.change_plane);self.masks.toggled.connect(self.render);self.gt.toggled.connect(self.render)
        for key,fn in [('M',self.masks.toggle),('G',self.gt.toggle),('[',lambda:self.z.setValue(self.z.value()-1)),(']',lambda:self.z.setValue(self.z.value()+1))]:QShortcut(QKeySequence(key),self,activated=fn)
        self.render()
    def change_plane(self,*_):self.selected_ids={};self.object.setText(ui('Объект не выбран.'));self.render()
    def select(self,index,x,y):
        a=self.arrays[index];z=self.z.value();label=int(a['labels'][z,y,x]);self.selected_ids={index:label}
        matches=self.rows[index][1]['metrics']['planes'][z]['metrics']['AP50']['matches']
        gt=next((v['GT_id'] for v in matches if v['prediction_id']==label),None)
        if gt is not None:
            for i,(_,row) in enumerate(self.rows):
                other=row['metrics']['planes'][z]['metrics']['AP50']['matches']
                p=next((v['prediction_id'] for v in other if v['GT_id']==gt),None)
                if p is not None:self.selected_ids[i]=p
        spacing=self.rows[index][1]['geometry']['spacing_zyx_um'];area=float(np.count_nonzero(a['labels'][z]==label)*spacing[1]*spacing[2]) if label else None
        self.object.setText(ui('Фон') if not label else ui('2D ID {0} ·source Z {1} ·площадь {2:.3f} µm². Это сечение объекта.', (label), (self.rows[index][1]['geometry']['source_z'][z]), (area)));self.render()
    def render(self,*_):
        if not self.arrays or not self.rows:return
        z=self.z.value();self.position.setText('Source Z '+str(self.rows[0][1]['geometry']['source_z'][z]))
        for i,(canvas,a) in enumerate(zip(self.canvases,self.arrays)):
            plane=np.clip(a['image'][z]*self.contrast.value()/100,0,1);rgb=np.repeat((plane*255).astype(np.uint8)[...,None],3,axis=-1)
            labels=a['labels'][z];gt=a['truth'][z]
            if self.masks.isChecked():
                mask=labels>0;rgb[mask]=(rgb[mask].astype(np.float32)*.45+np.asarray([30,200,130])*.55).astype(np.uint8)
            if self.gt.isChecked():
                padded=np.pad(gt,1);edge=(gt>0)&((gt!=padded[:-2,1:-1])|(gt!=padded[2:,1:-1])|(gt!=padded[1:-1,:-2])|(gt!=padded[1:-1,2:]));rgb[edge]=[255,190,30]
            selected=self.selected_ids.get(i)
            if selected and self.masks.isChecked():rgb[labels==selected]=[255,80,100]
            canvas.shape=plane.shape;q=QImage(rgb.data,rgb.shape[1],rgb.shape[0],rgb.strides[0],QImage.Format_RGB888).copy()
            canvas.setPixmap(QPixmap.fromImage(q).scaled(canvas.size(),Qt.KeepAspectRatio,Qt.SmoothTransformation))
    def resizeEvent(self,event):super().resizeEvent(event);self.render()

    def closeEvent(self,event):
        self.setEnabled(False);self.arrays.clear();self.canvases.clear();self.rows=[]
        super().closeEvent(event)
