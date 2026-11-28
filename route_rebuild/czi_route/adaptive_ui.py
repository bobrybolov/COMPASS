"""Local adaptive training controls; server counterpart lives in the same jobs GUI."""

from .ui_text import ui, join_text, diagnostic
import json,sys,html
from pathlib import Path
from PySide6.QtCore import QThread,Signal,QTimer
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout
from .qt_text import QWidget, QFormLayout, QLabel, QLineEdit, QPushButton, QComboBox, QSpinBox, QFileDialog, QPlainTextEdit, QTextBrowser, QTabWidget
from .core import RouteError
from .remote_contracts import read_json
from .operation_progress import work_row
from .adaptive_local import reconcile
from .operation_progress_ui import OperationProgress

class Task(QThread):
    done=Signal(object);failed=Signal(object)
    def __init__(self,fn,parent):super().__init__(parent);self.fn=fn
    def run(self):
        try:self.done.emit(self.fn())
        except Exception as e:self.failed.emit(e)

class AdaptiveTrainingPage(QWidget):
    failed=Signal(object)
    def __init__(self):
        super().__init__();self.project=None;self.busy=False;self.task=None;self.run=None;self._report_stamp=None
        layout=QVBoxLayout(self);label=QLabel(ui('Адаптивное обучение по двум TRAIN · P08/0.5\nДва взаимных обучения → выбор длительности → новая финальная модель на обоих TRAIN. Без улучшения финальное обучение не запускается. CHECK не участвует.'))
        label.setWordWrap(True);layout.addWidget(label)
        self.options_toggle=QPushButton(ui('Скрыть входы и настройки'));layout.addWidget(self.options_toggle)
        self.setup_widget=QWidget();setup=QVBoxLayout(self.setup_widget);setup.setContentsMargins(0,0,0,0);layout.addWidget(self.setup_widget)
        self.options_toggle.clicked.connect(lambda:self.show_options(self.setup_widget.isHidden()))
        form=QFormLayout();setup.addLayout(form);self.mode=QComboBox();self.mode.addItem(ui('Полный Cellpose · локальный CPU'),'REAL');self.mode.addItem(ui('Искусственные 3D-данные · проверка маршрута'),'SYNTHETIC');form.addRow(ui('Режим'),self.mode)
        self.input=QLineEdit();self.profile=QLineEdit();self.base=QLineEdit(str(Path.home()/'.cellpose/models/cpsam_v2'))
        candidate=Path.home()/'.local/share/compass-czi63x/environments/cellpose-cpu-py312-candidate-v2/bin/python';self.python=QLineEdit(str(candidate if candidate.exists() else sys.executable))
        for title,edit in [(ui('Два TRAIN'),self.input),(ui('Исходные cpsam_v2 веса'),self.base),(ui('Python вычислительной среды'),self.python)]:
            row=QHBoxLayout();row.addWidget(edit);button=QPushButton(ui('Выбрать…'));button.clicked.connect(lambda checked=False,e=edit:self.choose(e));row.addWidget(button);form.addRow(title,row)
        self.profile.setReadOnly(True);self.profile.setPlaceholderText(ui('Будут рассчитаны из текущего проекта при запуске'));form.addRow(ui('Настройки 3D-проверки TRAIN'),self.profile)
        self.freeze=QPushButton(ui('Подготовить настройки из проекта'));self.freeze.clicked.connect(self.freeze_profile);setup.addWidget(self.freeze)
        self.profile_note=QLabel(ui('Автоматически: два TRAIN, физические размеры объектов, отдельные настройки двух внутренних проверок. CHECK не используется.'));self.profile_note.setWordWrap(True);setup.addWidget(self.profile_note)
        self.seed=QSpinBox();self.seed.setRange(0,2**31-4097);self.seed.setValue(42);form.addRow('Seed',self.seed)
        self.hours=QSpinBox();self.hours.setRange(1,168);self.hours.setValue(24);form.addRow(ui('Лимит задания, часов'),self.hours)
        note=QLabel(ui('Три канала выполняются последовательно. Проверка каждые 10 эпох; до 100 эпох на fold. Для CPU нужны не менее 7 ГиБ свободной RAM и рассчитанный запас диска. Для сервера используйте «Сервер · задания».'));note.setWordWrap(True);setup.addWidget(note)
        row=QHBoxLayout();self.start=QPushButton(ui('Запустить адаптивное обучение'));self.pause=QPushButton(ui('Пауза с сохранением'));self.resume=QPushButton(ui('Продолжить'));self.cancel=QPushButton(ui('Отменить'))
        for b in (self.start,self.pause,self.resume,self.cancel):row.addWidget(b)
        layout.addLayout(row);self.runs=QComboBox();layout.addWidget(self.runs)
        self.summary=QLabel(ui('Адаптивных запусков пока нет.'));self.summary.setWordWrap(True);layout.addWidget(self.summary);self.card=OperationProgress();layout.addWidget(self.card)
        self.details=QPlainTextEdit();self.details.setReadOnly(True);self.report=QTextBrowser();self.report.setOpenExternalLinks(False);views=QTabWidget();views.addTab(self.report,ui('Отчёт'));views.addTab(self.details,ui('Подробности'));layout.addWidget(views,1)
        self.start.clicked.connect(self.start_run);self.pause.clicked.connect(lambda:self.send_control('PAUSE'));self.cancel.clicked.connect(lambda:self.send_control('CANCEL'));self.resume.clicked.connect(self.resume_run)
        self.runs.currentIndexChanged.connect(self.refresh);self.mode.currentIndexChanged.connect(self.update_actions)
        self.timer=QTimer(self);self.timer.setInterval(1500);self.timer.timeout.connect(self.refresh);self.timer.start();self.update_actions()
    def show_options(self,visible):
        self.setup_widget.setVisible(visible)
        self.options_toggle.setText(ui('Скрыть входы и настройки') if visible else ui('Показать входы и настройки нового запуска'))
        self.start.setText(ui('Запустить адаптивное обучение') if visible else ui('Новый запуск…'))
    def profile_context(self):
        from .remote_inputs import snapshot
        return dict(snapshot=snapshot(self.project),directory=str(self.project.directory))
    def profile_error(self,error,retry):
        from .adaptive_profile_ui import confirm_project_facts
        if getattr(error,'code',None)!='ADAPTIVE_PROJECT_FACTS_REQUIRED':self.failed.emit(error);return None
        declarations=confirm_project_facts(self,error)
        if declarations is None:self.profile_note.setText(ui('Настройки не подготовлены: сведения о TRAIN не подтверждены.'));return None
        return lambda:retry(declarations)
    def show_profile(self,path):
        from .adaptive_profiles import describe
        self.profile.setText(str(path));self.profile_note.setText(describe(path));self.summary.setText(ui('Настройки 3D-проверки TRAIN подготовлены. Можно запускать обучение.'))
    def freeze_profile(self,checked=False,*,declarations=None):
        if not self.project:return
        context=self.profile_context();path=self.input.text();directory=self.project.directory/'training/adaptive_profiles'
        from .adaptive_profiles import prepare
        self.execute(lambda:prepare(path,context,directory,declarations=declarations),self.show_profile,
                     lambda e:self.profile_error(e,lambda d:self.freeze_profile(declarations=d)))
    def choose(self,edit):
        path,_=QFileDialog.getOpenFileName(self,ui('Выберите вход'),edit.text())
        if path:edit.setText(path)
    def set_project(self,project):
        if project is self.project:return
        self.project=project;self.runs.clear();self.run=None
        self.profile.clear();self.profile_note.setText(ui('Настройки будут автоматически рассчитаны из текущего проекта перед новым запуском.'))
        if project:
            self.input.setText(project.setting('real_train_input_manifest',''));self.refresh_runs()
        self.update_actions()
    def set_busy(self,busy):self.busy=busy;self.update_actions()
    def update_actions(self,*_):
        idle=not self.busy and self.task is None;self.start.setEnabled(bool(self.project and idle))
        synthetic=self.mode.currentData()=='SYNTHETIC'
        self.freeze.setEnabled(bool(self.project and idle and not synthetic))
        for edit in (self.input,self.profile,self.base):edit.setEnabled(idle and not synthetic)
        self.python.setEnabled(idle);self.mode.setEnabled(idle)
        state=read_json(self.run/'status.json')['state'] if self.run and (self.run/'status.json').exists() else None
        self.pause.setEnabled(bool(idle and state=='RUNNING'));self.cancel.setEnabled(bool(idle and self.run and state not in ('COMPLETE','CANCELLED')))
        self.resume.setEnabled(bool(idle and state in ('PAUSED','PAUSED_DISK','FAILED','PENDING','WAIT_RESOURCE','INTERRUPTED')))
    def execute(self,fn,accept,on_error=None):
        if self.task:return
        task=Task(fn,self);self.task=task;self.update_actions();task.done.connect(accept)
        errors=[]
        def fail(error):
            self.summary.setText(ui('Действие не выполнено: ')+diagnostic(error))
            errors.append(error)
        task.failed.connect(fail)
        def done():
            self.task=None;task.deleteLater();self.update_actions()
            # A modal dialog spins a nested event loop. Resolve it only after
            # finished, otherwise finished can race ahead of its retry decision.
            if errors:
                if on_error:
                    retry=on_error(errors[0])
                    if retry:QTimer.singleShot(0,retry)
                else:self.failed.emit(errors[0])
        task.finished.connect(done);task.start()
    def start_run(self,checked=False,*,declarations=None):
        if not self.project:return
        if self.setup_widget.isHidden():self.show_options(True);return
        project=self.project.directory;input_path=self.input.text();base=self.base.text();python=self.python.text();seed=self.seed.value();wall_seconds=self.hours.value()*3600;synthetic=self.mode.currentData()=='SYNTHETIC';context=self.profile_context() if not synthetic else None
        def fn():
            from .adaptive_local import create,launch
            from .adaptive_profiles import prepare
            profile=prepare(input_path,context,project/'training/adaptive_profiles',declarations=declarations) if not synthetic else ''
            root=create(project,input_path,base,profile,synthetic=synthetic,seed=seed,wall_seconds=wall_seconds);launch(root,python);return root
        def accept(root):
            if not synthetic:self.show_profile(read_json(root/'launch-plan.json')['validation_profile'])
            self.refresh_runs(root);self.summary.setText(ui('Запуск принят Ubuntu. Состояние сервиса и сохранения появится здесь.'))
        self.execute(fn,accept,lambda e:self.profile_error(e,lambda d:self.start_run(declarations=d)))
    def send_control(self,intent):
        if not self.run:return
        from .adaptive_local import control
        control(self.run,intent);self.summary.setText(ui('Запрошена ')+(ui('пауза с сохранением') if intent=='PAUSE' else ui('отмена'))+ui(' · ожидается подтверждение исполнителя.'))
    def resume_run(self):
        if not self.run:return
        root=self.run;python=self.python.text()
        def fn():
            from .adaptive_local import control,launch
            control(root,'RUN');return launch(root,python)
        self.execute(fn,lambda _:self.summary.setText(ui('Продолжение передано исходному запуску.')))
    def refresh_runs(self,prefer=None):
        old=prefer or self.runs.currentData();self.runs.blockSignals(True);self.runs.clear()
        if self.project:
            for path in sorted((self.project.directory/'training/adaptive_runs').glob('*/launch-plan.json')):
                self.runs.addItem(path.parent.name[:8],str(path.parent))
                if str(path.parent)==str(old):self.runs.setCurrentIndex(self.runs.count()-1)
        self.runs.blockSignals(False)
        if self.runs.count():self.show_options(False)
        self.refresh()
    def refresh(self):
        value=self.runs.currentData();self.run=Path(value) if value else None
        if not self.run:self.update_actions();return
        try:
            plan=read_json(self.run/'launch-plan.json');state=reconcile(self.run);progress=read_json(self.run/'progress.json') if (self.run/'progress.json').exists() else {}
            row=work_row('FINETUNE_ADAPTIVE',progress,None,state=state['state'],environment=plan['environment_kind'])
            self.card.show_snapshot(dict(id=self.run.name,operation='FINETUNE_ADAPTIVE',scope=dict(done=state.get('models'),total=3,unit='models',states={}),rows=[row],observed_at=progress.get('at'),environment_kind=plan['environment_kind']))
            labels={'COMPLETE':ui('Завершено'),'RUNNING':ui('Выполняется'),'PENDING':ui('Готов к запуску'),'PAUSED':ui('Пауза'),'PAUSED_DISK':ui('Пауза: нет места'),'FAILED':ui('Ошибка'),'WAIT_RESOURCE':ui('Ресурс занят'),'INTERRUPTED':ui('Прервано'),'OUTCOME_UNKNOWN':ui('Исход не подтверждён'),'CANCELLED':ui('Отменено')}
            text=labels.get(state.get('view_state',state['state']),state['state'])+ui(' · моделей ')+str(state.get('models',0))+' / 3'
            if state.get('reason'):text+=' · '+state['reason']
            if state.get('model_set'):text+=ui(' · набор для применения: ')+state['model_set']
            self.summary.setText(text);report=self.run/'report.json';stamp=(str(self.run),report.stat().st_mtime_ns) if report.exists() else (str(self.run),state['state'])
            if stamp!=self._report_stamp:
                self._report_stamp=stamp
                if report.exists():
                    value=read_json(report);rows=[]
                    reasons={'PLATEAU':ui('Plateau после двух снижений LR'),'LIMIT_REACHED':ui('Достигнут предел поиска'),'VALIDATION_DETERIORATION':ui('Две проверки с ухудшением')}
                    for result in value['targets']:
                        policy=result['selection'];name={'488_soma':'AF488','647_soma':'AF647','DAPI_nucleus':'DAPI'}[result['target']]
                        rows.append('<tr><td>'+name+'</td><td>'+(ui('Модель готова') if result['model'] else ui('Нет улучшения TRAIN'))+'</td><td>'+str(policy['selected_epochs'] if policy['selected_epochs'] is not None else '—')+'</td><td>'+str(policy['final_updates'] if policy['final_updates'] is not None else '—')+'</td><td>'+html.escape(reasons.get(policy['stop_reason'],policy['stop_reason']))+'</td></tr>')
                    self.report.setHtml(ui('<h3>Адаптивное обучение по двум TRAIN</h3><p>')+(ui('Искусственные3D данные, тестовая модель.') if value['environment_kind']=='SYNTHETIC' else ui('Полный Cellpose-SAM. Внутренний выбор длительности использует только два TRAIN.'))+ui('</p><table border="1" cellpadding="6"><tr><th>Канал</th><th>Результат</th><th>Эпохи final</th><th>Обновления final</th><th>Причина завершения</th></tr>')+join_text('', (rows))+ui('</table><p>25 обновлений на эпоху одного TRAIN/fold;50 на эпоху финального обучения. Проверочные CHECK не читались. Эти внутренние метрики не являются независимой оценкой качества.</p><p>Полный журнал: ')+html.escape(str(report))+'</p>')
                    self.details.setPlainText(json.dumps(dict(report=str(report),model_set=value.get('model_set'),targets=[dict(target=r['target'],state=r['state'],selection=r['selection'],model=r['model']) for r in value['targets']]),indent=2,ensure_ascii=False))
                else:self.report.setHtml(ui('<p>Отчёт появится после завершения трёх каналов. Этап и сохранённая доза показаны выше.</p>'));self.details.setPlainText(json.dumps(dict(plan=plan,state=state),indent=2,ensure_ascii=False))
        except Exception as e:self.summary.setText(ui('Состояние пока не прочитано: ')+diagnostic(e))
        self.update_actions()
