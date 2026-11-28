"""Ubuntu client for server identity, two typed jobs and their durable results."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic
import json,os,threading
from pathlib import Path
from PySide6.QtCore import QThread,Signal,QTimer,Qt
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView, QScrollArea, QApplication
from .qt_text import QDialog, QFormLayout, QLabel, QLineEdit, QPushButton, QComboBox, QSpinBox, QFileDialog, QPlainTextEdit, QTableWidget, QTableWidgetItem, QProgressBar, QTabWidget, QWidget, QListWidget, QListWidgetItem, QCheckBox
from .core import atomic_json
from .remote_contracts import RemoteError,new_id,read_json,require,digest
from .remote_client import Client
from .operation_progress import TRAINING
from .operation_progress_ui import OperationProgress,TARGET_NAMES
from .operation_ui_text import ENVIRONMENTS, OPERATIONS, STATES, caption, problem_text
from .remote_connection import Tunnel

def metric_text(value):return ui('Нет оценки') if value is None else f'{value:.2f}'

class RemoteTask(QThread):
    success=Signal(object);failed=Signal(object);progress=Signal(int,int,object)
    def __init__(self,fn,parent):super().__init__(parent);self.fn=fn;self.cancelled=threading.Event()
    def report(self,done,total,message):
        if self.cancelled.is_set():raise RemoteError('CLIENT_TRANSFER_STOPPED',ui('Передача остановлена; проверенные части сохранены.'))
        self.progress.emit(min(1000,int(done*1000/max(1,total))),1000,message)
    def run(self):
        try:self.success.emit(self.fn(self.report))
        except Exception as error:self.failed.emit(error)

class ReceiveTask(QThread):
    success=Signal(object);failed=Signal(object);progress=Signal(object)
    def __init__(self,fn,parent):super().__init__(parent);self.fn=fn;self.cancelled=threading.Event()
    def run(self):
        try:self.success.emit(self.fn(self.progress.emit,self.cancelled))
        except Exception as error:self.failed.emit(error)

class RemoteJobsDialog(QDialog):
    def __init__(self,parent=None,*,source_provider=None,detach_source=None,profile_path=None):
        super().__init__(parent);self.setWindowTitle(ui('COMPASS · Сервер и тяжёлые задания'));self.resize(1120,800)
        self.source_provider=source_provider;self.detach_source=detach_source;self.source=None;self.client=None;self.tunnel=None
        self.task=None;self.receive_task=None;self.jobs_data=[];self.closing=False;self.migration=None;self.focus_job_id=None
        self.jobs_observed_at=0
        self.jobs_cached=False
        self.progress_page_job=None;self.progress_after=-1
        self.profile_metadata={}
        self.receive_queue=[];self.receive_hold=False;self.receive_key=None;self.receive_target=None;self.model_observed={};self.recovery_seen=set()
        self.receive_views={}
        from .operation_history import default_cache
        self.cache=default_cache();self.cache.mkdir(parents=True,exist_ok=True);os.chmod(self.cache,0o700)
        outer=QVBoxLayout(self);self.banner=QLabel(ui('Сервер ещё не выбран. Локальное обучение не запускается.'));self.banner.setWordWrap(True)
        self.banner.setStyleSheet('padding:10px;background:#eaf1fa;color:#172c46;font-weight:600');outer.addWidget(self.banner)
        self.tabs=QTabWidget();outer.addWidget(self.tabs,1)
        connection=QWidget();layout=QVBoxLayout(connection);scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setWidget(connection);self.tabs.addTab(scroll,ui('1 · Подключение'))
        note=QLabel(ui('Добавьте сервер один раз, затем выбирайте его из списка и подключайтесь. Вычисления запускаются отдельно во вкладке «Проект и задания».'));note.setWordWrap(True);layout.addWidget(note)
        row=QHBoxLayout();self.server_choices=QComboBox();self.add_server=QPushButton(ui('Добавить сервер…'))
        row.addWidget(self.server_choices,1);row.addWidget(self.add_server);layout.addLayout(row)
        self.server_card=QLabel(ui('Выберите сохранённый сервер или добавьте новый.'));self.server_card.setWordWrap(True);layout.addWidget(self.server_card)
        row=QHBoxLayout();self.open_profile=QPushButton(ui('Открыть профиль…'));self.save_profile=QPushButton(ui('Сохранить профиль…'))
        row.addWidget(self.open_profile);row.addWidget(self.save_profile);row.addStretch();layout.addLayout(row)
        self.connection_details=QPushButton(ui('Показать настройки подключения'));layout.addWidget(self.connection_details)
        self.advanced=QWidget();form=QFormLayout(self.advanced);layout.addWidget(self.advanced);self.advanced.setVisible(False)
        self.connection_details.clicked.connect(lambda:self.advanced.setVisible(not self.advanced.isVisible()))
        self.mode=QComboBox();self.mode.addItems([ui('SSH · реальный сервер'),ui('Локальный проверочный сервер')])
        self.host=QLineEdit();self.user=QLineEdit();self.port=QSpinBox();self.port.setRange(1,65535);self.port.setValue(22)
        self.api_port=QSpinBox();self.api_port.setRange(1,65535);self.api_port.setValue(8765)
        self.url=QLineEdit('http://127.0.0.1:8765');self.token_file=QLineEdit();self.known_hosts=QLineEdit(str(Path.home()/'.ssh/known_hosts'))
        self.fingerprint=QLineEdit();self.identity_file=QLineEdit();self.expected_server=QLineEdit();self.expected_workspace=QLineEdit()
        self.expected_server.setPlaceholderText(ui('Привяжется после явной проверки'));self.expected_workspace.setPlaceholderText(ui('Проверенный workspace'))
        for title,widget in [(ui('Соединение'),self.mode),(ui('Сервер / SSH host'),self.host),(ui('Пользователь SSH'),self.user),(ui('Порт SSH'),self.port),
                             (ui('API-порт сервера'),self.api_port),(ui('Адрес локального туннеля / теста'),self.url),(ui('Файл токена приложения'),self.token_file),
                             (ui('Файл known_hosts'),self.known_hosts),(ui('Проверенный fingerprint SSH'),self.fingerprint),
                             (ui('SSH identity file (необязательно)'),self.identity_file),('Server ID',self.expected_server),('Workspace ID',self.expected_workspace)]:form.addRow(title,widget)
        row=QHBoxLayout();self.connect_button=QPushButton(ui('Подключиться'));self.disconnect_button=QPushButton(ui('Отключиться'));self.unlock_button=QPushButton(ui('Разблокировать ключ'))
        self.bind_button=QPushButton(ui('Привязать проверенный сервер'));self.bind_button.setEnabled(False)
        for button in (self.connect_button,self.disconnect_button,self.unlock_button,self.bind_button):row.addWidget(button)
        layout.addLayout(row)
        self.observe_only=QCheckBox(ui('Только наблюдать · можно подключить работающую старую версию'));layout.addWidget(self.observe_only)
        self.identity_details=QPushButton(ui('Подробности соединения'));layout.addWidget(self.identity_details)
        self.identity_view=QPlainTextEdit();self.identity_view.setReadOnly(True);self.identity_view.setVisible(False);layout.addWidget(self.identity_view)
        self.identity_details.clicked.connect(lambda:self.identity_view.setVisible(not self.identity_view.isVisible()))
        layout.addStretch()
        inputs=QWidget();layout=QVBoxLayout(inputs);inputs_scroll=QScrollArea();inputs_scroll.setWidgetResizable(True);inputs_scroll.setWidget(inputs);self.tabs.addTab(inputs_scroll,ui('2 · Проект и задания'))
        row=QHBoxLayout();self.projects=QComboBox();self.refresh_projects=QPushButton(ui('Обновить проекты'));row.addWidget(self.projects,1);row.addWidget(self.refresh_projects);layout.addLayout(row)
        row=QHBoxLayout();self.migrate=QPushButton(ui('Перенести текущий проект на сервер'));self.reconcile_migration=QPushButton(ui('Сверить исходный перенос'));self.test_project=QPushButton(ui('Создать тестовый проект'))
        for w in (self.migrate,self.reconcile_migration,self.test_project):row.addWidget(w)
        layout.addLayout(row)
        self.project_note=QLabel(ui('В remote mode сервер — единственный writer. Локальная копия сохраняется как архив для чтения.'))
        self.project_note.setWordWrap(True);layout.addWidget(self.project_note)
        form=QFormLayout();self.inputs_form=form;layout.addLayout(form);self.profiles=QComboBox();self.scope=QComboBox();self.scope.addItems([ui('Текущая сцена'),ui('Выбранные сцены'),ui('Все зарегистрированные сцены')]);self.scope.setCurrentIndex(2)
        self.scene_choices=QListWidget();self.scene_choices.setMaximumHeight(130);self.scene_choices.setVisible(False);self._scene_project=None
        self.scoring_profile=QLineEdit();self.training_manifest=QLineEdit();self.base_weights=QLineEdit()
        self.seed=QSpinBox();self.seed.setRange(0,2**31-4097);self.seed.setValue(42)
        self.hours=QSpinBox();self.hours.setRange(1,168);self.hours.setValue(24)
        form.addRow(ui('Профиль вычислений'),self.profiles);form.addRow(ui('Оценка пригодности'),self.scope)
        form.addRow(self.scene_choices);self.scope.currentIndexChanged.connect(lambda index:self.scene_choices.setVisible(index==1))
        for title,edit in [(ui('Frozen FULL8-профиль'),self.scoring_profile),(ui('Манифест двух TRAIN'),self.training_manifest),(ui('Исходные веса cpsam_v2'),self.base_weights)]:
            row=QHBoxLayout();row.addWidget(edit);button=QPushButton(ui('Выбрать…'));button.clicked.connect(lambda checked=False,e=edit:self.choose_file(e));row.addWidget(button);form.addRow(title,row)
        self.training_mode=QComboBox();self.training_mode.addItem(ui('Фиксированные 50 эпох'),'FINETUNE_FIXED_50');self.training_mode.addItem(ui('Адаптивное обучение по двум TRAIN'),'FINETUNE_ADAPTIVE');form.addRow(ui('Режим обучения'),self.training_mode)
        self.validation_profile=QLineEdit();self.validation_profile.setReadOnly(True);self.validation_profile.setPlaceholderText(ui('Автоматически из проекта перед отправкой'));form.addRow(ui('Настройки 3D-проверки TRAIN'),self.validation_profile)
        self.training_mode.currentIndexChanged.connect(self.update_actions)
        form.addRow(ui('Seed обучения'),self.seed);form.addRow(ui('Лимит задания, часов'),self.hours)
        self.application_manifest=QLineEdit();row=QHBoxLayout();row.addWidget(self.application_manifest);button=QPushButton(ui('Выбрать…'));button.clicked.connect(lambda:self.choose_file(self.application_manifest));row.addWidget(button)
        self.application_row=form.rowCount();form.addRow(ui('Подготовленный 3D-пакет проекта'),row)
        self.freeze_adaptive=QPushButton(ui('Подготовить настройки TRAIN из проекта'));self.freeze_adaptive.clicked.connect(self.freeze_adaptive_profile);layout.addWidget(self.freeze_adaptive)
        self.adaptive_profile_note=QLabel(ui('Для адаптивного обучения настройки рассчитываются автоматически по двум TRAIN текущего проекта.'));self.adaptive_profile_note.setWordWrap(True);layout.addWidget(self.adaptive_profile_note)
        self.auto_receive=QCheckBox(ui('Получать готовые маски сразу после запуска сегментации'));self.auto_receive.setChecked(True);layout.addWidget(self.auto_receive)
        self.auto_receive_scores=QCheckBox(ui('Получать проверенный отчёт пригодности автоматически'));self.auto_receive_scores.setChecked(True);layout.addWidget(self.auto_receive_scores)
        self.auto_receive_models=QCheckBox(ui('Автоматически получать и подключать финальные модели дообучения'));self.auto_receive_models.setChecked(True);layout.addWidget(self.auto_receive_models)
        row=QHBoxLayout();self.receive_directory=QLineEdit(str(Path.home()/'Documents/COMPASS-results'))
        self.receive_choose=QPushButton(ui('Папка результатов…'));row.addWidget(self.receive_directory,1);row.addWidget(self.receive_choose);layout.addLayout(row)
        self.auto_receive_note=QLabel(ui('По умолчанию 4 потока. Модели проверяются по каждому каналу; набор для применения готов после получения всех трёх. Пауза передачи не останавливает GPU.'))
        self.auto_receive_note.setWordWrap(True);layout.addWidget(self.auto_receive_note)
        self.receive_choose.clicked.connect(self.choose_receive_directory)
        self.use_pool=QCheckBox(ui('Распределять новые задания по выбранным доступным картам'));self.use_pool.setChecked(True);layout.addWidget(self.use_pool)
        self.application_prepare=QPushButton(ui('Подготовить 3D-пакет заранее на CPU…'));layout.addWidget(self.application_prepare)
        self.recipe=QLabel(ui('Реальный режим: FULL8 / RANK3; обучение — два TRAIN, 50 эпох, batch 1, три канала последовательно. CHECK не обучается.'))
        self.recipe.setWordWrap(True);layout.addWidget(self.recipe)
        row=QHBoxLayout();self.score_button=QPushButton(ui('Оценить пригодность на сервере'));self.train_button=QPushButton(ui('Дообучить три канала на сервере'))
        self.apply_button=QPushButton(ui('Сегментировать весь проект в 3D'))
        row.addWidget(self.score_button);row.addWidget(self.train_button);row.addWidget(self.apply_button);layout.addLayout(row);layout.addStretch()
        jobs=QWidget();layout=QVBoxLayout(jobs);jobs_scroll=QScrollArea();jobs_scroll.setWidgetResizable(True);jobs_scroll.setWidget(jobs);self.tabs.addTab(jobs_scroll,ui('3 · Очередь и результаты'))
        row=QHBoxLayout();self.refresh_jobs=QPushButton(ui('Обновить'));self.pause=QPushButton(ui('Остановить с сохранением'));self.resume=QPushButton(ui('Продолжить'));self.cancel=QPushButton(ui('Отменить'));self.export=QPushButton(ui('Скачать результаты…'));self.reconcile_button=QPushButton(ui('Сверить исходную команду'))
        for w in (self.refresh_jobs,self.reconcile_button):row.addWidget(w)
        row.addStretch();layout.addLayout(row);row=QHBoxLayout()
        for w in (self.pause,self.resume,self.cancel,self.export):row.addWidget(w)
        layout.addLayout(row)
        self.jobs=QTableWidget(0,7);self.jobs.setHorizontalHeaderLabels([ui('Задание'),ui('Операция'),ui('Среда'),ui('Состояние'),ui('Выполнено'),ui('Сохранено'),ui('Причина')])
        self.jobs.setMaximumHeight(240);self.jobs.setMinimumHeight(90);self.jobs.setSelectionBehavior(QTableWidget.SelectRows);self.jobs.setSelectionMode(QTableWidget.SingleSelection);self.jobs.setEditTriggers(QTableWidget.NoEditTriggers)
        self.jobs.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);self.jobs.horizontalHeader().setStretchLastSection(True);layout.addWidget(self.jobs,1)
        self.open_result=QPushButton(ui('Открыть принятый результат…'));self.open_result.clicked.connect(self.open_operation_result);layout.addWidget(self.open_result)
        self.job_summary=QLabel(ui('Выберите задание в очереди.'));self.job_summary.setWordWrap(True);self.job_summary.setTextFormat(Qt.PlainText);layout.addWidget(self.job_summary)
        self.detail_button=QPushButton(ui('Технические сведения о задании'))
        self.detail_button.setCheckable(True);self.detail_button.setEnabled(False);layout.addWidget(self.detail_button)
        self.result_view=QPlainTextEdit()
        self.result_view.setReadOnly(True);self.result_view.setMaximumHeight(145);self.result_view.hide()
        layout.addWidget(self.result_view)
        self.compute_card=OperationProgress();layout.addWidget(self.compute_card)
        self.progress_next=QPushButton(ui('Следующая страница единиц'));self.progress_next.clicked.connect(self.next_progress_page);layout.addWidget(self.progress_next)
        self.receive_context=QLabel(ui('Выберите партию для просмотра получения.'));self.receive_context.setWordWrap(True);layout.addWidget(self.receive_context)
        row=QHBoxLayout();self.receive_button=QPushButton(ui('Получать готовые результаты…'));self.receive_stop=QPushButton(ui('Приостановить передачу'))
        self.receive_workers=QSpinBox();self.receive_workers.setRange(1,8);self.receive_workers.setValue(4)
        self.receive_profile=QComboBox();self.receive_profile.addItem(ui('Маски, таблицы и отчёты'),'RESULTS');self.receive_profile.addItem(ui('Полный набор с диагностикой'),'FULL')
        row.addWidget(self.receive_button);row.addWidget(self.receive_stop);row.addWidget(QLabel(ui('Потоков')));row.addWidget(self.receive_workers);row.addWidget(self.receive_profile,1);layout.addLayout(row)
        self.receive_bar=QProgressBar();self.receive_bar.setRange(0,1000);self.receive_bar.setFormat(ui('%p% уже готовых данных'));layout.addWidget(self.receive_bar)
        self.receive_units_bar=QProgressBar();self.receive_units_bar.setRange(0,1000);self.receive_units_bar.setFormat(ui('Вся партия: ещё нет сведений'));layout.addWidget(self.receive_units_bar)
        self.receive_status=QLabel(ui('Получение на этом компьютере ещё не подключено. О прогрессе внешнего получателя сведений нет.'));self.receive_status.setWordWrap(True);self.receive_status.setTextFormat(Qt.PlainText);layout.addWidget(self.receive_status)
        self.models_status=QLabel(ui('Дообученные модели ещё не получены.'));self.models_status.setWordWrap(True);layout.addWidget(self.models_status)
        row=QHBoxLayout();self.model_sets=QComboBox();self.model_sets.addItem(ui('Полный набор моделей ещё не принят'),None)
        self.use_models=QPushButton(ui('Использовать модели для 3D-пакета…'));row.addWidget(self.model_sets,1);row.addWidget(self.use_models);layout.addLayout(row)
        self.use_models.clicked.connect(self.prepare_application)
        self.rating_view=QTableWidget(0,6);self.rating_view.setHorizontalHeaderLabels([ui('Сцена'),ui('Канал'),'Full · Q3','Window · H3',ui('Плоскости'),ui('Область результата')])
        self.rating_view.setEditTriggers(QTableWidget.NoEditTriggers);self.rating_view.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);self.rating_view.horizontalHeader().setStretchLastSection(True)
        self.rating_view.setVisible(False);layout.addWidget(self.rating_view,1)
        resources=QWidget();res=QVBoxLayout(resources);self.tabs.addTab(resources,ui('4 · Карты и следующая аренда'))
        self.pool_note=QLabel(ui('После подключения выберите карты для новых партий. Идущие задания сохраняют своё назначение.'));self.pool_note.setWordWrap(True);res.addWidget(self.pool_note)
        self.gpu_choices=QListWidget();res.addWidget(self.gpu_choices)
        self.prepare_note=QLabel(ui('Среда и данные подготавливаются заранее. Готовые файлы переиспользуются после проверки. Новые версии устанавливаются после завершения текущих заданий.'));self.prepare_note.setWordWrap(True);res.addWidget(self.prepare_note)
        self.handoff_note=QLabel(ui('Перенос доступен после подтверждённой остановки заданий. Он закрывает запись у источника; на получателе очередь остаётся на паузе.'));self.handoff_note.setWordWrap(True);res.addWidget(self.handoff_note)
        row=QHBoxLayout();self.handoff_export=QPushButton(ui('Сохранить перенос для другого сервера…'));self.handoff_import=QPushButton(ui('Восстановить подготовленный перенос…'));row.addWidget(self.handoff_export);row.addWidget(self.handoff_import);res.addLayout(row)
        from .comparison_ui import ComparisonPage
        self.comparison=ComparisonPage();self.tabs.addTab(self.comparison,ui('5 · Проверка A/B/C'))
        from .xy_ui import XYTrainingPage
        self.xy=XYTrainingPage();self.xy.execution.setCurrentIndex(1);self.xy.failed.connect(self.failed);self.tabs.addTab(self.xy,ui('6 · 2D XY ·обучение / CHECK'));self.xy_context_identity=None
        self.comparison.prepare.clicked.connect(self.prepare_comparison);self.comparison.submit.clicked.connect(lambda:self.submit('COMPARE_ABC'))
        self.comparison.model_choose.clicked.connect(lambda:self.choose_file(self.comparison.models));self.comparison.packet_choose.clicked.connect(lambda:self.choose_file(self.comparison.packet))
        self.comparison.legacy_choose.clicked.connect(lambda:self.choose_file(self.comparison.legacy_profile))
        self.comparison.raw_choose.clicked.connect(self.choose_comparison_raw);self.comparison.open.clicked.connect(self.open_operation_result)
        self.pool_identity=None;self.use_pool.toggled.connect(self.update_actions);self.gpu_choices.itemChanged.connect(self.update_actions)
        self.detail_button.toggled.connect(self.result_view.setVisible)
        self.progress=QProgressBar();self.progress.setRange(0,1000);self.progress.setFormat(ui('Передача входов · %p%'));outer.addWidget(self.progress)
        self.status=QLabel(ui('Ожидание подключения.'));self.status.setWordWrap(True);outer.addWidget(self.status)
        self.open_profile.clicked.connect(self.load_profile);self.save_profile.clicked.connect(self.write_profile);self.connect_button.clicked.connect(self.connect_server);self.bind_button.clicked.connect(self.bind_server)
        self.add_server.clicked.connect(self.add_server_wizard);self.server_choices.currentIndexChanged.connect(self.select_saved_server)
        self.disconnect_button.clicked.connect(self.disconnect_server);self.unlock_button.clicked.connect(self.unlock_server_key)
        self.refresh_server_choices()
        self.refresh_projects.clicked.connect(self.load_projects);self.projects.currentIndexChanged.connect(self.update_actions);self.profiles.currentIndexChanged.connect(self.update_actions)
        self.test_project.clicked.connect(self.create_test_project);self.migrate.clicked.connect(self.migrate_project);self.reconcile_migration.clicked.connect(self.reconcile_project)
        self.score_button.clicked.connect(lambda:self.submit('SUITABILITY_RANK3'));self.train_button.clicked.connect(lambda:self.submit('FINETUNE_FIXED_50'))
        self.apply_button.clicked.connect(lambda:self.submit('APPLY_PROJECT_3D'))
        self.application_prepare.clicked.connect(self.prepare_application)
        self.handoff_export.clicked.connect(self.save_handoff);self.handoff_import.clicked.connect(self.restore_handoff)
        self.refresh_jobs.clicked.connect(lambda:(self.recovery_seen.clear(),self.poll_jobs()));self.jobs.itemSelectionChanged.connect(self.show_job)
        self.receive_button.clicked.connect(lambda:self.start_receive(watch=True));self.receive_stop.clicked.connect(self.pause_receive)
        self.pause.clicked.connect(lambda:self.control('PAUSE'));self.resume.clicked.connect(lambda:self.control('RESUME'));self.cancel.clicked.connect(lambda:self.control('CANCEL'));self.export.clicked.connect(self.export_result)
        self.timer=QTimer(self);self.timer.setInterval(2000);self.timer.timeout.connect(lambda:self.poll_jobs(background=True));self.timer.start()
        self.tabs.currentChanged.connect(lambda index:self.poll_jobs() if index==2 else None)
        self.reconcile_button.clicked.connect(self.reconcile_commands)
        self.model_sets.currentIndexChanged.connect(self.update_actions)
        if self.source_provider:
            try:
                self.source=self.source_provider()
                self.training_manifest.setText(self.source.get('training_manifest',''));self.base_weights.setText(self.source.get('checkpoint',''))
                marker=Path(self.source['directory'])/'.remote-authority.json'
                if marker.exists():self.migration=dict(marker=marker,state=read_json(marker))
            except Exception:pass
        if profile_path:
            try:self.apply_profile(read_json(profile_path))
            except Exception as error:self.failed(error)
        self.update_actions()

    def choose_file(self,edit):
        p,_=QFileDialog.getOpenFileName(self,ui('Выберите файл'),edit.text())
        if p:edit.setText(p)
    def configuration(self):
        return dict(self.profile_metadata,mode='SSH' if self.mode.currentIndex()==0 else 'LOOPBACK_TEST',url=self.url.text(),token_file=self.token_file.text(),
            expected_server=self.expected_server.text() or None,expected_workspace=self.expected_workspace.text() or None,
            receiving=dict(automatic=self.auto_receive.isChecked(),training_models_automatic=self.auto_receive_models.isChecked(),directory=self.receive_directory.text(),workers=self.receive_workers.value(),profile=self.receive_profile.currentData()),
            ssh=dict(host=self.host.text(),user=self.user.text(),ssh_port=self.port.value(),api_port=self.api_port.value(),known_hosts=self.known_hosts.text(),host_key_fingerprint=self.fingerprint.text(),identity_file=self.identity_file.text()))
    def apply_profile(self,value):
        self.profile_metadata={k:value[k] for k in ('schema','profile_id','name') if k in value}
        self.mode.setCurrentIndex(0 if value['mode']=='SSH' else 1);self.url.setText(value.get('url','http://127.0.0.1:8765'))
        self.token_file.setText(value.get('token_file',''));self.expected_server.setText(value.get('expected_server') or '');self.expected_workspace.setText(value.get('expected_workspace') or '')
        for name,widget in [('host',self.host),('user',self.user),('known_hosts',self.known_hosts),('host_key_fingerprint',self.fingerprint),('identity_file',self.identity_file)]:widget.setText(value.get('ssh',{}).get(name,''))
        self.port.setValue(value.get('ssh',{}).get('ssh_port',22));self.api_port.setValue(value.get('ssh',{}).get('api_port',8765))
        receiving=value.get('receiving')
        if receiving is not None:
            require(isinstance(receiving,dict) and type(receiving.get('automatic')) is bool
                    and isinstance(receiving.get('directory'),str) and type(receiving.get('workers')) is int
                    and 1<=receiving['workers']<=8 and receiving.get('profile') in ('RESULTS','FULL'),
                    'RECEIVE_PREFERENCES',ui('Некорректные настройки получения в профиле.'))
            require(type(receiving.get('training_models_automatic',True)) is bool,'RECEIVE_PREFERENCES',ui('Некорректная настройка автоматического возврата моделей.'))
            self.auto_receive.setChecked(receiving['automatic']);self.receive_directory.setText(receiving['directory'])
            self.auto_receive_models.setChecked(receiving.get('training_models_automatic',True))
            self.receive_workers.setValue(receiving['workers']);self.receive_profile.setCurrentIndex(self.receive_profile.findData(receiving['profile']))
        self.show_offline_cache()
        self.show_server_card()
        self.update_actions()
    def show_server_card(self):
        name=self.profile_metadata.get('name') or self.host.text() or ui('Сервер ещё не выбран')
        address=self.user.text()+'@'+self.host.text() if self.host.text() else ''
        state=ui('Подключён') if self.client and self.client.online else ui('Отключён')
        if self.client and self.client.online and self.client.snapshot:
            state+=' · COMPASS '+self.client.snapshot.get('application_build','')+ui(' · версия проверена')
        if self.host.text() and not self.token_file.text():state=ui('SSH настроен · подключение COMPASS ещё не настроено')
        self.server_card.setText(name+(' · '+address if address else '')+'\n'+state)
    def refresh_server_choices(self,selected=None):
        from .server_setup import saved_profiles
        self.server_choices.blockSignals(True);self.server_choices.clear();self.server_choices.addItem(ui('Выберите сохранённый сервер…'),None)
        for path,value in saved_profiles():
            self.server_choices.addItem(value.get('name',path.parent.name)+' · '+value.get('ssh',{}).get('host',''),str(path))
        if selected:
            self.server_choices.setCurrentIndex(max(0,self.server_choices.findData(str(selected))))
        self.server_choices.blockSignals(False)
    def select_saved_server(self):
        path=self.server_choices.currentData()
        if not path or self.task or self.receive_task:return
        try:
            self.disconnect_server();self.apply_profile(read_json(path));self.status.setText(ui('Сервер выбран. Нажмите «Подключиться».'))
        except Exception as error:self.failed(error)
    def add_server_wizard(self):
        if self.task or self.receive_task:return
        from .server_wizard import AddServerWizard
        wizard=AddServerWizard(self)
        if wizard.exec()==QDialog.Accepted:
            self.disconnect_server();self.apply_profile(wizard.profile);self.refresh_server_choices(wizard.profile_path)
            self.status.setText(ui('Сервер сохранён. Нажмите «Подключиться».') if wizard.profile['token_file'] else ui('SSH сохранён. Настройте доступ к COMPASS через мастер, когда сервер будет готов.'))
        wizard.deleteLater()
    def disconnect_server(self):
        if self.task or self.receive_task:return
        if self.client:self.client.online=False
        self.jobs_cached=True
        if self.tunnel:self.tunnel.close();self.tunnel=None
        self.bind_button.setEnabled(False);self.banner.setText(ui('Соединение закрыто. Серверные задания не останавливались.'))
        self.show_server_card();self.show_job()
    def unlock_server_key(self):
        from .server_setup import SetupSession
        path=self.identity_file.text().strip()
        if not path:self.failed(RemoteError('SSH_PUBLIC_KEY',ui('Сначала выберите ключ в настройках подключения.')));return
        def work(progress):
            session=SetupSession()
            try:return session.unlock(path)
            finally:session.close()
        self.run_task(work,lambda _:self.status.setText(ui('Ключ разблокирован для текущего сеанса. Нажмите «Подключиться».')))
    def show_offline_cache(self):
        cfg=self.configuration();last=self.cache/'last_snapshot.json'
        if not cfg['expected_server'] or not cfg['expected_workspace'] or not last.exists():return
        snap=read_json(last)
        if snap.get('server_id')!=cfg['expected_server'] or snap.get('workspace_id')!=cfg['expected_workspace']:return
        self.client=Client(cfg['url'],'',self.cache,expected_server=cfg['expected_server'],expected_workspace=cfg['expected_workspace']);self.client.snapshot=snap
        self.profiles.clear()
        for profile in snap.get('profiles',[]):self.profiles.addItem(profile.get('title',profile['id']),profile)
        cached=self.client.cached_view('/v1/projects')
        if cached:
            self.projects.clear()
            for p in cached['value']:self.projects.addItem(p['snapshot']['title']+' · '+p['id'][:8],p)
            p=self.projects.currentData()
            path='/v1/projects/'+p['id']+'/jobs' if p else None
            jobs=self.client.cached_view(path+'?include_unit_jobs=false') if path and 'BATCH_UNITS_V1' in snap.get('capabilities',[]) else None
            if jobs is None and path:jobs=self.client.cached_view(path)
            if jobs:self.accept_jobs(jobs['value'],cached_at=jobs.get('at',0))
        self.banner.setText(ui('СОХРАНЁННЫЙ СНИМОК · только чтение · текущее состояние сервера не подтверждено'))
        self.identity_view.setPlainText(json.dumps(snap,indent=2,ensure_ascii=False));self.update_actions()
    def load_profile(self):
        if self.receive_task:return
        p,_=QFileDialog.getOpenFileName(self,ui('Профиль сервера'),'','JSON (*.json)')
        if p:
            try:self.disconnect_server();self.apply_profile(read_json(p))
            except Exception as error:self.failed(error)
    def write_profile(self):
        p,_=QFileDialog.getSaveFileName(self,ui('Сохранить профиль сервера'),'','JSON (*.json)')
        if p:
            atomic_json(Path(p),self.configuration());os.chmod(p,0o600);self.status.setText(ui('Сохранены ссылки на credentials; токен и ключ не экспортировались.'))
    def run_task(self,fn,accept,*,on_error=None):
        if self.task:return
        task=RemoteTask(fn,self);self.task=task;self.update_actions();task.progress.connect(lambda done,total,text:(self.progress.setValue(done),self.status.setText(ui('Передача · ')+diagnostic(text))))
        def accepted(value):
            try:accept(value)
            except Exception as error:self.failed(error)
        errors=[]
        def failed(error):
            errors.append(error)
        task.success.connect(accepted);task.failed.connect(failed)
        def finished():
            self.task=None;task.deleteLater();self.update_actions()
            if self.closing:self.close()
            elif errors:
                callback=on_error(errors[0]) if on_error else self.failed(errors[0])
                if callback:QTimer.singleShot(0,callback)
        task.finished.connect(finished);task.start()
    def failed(self,error):
        self.status.setText(ui('Действие не завершено: ')+diagnostic(error))
        if isinstance(error,RemoteError) and error.code=='REMOTE_OUTCOME_UNKNOWN':self.banner.setText(ui('Связь потеряна. Проверьте соединение и сверьте исходную команду. Повторный запуск заблокирован.'))
        if hasattr(self,'compute_card'):self.compute_card.stale()
        self.update_actions()
    def connect_server(self):
        if self.receive_task:return
        cfg=self.configuration()
        if not cfg['token_file']:
            self.failed(RemoteError('SERVER_TOKEN',ui('SSH-доступ сохранён. Откройте «Добавить сервер», чтобы найти COMPASS и завершить настройку.')));return
        self.jobs_cached=True
        if self.client:self.client.online=False
        def work(progress):
            if self.tunnel:self.tunnel.close();self.tunnel=None
            url=cfg['url']
            if cfg['mode']=='SSH':self.tunnel=Tunnel(cfg['ssh'],self.cache/'ssh.log');url=self.tunnel.start()
            token=Path(cfg['token_file']).expanduser().read_text().strip()
            from .remote_observer import ObserverClient
            client=(ObserverClient if self.observe_only.isChecked() else Client)(url,token,self.cache,expected_server=cfg['expected_server'],expected_workspace=cfg['expected_workspace'])
            snap=client.connect()
            require(cfg['mode']!='LOOPBACK_TEST' or snap['test_server'],'TEST_SERVER_REQUIRED',ui('Для тестового соединения нужен сервер с явным режимом fixtures.'))
            return client,snap
        def accept(value):
            self.client,snap=value;self.identity_view.setPlainText(json.dumps(snap,indent=2,ensure_ascii=False))
            if getattr(self.client,'observer',False) is True:self.banner.setText(ui('ТОЛЬКО НАБЛЮДЕНИЕ · команды и получение файлов отключены · прогресс внешнего получателя неизвестен'))
            self.profiles.clear()
            for p in snap['profiles']:self.profiles.addItem(p.get('title',p['id']),p)
            self.banner.setText(ui('ТЕСТОВЫЙ СЕРВЕР · искусственные данные · не GPU и не полное Cellpose') if snap['test_server'] else ui('Сервер подключён · ')+snap['server_id'])
            bound=bool(self.client.expected_server and self.client.expected_workspace)
            self.bind_button.setEnabled(not bound);self.status.setText(ui('Идентичность и код проверены. Сервер привязан; выберите проект.') if bound else ui('Идентичность и код проверены. Привяжите выбранный сервер.'))
            self.show_server_card()
            QTimer.singleShot(50,self.load_projects)
        self.run_task(work,accept)
    def bind_server(self):
        if not self.client or not self.client.snapshot:return
        self.client.expected_server=self.client.snapshot['server_id'];self.client.expected_workspace=self.client.snapshot['workspace_id']
        self.expected_server.setText(self.client.expected_server);self.expected_workspace.setText(self.client.expected_workspace);self.bind_button.setEnabled(False);self.update_actions()
        self.status.setText(ui('Сервер и workspace явно привязаны. Сохраните профиль для следующего открытия.'))
    def load_projects(self):
        if self.closing or not self.client or self.task:return
        def accept(values):
            selected=self.projects.currentData();self.projects.clear()
            for p in values:self.projects.addItem(p['snapshot']['title']+' · '+p['id'][:8],p)
            if selected:
                for i in range(self.projects.count()):
                    if self.projects.itemData(i)['id']==selected['id']:self.projects.setCurrentIndex(i)
            self.update_actions()
        self.run_task(lambda progress:self.client.request('GET','/v1/projects'),accept)
    def create_test_project(self):
        require(self.client and self.client.snapshot['test_server'])
        value=dict(schema='compass.project-snapshot/1',project_id=new_id(),title=ui('Проверка сервера · синтетические данные'),biological_n=1,source_revision=0,records=[])
        self.run_task(lambda progress:self.client.import_project(value),lambda value:(self.status.setText(ui('Тестовый проект создан; biological n реальных данных не изменён.')),QTimer.singleShot(50,self.load_projects)))
    def migrate_project(self):
        if not self.source or not self.detach_source:return
        if self.client is None:return
        try:
            self.client.bound()
            require(not self.client.snapshot['test_server'] or self.source.get('engineering_only'),'REAL_PROJECT_TEST_SERVER',ui('Реальный проект нельзя переносить на проверочный сервер.'))
        except Exception as error:self.failed(error);return
        command=new_id()
        try:self.source=self.source_provider()
        except Exception as error:self.failed(error);return
        marker=Path(self.source['directory'])/'.remote-authority.json'
        state=dict(state='MIGRATION_PENDING',project_id=self.source['snapshot']['project_id'],command_id=command,snapshot_hash=digest(self.source['snapshot']),
                   server_id=self.client.expected_server,workspace_id=self.client.expected_workspace)
        try:
            atomic_json(marker,state);self.detach_source()
        except Exception as error:
            # No HTTP mutation has been dispatched; the live local owner retains authority.
            marker.unlink(missing_ok=True);self.failed(error);return
        self.migration=dict(marker=marker,state=state)
        def accept(reply):
            accepted=dict(state,state='REMOTE_ACTIVE',acceptance=reply);atomic_json(marker,accepted);self.migration['state']=accepted
            self.status.setText(ui('Сервер принял проект. Локальная копия сохранена для чтения.'))
            QTimer.singleShot(50,self.load_projects)
        self.run_task(lambda progress:self.client.import_project(self.source['snapshot'],command),accept)
    def reconcile_project(self):
        if not self.migration or not self.client:return
        def accept(reply):
            if reply.get('found') is False:self.status.setText(ui('Исходная команда ещё не подтверждена; новый перенос не создаётся.'));return
            accepted=dict(self.migration['state'],state='REMOTE_ACTIVE',acceptance=reply);atomic_json(self.migration['marker'],accepted);self.migration['state']=accepted;QTimer.singleShot(50,self.load_projects)
        def work(progress):
            id_=self.migration['state']['command_id'];p=self.client.command_path(id_)
            if not p.exists():atomic_json(p,dict(path='/v1/projects',payload=dict(command_id=id_,snapshot=self.source['snapshot']),state='PENDING'))
            reply=self.client.reconcile(id_)
            if reply.get('found') is False:reply=self.client.command('/v1/projects',dict(command_id=id_,snapshot=self.source['snapshot']))
            return reply
        self.run_task(work,accept)
    def update_actions(self):
        connected=bool(self.client and self.client.online and self.client.snapshot);bound=bool(connected and self.client.expected_server and self.client.expected_workspace and getattr(self.client,'observer',False) is not True);idle=self.task is None
        pending=self.client.pending_commands((self.projects.currentData() or {}).get('id')) if bound else []
        project=self.projects.currentData();profile=self.profiles.currentData();ready=bound and not pending and project and profile and profile.get('qualified') and idle and project.get('authority_state','SERVER')=='SERVER'
        if hasattr(self,'xy'):
            xy_key=(project['id'] if project else None,profile['id'] if profile else None,bool(bound),str(self.source.get('directory')) if self.source else None)
            if xy_key!=self.xy_context_identity:
                self.xy_context_identity=xy_key
                if bound and project and profile:
                    source=self.source
                    if profile['environment_kind']=='SYNTHETIC':
                        source=dict(snapshot=project['snapshot'],directory=str(self.cache),engineering_only=True)
                        self.xy.data_mode.setCurrentIndex(1)
                    elif not source or source['snapshot']['project_id']!=project['id']:source=None
                    self.xy.set_context(source,lambda:(self.client,self.projects.currentData(),self.profiles.currentData()))
                else:self.xy.set_context(None)
        capable=bool(connected and 'BATCH_UNITS_V1' in self.client.snapshot.get('capabilities',[]))
        self.use_pool.setEnabled(capable and idle)
        self.application_prepare.setEnabled(bool(idle and self.source))
        identity=digest(self.client.snapshot.get('profiles',[])) if connected else None
        if identity!=self.pool_identity:
            self.gpu_choices.blockSignals(True)
            selected={self.gpu_choices.item(i).data(Qt.UserRole)['id']:self.gpu_choices.item(i).checkState() for i in range(self.gpu_choices.count())}
            self.gpu_choices.clear()
            for p in self.client.snapshot.get('profiles',[]) if connected else []:
                name=p.get('GPU_name') or p.get('title',p['id']);memory=p.get('VRAM_bytes')
                text=name+(' · '+str(round(memory/1024**3))+ui(' ГБ') if memory else '')+' · '+(ui('доступен') if p.get('qualified') else ui('требуется проверка'))
                if p['environment_kind']=='SYNTHETIC':text=ui('Тестовый CPU-слот · ')+p['id']
                item=QListWidgetItem(text);item.setData(Qt.UserRole,p);item.setFlags(item.flags()|Qt.ItemIsUserCheckable);item.setCheckState(selected.get(p['id'],Qt.Checked if p.get('qualified') else Qt.Unchecked));self.gpu_choices.addItem(item)
            self.pool_identity=identity
            self.gpu_choices.blockSignals(False)
        if project and self._scene_project!=(project['id'],project['revision']):
            self._scene_project=(project['id'],project['revision']);self.scene_choices.clear()
            for row in project['snapshot']['records']:
                if row['kind']=='scene':
                    item=QListWidgetItem(row['id']);item.setData(Qt.UserRole,row['id']);item.setFlags(item.flags()|Qt.ItemIsUserCheckable);item.setCheckState(Qt.Checked);self.scene_choices.addItem(item)
        for b,op in ((self.score_button,'SUITABILITY_RANK3'),(self.train_button,self.training_mode.currentData())):b.setEnabled(bool(ready and self.pool_profiles(op,profile,required=False)))
        from .scoring_requirements import COMPACT_LOG_CAPABILITY
        scoring_ready=bool(profile and profile['environment_kind']=='SYNTHETIC' or connected and COMPACT_LOG_CAPABILITY in self.client.snapshot.get('capabilities',[]))
        self.score_button.setEnabled(self.score_button.isEnabled() and scoring_ready)
        self.score_button.setToolTip(ui('Независимые LoG-номинации и численные Q3/H3') if scoring_ready else ui('Обновите сервер: требуется COMPACT_LOG_NOMINATIONS_V1 для расчёта C.'))
        self.apply_button.setEnabled(bool(ready and capable and self.pool_profiles('APPLY_PROJECT_3D',profile,required=False)))
        self.comparison.submit.setEnabled(bool(ready and capable and 'COMPARISON_ABC_V1' in self.client.snapshot.get('capabilities',[]) and self.pool_profiles('COMPARE_ABC',profile,required=False)))
        self.comparison.prepare.setEnabled(bool(idle and self.source))
        for w in (self.comparison.scope,self.comparison.models,self.comparison.raw,self.comparison.packet,self.comparison.model_choose,self.comparison.raw_choose,self.comparison.packet_choose,self.comparison.legacy_choose):w.setEnabled(idle)
        self.handoff_export.setEnabled(bool(bound and idle and project and not pending and project.get('authority_state','SERVER')=='SERVER'))
        self.handoff_import.setEnabled(bool(bound and idle and not pending and capable))
        self.test_project.setEnabled(bool(bound and not pending and idle and self.client.snapshot['test_server']))
        self.migrate.setEnabled(bool(bound and not pending and idle and self.source and not self.migration and self.detach_source and (not self.client.snapshot['test_server'] or self.source.get('engineering_only'))));self.reconcile_migration.setEnabled(bool(bound and idle and self.migration and self.migration['state'].get('state')!='REMOTE_ACTIVE'))
        self.reconcile_button.setEnabled(bool(bound and idle and pending))
        self.connect_button.setEnabled(idle);self.refresh_projects.setEnabled(connected and idle);self.refresh_jobs.setEnabled(connected and idle and bool(project))
        connection_idle=bool(idle and not self.receive_task)
        for widget in (self.add_server,self.server_choices,self.open_profile,self.connection_details):widget.setEnabled(connection_idle)
        self.disconnect_button.setEnabled(bool(connection_idle and (connected or self.tunnel)))
        self.unlock_button.setEnabled(bool(connection_idle and self.mode.currentIndex()==0 and self.identity_file.text()))
        job=self.selected_job();state=job['state'] if job else None
        live_job=job and not self.jobs_cached
        controls=bool(bound and not pending and idle and live_job)
        self.pause.setEnabled(controls and state in ('QUEUED','WAIT_RESOURCE','RUNNING'))
        self.cancel.setEnabled(controls and state in ('QUEUED','WAIT_RESOURCE','RUNNING','PAUSING','CANCELLING','PAUSED','INTERRUPTED'))
        self.resume.setEnabled(controls and state in ('PAUSED','INTERRUPTED','PARTIAL'))
        self.export.setEnabled(bool(bound and idle and live_job and job.get('result')))
        receiving=self.receive_task is not None
        self.receive_button.setEnabled(bool(bound and idle and live_job and not receiving and
            (job.get('kind')=='BATCH' and 'BATCH_OUTPUTS_V1' in self.client.snapshot.get('capabilities',[]) or job['spec']['operation'] in TRAINING)))
        selected_target=self.selected_receive_target()
        waiting=bool(selected_target and selected_target['receiving_intent']=='RUN')
        self.receive_stop.setEnabled(bool(receiving or any(t['receiving_intent']=='RUN' for t in self.receive_queue) or waiting));self.receive_workers.setEnabled(not receiving);self.receive_profile.setEnabled(not receiving)
        self.auto_receive.setEnabled(idle);self.auto_receive_models.setEnabled(idle);self.receive_directory.setEnabled(idle and not receiving);self.receive_choose.setEnabled(idle and not receiving)
        self.use_models.setEnabled(bool(idle and self.source and project and self.source.get('snapshot',{}).get('project_id')==project['id'] and self.model_sets.currentData()))
        self.connect_button.setEnabled(idle and not receiving);self.open_profile.setEnabled(idle and not receiving)
        if receiving:self.export.setEnabled(False)
        if profile:
            synthetic=profile['environment_kind']=='SYNTHETIC'
            self.comparison.submit.setText(ui('Проверить A/B/C на синтетических данных') if synthetic else ui('2 · Запустить A/B/C на сервере'))
            self.comparison.scope.setItemText(0,ui('Тест: 4 стека × 3 канала × A/B/C · 36 заданий') if synthetic else ui('Четыре CHECK · 36 заданий'))
            self.comparison.scope.setItemText(1,ui('Тест: 3 аналитические сцены × 3 канала × A/B/C · 27 заданий') if synthetic else ui('Все зарегистрированные сцены проекта · 9 × число сцен'))
            if getattr(self.comparison,'environment_kind',None)!=profile['environment_kind']:
                self.comparison.environment_kind=profile['environment_kind']
                self.comparison.status.setText(ui('Тестовый режим: аналитические входы создаются при запуске. Реальные модели и изображения не загружаются; GPU и Cellpose не выполняются.') if synthetic else ui('Выберите финальные модели текущего проекта. Настройки восстанавливаются из исходного обучения.'))
            if synthetic:
                for w in (self.comparison.prepare,self.comparison.models,self.comparison.raw,self.comparison.packet,self.comparison.model_choose,self.comparison.raw_choose,self.comparison.packet_choose,self.comparison.legacy_choose):w.setEnabled(False)
            for row in (1,3,4,5,8):self.inputs_form.setRowVisible(row,not synthetic)
            self.inputs_form.setRowVisible(2,not synthetic and self.scope.currentIndex()==1)
            self.inputs_form.setRowVisible(self.application_row,not synthetic and capable)
            self.score_button.setText(ui('Проверить отправку пригодности') if synthetic else ui('Оценить пригодность на сервере'))
            self.train_button.setText(ui('Проверить отправку дообучения') if synthetic else ui('Дообучить три канала на сервере'))
            self.apply_button.setText(ui('Проверить отправку 3D-проекта') if synthetic else ui('Сегментировать весь проект в 3D'))
            parallel=min(3,len(self.pool_profiles('FINETUNE_FIXED_50',profile,required=False)))
            self.recipe.setText(ui('ТЕСТ: искусственные 3D-данные, небольшая численная модель; P08/full Cellpose/GPU НЕ выполняются.') if synthetic else
                ui('2 TRAIN · 50 эпох · 2500 обновлений/канал · batch 1 · сохранение каждые 10 эпох · одновременно моделей: ')+str(parallel)+ui('. CHECK не обучается.') if profile.get('qualified') else ui('Профиль пока недоступен: ')+profile.get('reason',ui('GPU preflight не выполнен')))
            for w in (self.scope,self.scoring_profile,self.training_manifest,self.base_weights,self.seed,self.application_manifest):w.setEnabled(not synthetic and idle)
            adaptive=self.training_mode.currentData()=='FINETUNE_ADAPTIVE';self.inputs_form.setRowVisible(7,adaptive and not synthetic)
            self.training_mode.setEnabled(idle);self.freeze_adaptive.setEnabled(idle and adaptive and not synthetic);self.validation_profile.setEnabled(adaptive and not synthetic and idle)
            if adaptive:
                self.train_button.setText(ui('Проверить адаптивный 3D-цикл') if synthetic else ui('Адаптивно дообучить три канала'))
                self.recipe.setText(ui('Два TRAIN · 25 обновлений/эпоха fold,50 финального · 3D-проверка каждые10 эпох · максимум100 · без улучшения финальная модель не создаётся. Каналы последовательно.'))
    def pool_profiles(self,operation,selected,*,required=True,allow_declared=False):
        if selected is None:return []
        capable=self.client and self.client.snapshot and 'BATCH_UNITS_V1' in self.client.snapshot.get('capabilities',[])
        candidates=[selected]
        if capable and self.use_pool.isChecked():candidates=[self.gpu_choices.item(i).data(Qt.UserRole) for i in range(self.gpu_choices.count()) if self.gpu_choices.item(i).checkState()==Qt.Checked]
        result=[];resources=set()
        for p in candidates:
            operations=p.get('declared_operations',p.get('operations',[])) if allow_declared else p.get('operations',[])
            if p['environment_kind']!=selected['environment_kind'] or operation not in operations or not allow_declared and not p.get('qualified'):continue
            resource=p.get('gpu_uuid',p['id'])
            if resource in resources:continue
            resources.add(resource);result.append(p)
        if required:require(result,'NO_AVAILABLE_GPU_SELECTED',ui('Выберите доступную карту для этой операции во вкладке 4.'))
        return result
    def adaptive_source_context(self,project_id=None):
        source=self.source_provider() if self.source_provider else self.source
        require(source and (project_id is None or source['snapshot']['project_id']==project_id),'AUTO_PROFILE_WRONG_PROJECT',ui('Для настроек TRAIN откройте исходный проект или его локальный архив, соответствующий выбранному серверному проекту.'))
        return source
    def show_adaptive_profile(self,path):
        from .adaptive_profiles import describe
        self.validation_profile.setText(str(path));self.adaptive_profile_note.setText(describe(path));self.status.setText(ui('Настройки TRAIN подготовлены. Они будут автоматически переданы с заданием.'))
    def adaptive_profile_error(self,error,retry):
        from .adaptive_profile_ui import confirm_project_facts
        if getattr(error,'code',None)!='ADAPTIVE_PROJECT_FACTS_REQUIRED':self.failed(error);return
        declarations=confirm_project_facts(self,error)
        if declarations is not None:return lambda:retry(declarations)
        else:self.adaptive_profile_note.setText(ui('Подготовка отменена: сведения о TRAIN не подтверждены. Задание не отправлено.'))
    def freeze_adaptive_profile(self,checked=False,*,declarations=None):
        try:
            from .adaptive_profiles import prepare
            project=self.projects.currentData();source=self.adaptive_source_context(project['id'] if project else None);path=self.training_manifest.text();directory=self.cache/'adaptive-profiles'
            self.run_task(lambda progress:prepare(path,source,directory,declarations=declarations),self.show_adaptive_profile,
                          on_error=lambda e:self.adaptive_profile_error(e,lambda d:self.freeze_adaptive_profile(declarations=d)))
        except Exception as error:self.failed(error)
    def submit(self,operation,*,declarations=None):
        project=self.projects.currentData();profile=self.profiles.currentData()
        if not project or not profile or not self.client:return
        if operation=='FINETUNE_FIXED_50':operation=self.training_mode.currentData()
        if operation=='SUITABILITY_RANK3' and profile['environment_kind']!='SYNTHETIC':
            try:
                from .scoring_requirements import require_server_capability
                require_server_capability(self.client.snapshot)
            except Exception as error:self.failed(error);return
        request_source=self.source;selected_scope=self.scope.currentIndex();p_path=self.scoring_profile.text();m_path=self.training_manifest.text();base=self.base_weights.text();seed=self.seed.value();hours=self.hours.value();application_path=self.application_manifest.text();comparison_path=self.comparison.packet.text();comparison_scope=self.comparison.scope.currentData()
        if operation=='FINETUNE_ADAPTIVE' and profile['environment_kind']!='SYNTHETIC':
            try:request_source=self.adaptive_source_context(project['id'])
            except Exception as error:self.failed(error);return
        try:pool=self.pool_profiles(operation,profile)
        except Exception as error:self.failed(error);return
        auto=operation in ('APPLY_PROJECT_3D','COMPARE_ABC') and self.auto_receive.isChecked() or operation in TRAINING and self.auto_receive_models.isChecked() or operation=='SUITABILITY_RANK3' and self.auto_receive_scores.isChecked()
        receiving_root=None;receiving_workers=self.receive_workers.value();receiving_profile=self.receive_profile.currentData()
        if auto:
            try:
                require(operation in TRAINING or 'BATCH_OUTPUTS_V1' in self.client.snapshot.get('capabilities',[]),'API_INCOMPATIBLE',ui('Для автополучения нужен сервер с выдачей готовых результатов.'))
                from .receive_target import prepare_directory
                receiving_root=prepare_directory(self.receive_directory.text())
            except Exception as error:self.failed(error);return
        if operation=='FINETUNE_ADAPTIVE':pool=pool[:1]  # Explicit sequential default.
        parallel=bool('BATCH_UNITS_V1' in self.client.snapshot.get('capabilities',[]))
        selected_ids=[self.scene_choices.item(i).data(Qt.UserRole) for i in range(self.scene_choices.count()) if self.scene_choices.item(i).checkState()==Qt.Checked]
        def work(progress):
            if profile['environment_kind']=='SYNTHETIC':files={};request=dict(fixture_scope=comparison_scope,fixture_scenes=4 if comparison_scope=='CHECK' else 3) if operation=='COMPARE_ABC' else dict(fixture_updates=100,fixture_delay=.12)
            elif operation in TRAINING:
                if operation=='FINETUNE_ADAPTIVE':
                    from .adaptive_inputs import training_inputs
                    from .adaptive_profiles import prepare
                    path=prepare(m_path,request_source,self.cache/'adaptive-profiles',declarations=declarations)
                    files,request=training_inputs(m_path,base,seed,path)
                else:
                    from .remote_inputs import training_inputs
                    files,request=training_inputs(m_path,base,seed)
            elif operation=='APPLY_PROJECT_3D':
                from .remote_inputs import application_inputs
                files,request=application_inputs(application_path,project['id'])
            elif operation=='COMPARE_ABC':
                from .comparison_inputs import inputs
                files,request=inputs(comparison_path,project['id']);require(request['plan']['scope']==comparison_scope,'ABC_SCOPE_CHANGED',ui('Выбранная область не совпала с подготовленным пакетом.'))
            else:
                from .remote_inputs import scoring_inputs
                snap=project['snapshot'];ids=[r['id'] for r in snap['records'] if r['kind']=='scene']
                if selected_scope==0:
                    require(request_source and request_source.get('scene_id') and request_source['snapshot']['project_id']==project['id'],'SCENE_REQUIRED',ui('Для текущей сцены выберите её в локальном контексте до переноса.'))
                    ids=[request_source['scene_id']]
                elif selected_scope==1:ids=selected_ids
                files,request=scoring_inputs(snap,ids,p_path,base)
            artifact=self.client.upload_inputs(project['id'],files,request,progress)
            if parallel or operation=='APPLY_PROJECT_3D':
                from .remote_inputs import submit_batch_prepared
                return submit_batch_prepared(self.client,project,operation,pool,artifact,wall_seconds=hours*3600)
            from .remote_inputs import submit_prepared
            return submit_prepared(self.client,project,operation,profile,artifact,wall_seconds=hours*3600)
        def accept(reply):
            self.focus_job_id=reply['id'];self.status.setText(ui('Задание принято сервером: ')+reply['id']);self.tabs.setCurrentIndex(2);QTimer.singleShot(50,self.poll_jobs)
            if auto:
                try:
                    from .receive_target import make_target,save_target
                    job=dict(id=reply['id'],project=project['id'],kind='BATCH' if parallel or operation=='APPLY_PROJECT_3D' else 'JOB')
                    target=make_target(self.client,job,receiving_root,receiving_workers,receiving_profile,automatic=True)
                    save_target(self.cache,target);self.enqueue_receive(target)
                except Exception as error:self.receive_status.setText(ui('Задание принято; автополучение не началось. Выберите его во вкладке 3 и нажмите «Получать». ')+diagnostic(error))
        self.run_task(work,accept,on_error=lambda e:self.adaptive_profile_error(e,lambda d:self.submit(operation,declarations=d)))
    def poll_jobs(self,*,background=False):
        # Do not disable input widgets or dismiss their popups while the owner is
        # editing a new request. Receiving has its own independent dispatcher.
        if QApplication.activePopupWidget() is not None or background and self.tabs.currentIndex() in (1,4):return
        self.recover_local_models()
        p=self.projects.currentData()
        if self.closing or not p or not self.client or not self.client.online or self.task:return
        selected=self.selected_job();selected_id=self.focus_job_id or (selected['id'] if selected else None)
        def work(progress):
            capable='BATCH_UNITS_V1' in self.client.snapshot.get('capabilities',[])
            values=self.client.request('GET','/v1/projects/'+p['id']+'/jobs'+('?include_unit_jobs=false' if capable else ''))
            if capable:
                batches=self.client.request('GET','/v2/projects/'+p['id']+'/batches?compact=true')
                focus=selected_id or (batches[0]['id'] if batches and not values else None)
                values += [self.client.request('GET','/v2/batches/'+b['id']+'?view=report') if b['id']==focus else b for b in batches]
            focus=selected_id or (values[0]['id'] if values else None)
            for value in values:
                if value['id']==focus:value['operation_progress']=self.client.operation_progress(value,after=self.progress_after if self.progress_page_job==focus else -1)
            return values
        self.run_task(work,self.accept_jobs)
    def accept_jobs(self,values,*,cached_at=None):
        self.jobs_cached=cached_at is not None
        self.jobs_observed_at=__import__('time').time() if cached_at is None else cached_at
        from .operation_history import remember
        if cached_at is None:remember(self.cache,self.client,values,observed_at=self.jobs_observed_at)
        selected=self.selected_job();selected_id=self.focus_job_id or (selected['id'] if selected else None)
        self.jobs_data=values;self.jobs.blockSignals(True)
        self.jobs.setCurrentCell(-1,-1);self.jobs.clearSelection();self.jobs.setRowCount(len(values))
        for i,j in enumerate(values):
            progress=j.get('progress') or {};checkpoint=j.get('checkpoint') or {}
            problem=problem_text(j.get('error'))
            cells=[j['id'][:8],caption(OPERATIONS,j['spec']['operation'],ui('Неизвестная операция')),
                   caption(ENVIRONMENTS,j['spec']['environment_kind'],ui('Среда неизвестна')),
                   caption(STATES,j['state'],ui('Неизвестное состояние')),
                   '/'.join('—' if progress.get(k) is None else str(progress[k]) for k in ('completed','total')),
                   '—' if checkpoint.get('completed') is None else str(checkpoint['completed']),problem or '']
            for k,value in enumerate(cells):self.jobs.setItem(i,k,QTableWidgetItem(value))
            if j['id']==selected_id:self.jobs.selectRow(i);self.focus_job_id=None
        if values and selected_id is None:self.jobs.selectRow(0)
        self.jobs.blockSignals(False)
        self.show_job()
        if cached_at is None:self.auto_models(values)
    def next_progress_page(self):
        job=self.selected_job()
        if not job:return
        self.progress_page_job=job['id'];self.progress_after=(job.get('operation_progress') or {}).get('next_after')
        if self.progress_after is None:self.progress_after=-1
        self.poll_jobs()
    def selected_job(self):
        row=self.jobs.currentRow();return self.jobs_data[row] if 0<=row<len(self.jobs_data) else None
    def show_job(self):
        j=self.selected_job()
        if j:
            result=j.get('result') or {};p=j.get('progress') or {};c=j.get('checkpoint') or {}
            title=caption(OPERATIONS,j['spec']['operation'],ui('Неизвестная операция'))
            state=caption(STATES,j['state'],ui('Неизвестное состояние'))
            summary=title+' · '+(ui('при последнем опросе: {0}',state) if self.jobs_cached else state)+'\n'
            counts=[v if v is not None else '—' for v in (p.get('completed'),p.get('total'),c.get('completed'))]
            summary+=ui('Выполнено {0} / {1} · сохранено {2}.',*counts)+' '
            if j['spec']['environment_kind']=='SYNTHETIC':summary+=ui('Искусственные данные: проверка отправки и управления; полного Cellpose и GPU нет.')
            elif result:summary+=ui('Результаты сохранены. Научная квалификация и оценка качества не заявлены.')
            problem=problem_text(j.get('error'))
            if problem:summary+='\n'+problem
            if result.get('models'):summary+=ui(' Моделей: ')+str(len(result['models']) if isinstance(result['models'],list) else result['models'])+'.'
            if j.get('kind')=='BATCH':
                summary+=ui(' Карты/слоты: ')+join_text(', ', (sorted({d['profile'] for d in j.get('dispatches',[])})))+ui('. Ожидаемых единиц: ')+str(p.get('total',0))+'.'
                if j.get('timing'):summary+=ui(' Время с созданием/паузами: ')+str(round(j['timing']['elapsed_including_pauses_seconds']))+ui(' с; сумма времени готовых единиц: ')+str(round(j['timing']['successful_unit_seconds']))+' с.'
            self.job_summary.setText(summary)
            from .operation_progress import legacy_snapshot
            snap=j.get('operation_progress') or legacy_snapshot(j)
            capabilities=(self.client.snapshot or {}).get('capabilities',()) if self.client else ()
            if not j.get('operation_progress') and 'OPERATION_PROGRESS_V1' in capabilities:snap['detail']='WAIT_SELECTED_PROGRESS'
            self.compute_card.show_snapshot(snap)
            if self.jobs_cached:self.compute_card.stale(ui('Сохранённый снимок'))
            self.progress_next.setEnabled(not self.jobs_cached and j.get('kind')=='BATCH' and (snap.get('next_after') is not None or self.progress_after!=-1));self.progress_next.setText(ui('Следующая страница единиц') if snap.get('next_after') is not None else ui('К началу очереди'))
            rows=result.get('rating_rows',[]);self.rating_view.setVisible(bool(rows));self.rating_view.setRowCount(len(rows))
            for i,row in enumerate(rows):
                cells=[row['scene_key'],TARGET_NAMES.get(row['target'],row['target']),metric_text(row.get('Q3')),metric_text(row.get('H3')),str(len(row.get('planes',[])))+'/'+str(len(row.get('expected_z',[]))),row.get('reason',row.get('admission',''))]
                for k,value in enumerate(cells):self.rating_view.setItem(i,k,QTableWidgetItem(value))
        else:
            self.job_summary.setText(ui('Выберите задание в очереди.'))
            self.compute_card.clear_snapshot()
            self.progress_next.setEnabled(False)
            self.rating_view.setRowCount(0);self.rating_view.hide()
            self.detail_button.setChecked(False)
        self.show_selected_receiving()
        self.refresh_model_sets()
        self.update_actions()
    def selected_receive_target(self):
        job=self.selected_job()
        if not job or not self.client or getattr(self.client,'observer',False) is True:return None
        try:
            from .receive_target import load_target
            return load_target(self.cache,self.client,job)
        except (RemoteError,OSError,ValueError,TypeError):return None
    def receiving_selected(self,target):
        if target is None:return True
        selected=self.selected_receive_target()
        return bool(selected and selected['binding']==target['binding'])
    def show_selected_receiving(self):
        job=self.selected_job();target=self.selected_receive_target()
        selected=job['id'][:8] if job else ui('не выбрана')
        active=self.receive_target['binding']['batch_id'][:8] if self.receive_target else None
        self.receive_context.setText(ui('Получение выбранной партии ')+selected+(ui(' · сейчас получатель обслуживает ')+active if active else ui(' · активной передачи нет')))
        view=self.receive_views.get(digest(target['binding'])) if target else None
        self.show_job_details(job,view)
        if view and 'progress' in view:
            value=dict(view['progress'])
            if target['receiving_intent']=='PAUSE':
                value['bytes_per_second']=0;value.pop('ready_queue_eta_seconds',None)
            self.render_receive(value)
            if view.get('message'):self.receive_status.setText(view['message'])
        else:
            self.receive_bar.setValue(0);self.receive_bar.setFormat(ui('Готовые байты: пока нет сведений'))
            self.receive_units_bar.setValue(0);self.receive_units_bar.setFormat(ui('Приём выбранной партии: пока нет сведений'))
            state=ui('Получение не подключено; прогресс внешнего получателя неизвестен')
            if target:state=ui('Пауза получения сохранена') if target['receiving_intent']=='PAUSE' else ui('Ожидание готовых файлов')
            self.receive_status.setText(ui('Партия ')+selected+' · '+state)
            if view and view.get('message'):self.receive_status.setText(view['message'])
        if target and target['receiving_intent']=='PAUSE':self.receive_status.setText(ui('Партия ')+selected+ui(' · пауза получения сохранена · ')+target['destination'])

    def show_job_details(self,job,receive_view=None):
        self.detail_button.setEnabled(job is not None)
        if job is None:
            self.result_view.clear()
            return
        details={key:job.get(key) for key in ('id','kind','state','error')}
        view=receive_view or {}
        transfer_errors=view.get('errors') or (view.get('progress') or {}).get('errors')
        if transfer_errors:details['receiving_errors']=transfer_errors
        details.update({key:job.get(key) for key in ('progress','checkpoint','operation_progress')})
        source=json.dumps(details,indent=2,ensure_ascii=False)
        if self.result_view.toPlainText()!=source:self.result_view.setPlainText(source)
    def open_operation_result(self):
        path,_=QFileDialog.getOpenFileName(self,ui('Проверенный отчёт получения'),self.receive_directory.text(),'operation-acceptance.json (operation-acceptance.json)')
        if not path:return
        try:
            from .operation_return import reopen
            value,root=reopen(path)
            if value['operation']=='APPLY_PROJECT_3D':
                from .received_masks_ui import ReceivedMasksDialog
                ReceivedMasksDialog(value,self,root=root).exec()
            elif value['operation']=='COMPARE_ABC':
                self.comparison.show_result(value,reveal=True,root=root);self.tabs.setCurrentIndex(4)
            else:
                for i,job in enumerate(self.jobs_data):
                    if job['id']==value['binding']['batch_id'] and job['project']==value['binding']['project_id']:self.jobs.selectRow(i);break
                self.show_operation_result(value)
        except Exception as error:self.failed(error)
    def show_operation_result(self,value):
        if value.get('operation')=='SUITABILITY_RANK3':
            rows=value.get('rating_rows',[]);self.rating_view.setVisible(True);self.rating_view.setRowCount(len(rows))
            from .scoring_requirements import numeric_completeness
            status=numeric_completeness(rows,3*value['declared_scene_count'] if value.get('declared_scene_count') is not None else None)
            for i,row in enumerate(rows):
                cells=[row.get('scene_key','—'),TARGET_NAMES.get(row.get('target'),row.get('target','—')),metric_text(row.get('Q3')),metric_text(row.get('H3')),str(len(row.get('planes',[])))+'/'+str(len(row.get('expected_z',[]))),value['coverage_state']]
                for k,text in enumerate(cells):self.rating_view.setItem(i,k,QTableWidgetItem(text))
            label=(ui('Тестовый рейтинг · искусственные компоненты') if value.get('environment_kind')=='SYNTHETIC' else
                   ui('Численный рейтинг доступен') if status['state']=='NUMERIC_COMPLETE' else ui('Рейтинг неполный'))
            self.receive_status.setText(label+' · Q3 '+str(status['numeric_Q3'])+'/'+str(status['expected_rows'])+
                                       ' · H3 '+str(status['numeric_H3'])+'/'+str(status['expected_rows'])+
                                       ' · '+value['coverage_state']+' · '+value['directory'])
        elif value.get('operation')=='APPLY_PROJECT_3D':
            self.receive_status.setText(ui('Проверенные маски · ')+str(value['accepted_units'])+' / '+str(value['expected_units'])+' · '+value['directory'])
        elif value.get('operation')=='COMPARE_ABC':
            self.comparison.show_result(value);self.receive_status.setText(ui('A/B/C · приняты маски и измерения · ')+str(value['accepted_units'])+' / '+str(value['expected_units'])+ui(' · вкладка 5'))

    def refresh_model_sets(self,prefer=None):
        from .model_return import library
        project=self.projects.currentData();errors=[];entries=library(self.cache,project['id'],errors=errors) if project else []
        old=self.model_sets.currentData();old_path=prefer or (old['model_set'] if old else None)
        self.model_sets.blockSignals(True);self.model_sets.clear();self.model_sets.addItem(ui('Выберите принятый набор трёх моделей'),None)
        for value in entries:
            if value['state']!='READY_FOR_APPLICATION':continue
            label='AF488 + AF647 + DAPI · '+value.get('training_mode_label',ui('финальные модели'))+' · '+value['binding']['batch_id'][:8]
            self.model_sets.addItem(label,value)
            if value['model_set']==old_path:self.model_sets.setCurrentIndex(self.model_sets.count()-1)
        self.model_sets.blockSignals(False)
        job=self.selected_job();current=next((e for e in entries if job and e['binding']['batch_id']==job['id']),None)
        if current is None and prefer:current=next((e for e in entries if e['model_set']==prefer),None)
        if current:self.show_model_status(dict(model_state=current['state'],received_models=current['received_models'],expected_models=3,model_set=current['model_set']))
        elif job and job['spec']['operation'] in TRAINING:self.models_status.setText(ui('Модели этого обучения ещё не приняты на компьютере.'))
        elif not entries:self.models_status.setText(ui('Дообученные модели этого проекта ещё не получены.'))
        if errors:self.models_status.setText(ui('Запись моделей требует проверки: ')+errors[0]['message'])
    def recover_local_models(self):
        if self.closing or self.task or self.receive_task or not self.auto_receive_models.isChecked() or self.client and getattr(self.client,'observer',False) is True:return
        project=self.projects.currentData()
        if not project:return
        from .model_return import recovery_candidates,recover
        candidates=[p for p in recovery_candidates(self.cache,project['id']) if str(p) not in self.recovery_seen]
        if not candidates:return
        self.recovery_seen.update(str(p) for p in candidates)
        def work(progress):return [recover(self.cache,p) for p in candidates]
        def accept(values):
            self.refresh_model_sets(prefer=next((v['model_set'] for v in values if v.get('model_set')),None))
            self.status.setText(ui('Полученные модели проверены и приняты с диска; подключение к серверу не потребовалось.'))
        self.run_task(work,accept)
    def show_model_status(self,value):
        if 'model_state' not in value:return
        labels={'READY_FOR_APPLICATION':ui('Три финальные модели приняты · доступны для подготовки 3D-пакета'),
                'SYNTHETIC_MODELS_RECEIVED':ui('Тестовые модели получены · для реальных данных неприменимы'),
                'PARTIAL_MODELS_RECEIVED':ui('Получена часть моделей · полный набор ещё не готов'),
                'MODEL_RETURN_REJECTED':ui('Модели не приняты · ошибка целостности или происхождения'),
                'ADAPTIVE_NO_MODEL_SET':ui('По части каналов нет улучшения TRAIN; полный набор не создан'),'WAITING_FINAL_MODELS':ui('Ожидание финальных моделей обучения'),'TRANSFER_INCOMPLETE':ui('Получение моделей приостановлено')}
        text=labels.get(value['model_state'],value['model_state'])+' · '+str(value.get('received_models',0))+' / 3'
        self.models_status.setText(text)
    def auto_models(self,jobs):
        if self.closing or not self.client or not self.client.online or getattr(self.client,'observer',False) is True:return
        from .receive_target import load_target,make_target,save_target,prepare_directory
        from .model_return import library
        project=self.projects.currentData()
        if not project:return
        accepted={v['binding']['batch_id'] for v in library(self.cache,project['id']) if v['state'] in ('READY_FOR_APPLICATION','SYNTHETIC_MODELS_RECEIVED','ADAPTIVE_NO_MODEL_SET')}
        for job in jobs:
            if job['id'] in accepted:continue
            try:
                target=load_target(self.cache,self.client,job)
                if target is None:continue  # External jobs start in observe-only mode.
                if not target['automatic'] or target['receiving_intent']!='RUN':continue
                signature=digest(dict(state=job['state'],progress=job.get('progress'),result=job.get('result')))
                key=digest(target['binding'])
                if self.model_observed.get(key)==signature:continue
                self.model_observed[key]=signature;self.enqueue_receive(target)
            except Exception as error:self.models_status.setText(ui('Автополучение моделей не началось: ')+diagnostic(error))
    def control(self,intent):
        j=self.selected_job()
        if not j or self.jobs_cached:return
        seconds=self.hours.value()*3600
        def accept(value):
            self.status.setText(STATES.get(value['state'],value['state'])+ui(' · исходное задание ')+j['id'][:8]);QTimer.singleShot(50,self.poll_jobs)
            if intent=='RESUME' and ((j.get('kind')=='BATCH' and j['spec']['operation'] in ('APPLY_PROJECT_3D','COMPARE_ABC') and self.auto_receive.isChecked())
                                     or (j['spec']['operation'] in TRAINING and self.auto_receive_models.isChecked())):
                try:
                    from .receive_target import load_target
                    target=load_target(self.cache,self.client,j)
                    if target and target['automatic'] and target['receiving_intent']=='RUN':self.enqueue_receive(target)
                except Exception as error:self.receive_status.setText(ui('Проверьте получение результатов партии: ')+diagnostic(error))
        self.run_task(lambda progress:self.client.batch_control(j['id'],intent,wall_seconds=seconds if intent=='RESUME' else None) if j.get('kind')=='BATCH' else self.client.control(j['id'],intent),accept)
    def reconcile_commands(self):
        if not self.client:return
        def accept(replies):
            self.status.setText(ui('Исходные команды сверены; новые номера заданий не создавались.'))
            QTimer.singleShot(50,self.load_projects);QTimer.singleShot(500,self.poll_jobs)
        project=self.projects.currentData()
        if not project:self.status.setText(ui('Выберите проект для сверки его команд.'));return
        client=self.client
        self.run_task(lambda progress:client.reconcile_pending(project['id']),accept)
    def export_result(self):
        j=self.selected_job()
        if not j or not j.get('result'):return
        if j.get('kind')=='BATCH' or j['spec']['operation'] in TRAINING:self.start_receive(watch=False);return
        root=QFileDialog.getExistingDirectory(self,ui('Папка для проверенных результатов'))
        if not root:return
        client=self.client.readonly_copy();workers=self.receive_workers.value();dest=Path(root)/('compass-'+j['id'])
        def work(progress,cancel):
            value=client.download_many(j['project'],j['result'].get('artifacts',[]),dest,workers=workers,progress=progress,cancel=cancel)
            if value['state']=='RECEIVED':atomic_json(dest/'execution.json',j['result'])
            return dict(value,destination=str(dest))
        self.run_receive(work)
    def choose_receive_directory(self):
        root=QFileDialog.getExistingDirectory(self,ui('Папка для масок, таблиц и отчётов'),self.receive_directory.text())
        if root:self.receive_directory.setText(root)
    def enqueue_receive(self,target):
        key=digest(target['binding'])
        if key==self.receive_key or any(digest(t['binding'])==key for t in self.receive_queue):return
        self.receive_queue.append(target);self.next_receive()
    def next_receive(self):
        if self.closing or self.receive_hold or self.receive_task or not self.receive_queue:return
        target=next((t for t in self.receive_queue if t['receiving_intent']=='RUN'),None)
        if target is None:return
        self.receive_queue.remove(target)
        try:self.launch_receive(target,watch=False)
        except Exception as error:
            self.receive_hold=True;self.receive_status.setText(ui('Автополучение приостановлено; папка партии сохранена. ')+diagnostic(error))
    def launch_receive(self,target,*,watch):
        from .receive_target import binding,prepare_directory
        expected=target['binding']
        job=dict(id=expected['batch_id'],project=expected['project_id'])
        if target.get('job_kind')=='JOB':job['kind']='JOB'
        connection={key:value for key,value in expected.items() if key!='operation_context_id'}
        require(connection==binding(self.client,job),'RECEIVE_BINDING_CHANGED',ui('Для этой передачи восстановите исходное подключение.'))
        dest=Path(target['destination']);prepare_directory(dest.parent)
        client=self.client.readonly_copy();workers=target['workers'];profile=target['profile']
        def work(progress,cancel):
            if 'operation_context_id' in expected:
                endpoint=('/v1/jobs/'+job['id'] if target.get('job_kind')=='JOB'
                          else '/v2/batches/'+job['id']+'?view=summary')
                require(binding(client,client.request('GET',endpoint))==expected,'RECEIVE_BINDING_CHANGED',
                        ui('Для этой передачи восстановите исходное подключение.'))
            if target.get('job_kind')=='JOB':value=client.receive_training_job(job['id'],dest,workers=workers,watch=watch,progress=progress,cancel=cancel,slice_seconds=15 if not watch else None)
            else:value=client.receive_batch(job['id'],dest,workers=workers,profile=profile,watch=watch,progress=progress,cancel=cancel,slice_seconds=15 if not watch else None)
            return dict(value,destination=str(dest))
        self.run_receive(work,target=target)
    def start_receive(self,*,watch):
        job=self.selected_job()
        if not job or not self.client or self.receive_task:return
        try:
            from .receive_target import make_target,load_target,save_target
            old=load_target(self.cache,self.client,job)
            root=str(Path(old['destination']).parent) if old else QFileDialog.getExistingDirectory(self,ui('Папка для получения результатов; можно продолжить прежнюю передачу'),self.receive_directory.text())
            if not root:return
            target=make_target(self.client,job,root,self.receive_workers.value(),self.receive_profile.currentData(),automatic=old['automatic'] if old else False)
            if old:target['binding']=old['binding']
            save_target(self.cache,target);key=digest(target['binding'])
            self.receive_queue=[t for t in self.receive_queue if digest(t['binding'])!=key]
            self.receive_hold=False;self.launch_receive(target,watch=watch)
        except Exception as error:self.receive_status.setText(ui('Передача не начата; сохранённые файлы остаются в папке. ')+diagnostic(error))
    def run_receive(self,fn,*,target=None):
        if self.receive_task:return
        self.receive_key=digest(target['binding']) if target else None;self.receive_target=target
        task=ReceiveTask(fn,self);self.receive_task=task;self.update_actions()
        task.progress.connect(lambda value:self.show_receive(value,target=target))
        def accepted(value):
            self.show_receive(value.get('transfer',value),target=target)
            if self.receiving_selected(target):self.show_model_status(value)
            self.refresh_model_sets(prefer=value.get('model_set'))
            incomplete=value.get('expected_units') is not None and value['received_units']<value['expected_units']
            state=(ui('Доступные результаты получены; вся партия ещё не получена') if incomplete else ui('Получение завершено')) if value['state']=='RECEIVED' else ui('Передача приостановлена; части сохранены')
            if value['state']!='RECEIVED':self.receive_hold=True
            if self.receive_target and self.receive_target['receiving_intent']=='RUN' and not value.get('full_roster_received',True) and (value.get('awaiting_final_report') or value.get('pass_yielded') or value.get('server_state') in ('QUEUED','RUNNING','LAUNCHING','WAIT_RESOURCE','PAUSING')) and value['state']=='RECEIVED':
                self.receive_queue.append(self.receive_target)
            if value.get('operation_acceptance') and self.receiving_selected(target):self.show_operation_result(value['operation_acceptance'])
            if value.get('expected_units') is not None:state+=ui(' · получено ')+str(value['received_units'])+' / '+str(value['expected_units'])
            if value.get('awaiting_final_report'):state+=ui(' · ожидается итоговый отчёт сервера')
            errors=value.get('transfer',value).get('errors',{})
            if errors:
                error=next(iter(errors.values()))
                reason=problem_text(error) if target else diagnostic(error.get('message',ui('Ошибка передачи')) if isinstance(error,dict) else error)
                state+=' · '+(reason or ui('Ошибка передачи'))
            message=state+' · '+value['destination']
            if target:self.receive_views.setdefault(digest(target['binding']),{})['message']=message
            if self.receiving_selected(target):self.receive_status.setText(message)
        def failed(error):
            self.receive_hold=True
            source=error.as_dict() if hasattr(error,'as_dict') else dict(code=type(error).__name__,message=str(error))
            message=ui('Передача не завершена; полученные части сохранены. ')+(problem_text(source) if target else diagnostic(error))
            if target:self.receive_views.setdefault(digest(target['binding']),{}).update(message=message,errors={'transfer':source})
            if self.receiving_selected(target):self.receive_status.setText(message)
        task.success.connect(accepted);task.failed.connect(failed)
        def finished():
            self.receive_task=None;self.receive_key=None;self.receive_target=None;task.deleteLater();self.show_selected_receiving();self.update_actions()
            if self.closing:self.close()
            else:QTimer.singleShot(1000,self.next_receive)
        task.finished.connect(finished);task.start()
    def show_receive(self,value,*,target=None):
        if target:
            self.receive_views[digest(target['binding'])]=dict(progress=dict(value))
            if not self.receiving_selected(target):return
        self.render_receive(value)
    def render_receive(self,value):
        self.show_model_status(value)
        self.receive_bar.setFormat(ui('%p% уже готовых данных'))
        total=value.get('known_bytes',0);received=value.get('received_bytes',0)
        self.receive_bar.setValue(min(1000,int(received*1000/max(1,total))))
        text=ui('Получено ')+str(round(received/1024**2,1))+ui(' из ')+str(round(total/1024**2,1))+ui(' МБ готовых данных')
        if 'expected_units' in value:
            expected=value['expected_units'];local=value['received_units'];ready=value['server_ready_units']
            self.receive_units_bar.setValue(min(1000,int(local*1000/max(1,expected))))
            self.receive_units_bar.setFormat(ui('На компьютере ')+str(local)+' / '+str(expected)+ui(' · %p% всей партии'))
            text+=ui(' · на сервере ')+str(ready)+ui(', получено ')+str(local)+' / '+str(expected)+ui(' · ожидает получения ')+str(max(0,ready-local))
        if value.get('batch_id'):text=ui('Партия ')+value['batch_id'][:8]+' · '+text
        rate=value.get('bytes_per_second',0);text+=' · '+str(round(rate/1024**2,2))+ui(' МБ/с')
        if 'active' in value:text+=ui(' · потоков ')+str(value['active'])+' / '+str(value.get('workers',self.receive_workers.value()))
        if self.receive_queue:text+=ui(' · следующих партий ')+str(len(self.receive_queue))
        if value.get('ready_queue_eta_seconds') is not None:text+=ui(' · готовая очередь ≈')+str(round(value['ready_queue_eta_seconds']/60,1))+ui(' мин')
        self.receive_status.setText(text)
    def pause_receive(self):
        self.receive_hold=True
        if self.receive_task:self.receive_task.cancelled.set();self.receive_status.setText(ui('Завершаю текущие чтения и сохраняю части. Серверный расчёт продолжается.'))
        from .receive_target import save_target
        selected=self.selected_receive_target()
        targets=self.receive_queue+([self.receive_target] if self.receive_target else [])+([selected] if selected else [])
        for target in targets:
            target['receiving_intent']='PAUSE'
            try:save_target(self.cache,target)
            except Exception as error:self.receive_status.setText(ui('Пауза действует. Не удалось запомнить её для следующего открытия: ')+diagnostic(error))
        self.show_selected_receiving();self.update_actions()
    def save_handoff(self):
        project=self.projects.currentData()
        if not project or not self.client:return
        path,_=QFileDialog.getOpenFileName(self,ui('Сохранённый профиль проверенного сервера-получателя'),'','JSON (*.json)')
        if not path:return
        try:
            profile=read_json(path);target=dict(server_id=profile['expected_server'],workspace_id=profile['expected_workspace'])
            require(all(target.values()),'SERVER_BIND_REQUIRED',ui('Сначала проверьте и сохраните профиль получателя.'))
        except Exception as error:self.failed(error);return
        directory=QFileDialog.getExistingDirectory(self,ui('Папка для полного проверенного пакета переноса'))
        if not directory:return
        destination=Path(directory)/('compass-handoff-'+project['id'][:8]+'-'+target['workspace_id'][:8])
        def accept(value):
            self.status.setText(ui('Пакет сохранён и проверен; запись у источника закрыта: ')+value['directory']);QTimer.singleShot(50,self.load_projects)
        self.run_task(lambda progress:self.client.export_handoff(project['id'],target,destination,progress),accept)
    def prepare_application(self):
        try:
            source=self.source_provider() if self.source_provider else self.source
            require(source is not None,'PROJECT_REQUIRED',ui('Нужен исходный проект или его архив для чтения.'))
        except Exception as error:self.failed(error);return
        selected=self.model_sets.currentData()
        models=selected['model_set'] if selected else None
        if models:
            try:require(selected['binding']['project_id']==source['snapshot']['project_id'],'MODEL_PROJECT_MISMATCH',ui('Выберите архив проекта, для которого приняты эти модели.'))
            except Exception as error:self.failed(error);return
        else:models,_=QFileDialog.getOpenFileName(self,ui('Набор трёх финальных моделей этого проекта'),'','JSON (*.json)')
        if not models:return
        profiles,_=QFileDialog.getOpenFileName(self,ui('Замороженные профили 3D-применения'),'','JSON (*.json)')
        if not profiles:return
        directory=QFileDialog.getExistingDirectory(self,ui('Отдельная папка для подготовленного пакета'))
        if not directory:return
        destination=Path(directory)/('compass-3d-inputs-'+digest(dict(project=source['snapshot']['project_id'],models=models,profiles=profiles))[:12])
        seconds=self.hours.value()*3600
        def work(progress):
            from .application_bundle import build
            return build(source['snapshot'],source['directory'],models,profiles,destination,prepare_missing=bool(source.get('author_backends')),
                         author_backends=source.get('author_backends'),wall_seconds=seconds,progress=progress,cancel=self.task.cancelled)
        def accept(value):
            self.application_manifest.setText(value['manifest']);self.status.setText(ui('Пакет подготовлен: готово ')+str(value['ready_units'])+ui(' из ')+str(value['expected_units'])+ui(' единиц. Недоступные входы перечислены в отчёте.'))
        self.run_task(work,accept)

    def choose_comparison_raw(self):
        path=QFileDialog.getExistingDirectory(self,ui('Исходные CZI текущего проекта'))
        if path:self.comparison.raw.setText(path)

    def prepare_comparison(self):
        try:
            source=self.adaptive_source_context();selected=self.model_sets.currentData();models=self.comparison.models.text() or (selected['model_set'] if selected else '')
            if self.comparison.legacy_profile.text():source=dict(source,route_profiles_path=self.comparison.legacy_profile.text())
            require(models,'MODEL_SET_INCOMPLETE',ui('Выберите принятый набор моделей во вкладке 3 или укажите final-model-set.json.'))
            profile=self.profiles.currentData();require(not profile or profile['environment_kind']!='SYNTHETIC','ABC_SYNTHETIC',ui('Тестовый сервер создаёт аналитические входы при запуске. Реальные входы не передаются на тестовый сервер.'))
            base=self.base_weights.text() or source.get('checkpoint');scope=self.comparison.scope.currentData();native=self.comparison.raw.text() or None;destination=self.cache/'comparison-inputs'/new_id();seconds=self.hours.value()*3600
        except Exception as error:self.failed(error);return
        def work(progress):
            from .comparison_inputs import build
            return build(source,models,base,destination,scope=scope,native_root=native,wall_seconds=seconds,progress=progress)
        def accept(value):
            self.comparison.packet.setText(value['manifest']);self.comparison.models.setText(models);self.comparison.status.setText(ui('Подготовлено ')+str(value['ready_units'])+' / '+str(value['expected_units'])+ui(' заданий. Остальные сохранены с причинами блокировки. Настройки и GT закреплены; откройте вкладку 2 для папки возврата и вкладку 4 для GPU.'))
        self.run_task(work,accept)
    def restore_handoff(self):
        if not self.client:return
        path,_=QFileDialog.getOpenFileName(self,ui('Манифест подготовленного переноса'),'','JSON (*.json)')
        if not path:return
        try:
            manifest=read_json(path);operations={b['spec']['operation'] for b in manifest['batches']}
            selected=self.profiles.currentData();byid={}
            for operation in sorted(operations or {'FINETUNE_FIXED_50'}):
                matches=self.pool_profiles(operation,selected,allow_declared=True)
                byid.update({p['id']:p for p in matches})
            profiles=list(byid.values())
        except Exception as error:self.failed(error);return
        def accept(value):
            if self.migration and self.migration['state'].get('project_id')==value['project_id']:
                from .remote_inputs import accept_handoff_archive
                self.migration['state']=accept_handoff_archive(self.migration['marker'],manifest,value)
            self.status.setText(ui('Перенос проверен. Очередь восстановлена на паузе; продолжение запускается отдельно.'));QTimer.singleShot(50,self.load_projects)
        self.run_task(lambda progress:self.client.import_handoff(Path(path).parent,[p['id'] for p in profiles],progress),accept)
    def reject(self):
        self.closing=True
        if not self.xy.shutdown_ready():QTimer.singleShot(200,self.reject);return
        if self.receive_task:self.receive_task.cancelled.set()
        if self.task:self.task.cancelled.set()
        if self.task or self.receive_task:
            self.status.setText(ui('Завершаю текущие запросы; полученные части сохраняются.'));return
        self.timer.stop()
        if self.tunnel:self.tunnel.close()
        super().reject()
    def closeEvent(self,event):
        self.closing=True
        if not self.xy.shutdown_ready():QTimer.singleShot(200,self.close);event.ignore();return
        if self.receive_task:self.receive_task.cancelled.set()
        if self.task:self.task.cancelled.set()
        if self.task or self.receive_task:
            self.status.setText(ui('Завершаю текущие запросы. Серверный расчёт продолжается в пределах бюджета.'));event.ignore();return
        self.timer.stop()
        if self.tunnel:self.tunnel.close()
        super().closeEvent(event)
