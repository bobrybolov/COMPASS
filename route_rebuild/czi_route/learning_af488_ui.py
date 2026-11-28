"""Prepare, review and admit the AF488 CHECK from the application window."""

from .ui_text import ui, join_text, diagnostic
from pathlib import Path
from threading import Event

from PySide6.QtWidgets import QHBoxLayout, QHeaderView, QVBoxLayout
from .qt_text import QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem

from .adaptive_ui import Task
from .analysis_contracts import verify_sealed
from .core import check_cancel
from .remote_contracts import read_json, require
from . import experiment_manager as E, learning_af488 as AF, learning_af488_check as CHECK


class CheckDialog(QDialog):
    def __init__(self, experiment, project_ids, parent=None):
        super().__init__(parent)
        self.root=Path(experiment)
        self.projects=tuple(project_ids)
        self.audit=len(self.projects)==1
        self.task=None
        self.cancel=None
        self.folder=None
        self.release=None
        self.report=None
        self.setWindowTitle(ui('Общий AF488 · CHECK проекта') if self.audit else ui('Общий AF488 · проверка двух проектов'))
        self.resize(950,650)
        layout=QVBoxLayout(self)
        intro=QLabel(ui('Проверка четырёх CHECK на действующем комплекте и его допусках.') if self.audit else
            ui('Закрепите веса, сборку и допуски. Допуск к проектам появляется после полного CHECK двух животных.'))
        intro.setWordWrap(True)
        layout.addWidget(intro)
        base=E.read(self.root)
        layout.addWidget(QLabel(ui('Проекты · ')+join_text(', ', (base['projects'][p]['biological_unit_id'] for p in self.projects))))
        form=QFormLayout()
        layout.addLayout(form)
        self.model=QComboBox()
        for mid,model in base['models'].items():
            if model['route']=='XY' and model['target']==AF.TARGET and model['status']=='FINAL_MODEL_READY':
                self.model.addItem(join_text(' · ', ([model['data_environment'],*model['trained_biological_units'],mid[:12]])),mid)
        if not self.audit:form.addRow(ui('Веса AF488'),self.model)
        self.assembly=QLineEdit()
        if not self.audit:self.file_row(form,ui('Замороженная сборка Z'),self.assembly)
        default_weights=Path.home()/'.cellpose/models/cpsam_v2'
        self.base_weights=QLineEdit(str(default_weights) if default_weights.is_file() else '')
        if not self.audit:self.file_row(form,ui('Исходные веса BASE'),self.base_weights,filter=ui('Файлы (*)'))
        self.baseline=QLineEdit()
        if not self.audit:self.file_row(form,ui('Отчёт BASE на четырёх TRAIN'),self.baseline)
        self.output=QLineEdit(str(self.root/'af488-checks'))
        form.addRow(ui('Рабочая папка'),self.output)
        self.status=QLabel(ui('Подготовьте CHECK выбранного проекта.') if self.audit else
            ui('Выберите два проекта, веса и отчёт BASE на TRAIN.'))
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.table=QTableWidget(0,7,self)
        self.table.setHorizontalHeaderLabels([ui('Образец'),ui('Стек'),'3D AP50','3D AP75',ui('P10 · прогноз'),'P10 · GT',ui('Состояние')])
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table,1)
        buttons=QHBoxLayout()
        layout.addLayout(buttons)
        self.train=QPushButton(ui('Рассчитать BASE на TRAIN'))
        self.train.clicked.connect(self.calculate_baseline)
        self.train.setVisible(not self.audit)
        self.prepare=QPushButton(ui('Подготовить CHECK'))
        self.prepare.clicked.connect(self.stage)
        self.run=QPushButton(ui('Вычислить здесь'))
        self.run.clicked.connect(self.execute)
        open_check=QPushButton(ui('Открыть рабочую папку CHECK…'))
        open_check.clicked.connect(self.open_check)
        self.accept_release=QPushButton(ui('Допустить и применять автоматически'))
        self.accept_release.clicked.connect(self.publish)
        self.accept_release.setVisible(not self.audit)
        self.stop=QPushButton(ui('Пауза'))
        self.stop.clicked.connect(self.pause)
        self.open_button=open_check
        for button in (self.train,self.prepare,self.run,self.open_button,self.accept_release,self.stop):
            button.setAutoDefault(False)
            buttons.addWidget(button)
        self.controls=(self.train,self.prepare,self.run,self.open_button,self.accept_release)
        self.run.setEnabled(False)
        self.accept_release.setEnabled(False)
        self.stop.setEnabled(False)

    def file_row(self,form,name,edit,*,filter='JSON (*.json)'):
        row=QHBoxLayout()
        row.addWidget(edit,1)
        button=QPushButton(ui('Выбрать…'))
        def pick():
            path=QFileDialog.getOpenFileName(self,name,filter=filter)[0]
            if path:edit.setText(path)
        button.clicked.connect(pick)
        row.addWidget(button)
        form.addRow(name,row)

    def work(self,action,complete,caption):
        if self.task:return
        self.status.setText(caption)
        for widget in self.controls:widget.setEnabled(False)
        self.cancel=Event()
        self.stop.setEnabled(True)
        task=Task(lambda:action(self.cancel),self)
        self.task=task
        def finish():
            self.task=None
            self.cancel=None
            task.deleteLater()
            self.train.setEnabled(True)
            self.prepare.setEnabled(True)
            self.open_button.setEnabled(True)
            self.run.setEnabled(self.folder is not None and self.report is not None
                                and len(self.report['rows']) < self.report['expected'])
            self.accept_release.setEnabled(not self.audit and bool(self.report and self.report['passed']))
            self.stop.setEnabled(False)
            if self.release:
                self.accept()
        def accept_result(value):
            try:complete(value)
            except Exception as error:self.status.setText(diagnostic(error))
        task.done.connect(accept_result)
        task.failed.connect(lambda error:self.status.setText(diagnostic(error)))
        task.finished.connect(finish)
        task.start()

    def assembly_from(self,path):
        from .learning_assembly import from_selected_set, validate_authority
        value=read_json(path)
        return (validate_authority(value) if value.get('schema')=='compass.experiment-assembly/1'
                else from_selected_set(self.root,path,self.projects,targets=[AF.TARGET]))

    def calculate_baseline(self):
        import uuid
        assembly=self.assembly.text().strip()
        weights=self.base_weights.text().strip()
        destination=self.output.text().strip()
        def build(cancel):
            require(len(self.projects)==2 and assembly and weights and destination,
                    'AF488_INPUTS',ui('Выберите два проекта, профиль Z и исходные веса BASE.'))
            check_cancel(cancel)
            folder=CHECK.stage_baseline(self.root,Path(destination)/('train-'+str(uuid.uuid4())),
                                        self.projects,self.assembly_from(assembly),weights)
            CHECK.execute_baseline(folder,boundary=lambda:check_cancel(cancel))
            return folder/'TRAIN_BASELINE.json'
        def ready(path):
            self.baseline.setText(str(path))
            self.status.setText(ui('Пределы CHECK рассчитаны на четырёх TRAIN. Подготовьте CHECK.'))
        self.work(build,ready,ui('Рассчитываю BASE на четырёх TRAIN…'))

    def stage(self):
        model=self.model.currentData()
        assembly=self.assembly.text().strip()
        baseline=self.baseline.text().strip()
        destination=self.output.text().strip()
        if self.audit:
            def audit(cancel):
                require(destination,'AF488_INPUTS',ui('Укажите рабочую папку CHECK.'))
                candidate=AF.project_audit(self.root,self.projects[0])
                check_cancel(cancel)
                path=CHECK.stage(self.root,destination,candidate)
                return path,candidate,CHECK.read_result(path)
            self.work(audit,self.show_result,ui('Сверяю четыре CHECK и действующий комплект AF488…'))
            return
        def build(cancel):
            require(len(self.projects)==2 and model and assembly and baseline and destination,
                    'AF488_INPUTS',ui('Выберите два проекта, модель, профиль Z, отчёт TRAIN и рабочую папку.'))
            base=E.read(self.root)
            authority=self.assembly_from(assembly)
            proof=verify_sealed(read_json(baseline),CHECK.BASELINE)
            check_ids=[s['id'] for s in E.latest_sources(base) if s['target']==AF.TARGET and s['role']=='CHECK'
                       and E.canonical(base,s['project_id']) in self.projects]
            candidate=AF.freeze(self.root,model,authority,check_ids,CHECK.checked_baseline(self.root,authority,proof,self.projects),
                                protocol=CHECK.BASELINE+': '+proof['id'],baseline=proof)
            check_cancel(cancel)
            path=CHECK.stage(self.root,destination,candidate)
            return path,candidate,CHECK.read_result(path)
        self.work(build,self.show_result,ui('Фиксирую оператор, допуски и восемь CHECK…'))

    def execute(self):
        folder=self.folder
        self.work(lambda cancel:(folder,CHECK.work_plan(folder)['candidate'],
                                 CHECK.execute(folder,boundary=lambda:check_cancel(cancel))),
                  self.show_result,ui('Вычисляю CHECK. Готовые стеки сохраняются для продолжения…'))

    def open_check(self):
        path=QFileDialog.getExistingDirectory(self,ui('Полученная рабочая папка CHECK'))
        if path:
            folder=Path(path)
            def open_result(_):
                candidate=CHECK.work_plan(folder)['candidate']
                require(set(candidate['check_projects'])==set(self.projects),'AF488_CHECK_ROSTER',
                        ui('Выбранная папка CHECK относится к другому составу проектов.'))
                return folder,candidate,CHECK.read_result(folder)
            self.work(open_result,self.show_result,ui('Сверяю прогнозы и отчёт CHECK…'))

    def show_result(self,value):
        self.folder,candidate,self.report=value
        report=self.report
        sources={r['id']:r for r in candidate['check_sources']}
        rows={r['source_id']:r for r in report['rows']}
        failures={}
        for failure in report['failures']:
            if failure.get('source_id'):
                failures.setdefault(failure['source_id'],[]).append(failure['reason'])
        self.table.setRowCount(report['expected'])
        ordered=sorted(candidate['check_sources'],key=lambda s:(s['biological_unit_id'],s['scene_id']))
        for i,source in enumerate(ordered):
            row=rows.get(source['id'],{})
            cells=[source['biological_unit_id'],source['scene_id'][:16],*(row.get(k) for k in ('ap50','ap75','N_pred','N_GT')),
                   join_text(', ', (failures.get(source['id'],()))) or ui('Готов')]
            for j,value in enumerate(cells):
                text='—' if value is None else f'{value:.3f}' if isinstance(value,float) else str(value)
                self.table.setItem(i,j,QTableWidgetItem(text))
        if report['passed']:
            status=ui('Допустим')
        elif len(report['rows'])<report['expected']:
            status=ui('Ожидаются результаты')
        else:
            status=ui('Комплект не прошёл допуск')
        reasons=join_text(', ', (sorted({r['reason'] for r in report['failures']})))
        names={row['canonical_project_id']:sources[row['source_id']]['biological_unit_id'] for row in report['rows']}
        details=[ui('{0}: смещение {1:+.4g}, средняя |ошибка| {2:.4g}', (names[pid]), (value['bias']), (value['mean_abs_error']))
                 for pid,value in report['groups'].items()]
        if report['between_project_bias'] is not None:
            details.append(ui('Разница смещений {0:.4g} при пределе {1:.4g}', (report['between_project_bias']), (candidate['limits']['max_between_project_bias'])))
        self.status.setText(ui('{0} · {1}/{2} стеков. {3}', (status), (report['checked']), (report['expected']), (reasons))
            + ('\n'+join_text(' · ', (details))+ui(' обнаружений/мм³') if details else ''))

    def publish(self):
        folder=self.folder
        def save(cancel):
            check_cancel(cancel)
            return AF.publish(self.root,folder)
        def done(key):
            self.release=key
        self.work(save,done,ui('Публикую проверенный AF488 для эксперимента…'))

    def pause(self):
        if self.cancel:self.cancel.set()

    def reject(self):
        if not self.task:super().reject()
