"""D05 model/project selection and paged compute/receive/verification monitor."""

from .learning_gui_support import language_bar,bounded_header,label as route_label,reason
from .ui_text import ui, join_text, diagnostic
from pathlib import Path
from PySide6.QtCore import Qt,QSignalBlocker,QTimer,Signal
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView
from PySide6 import QtWidgets
from .qt_text import text_value, source_text, QDialog, QFormLayout, QLabel, QComboBox, QListWidget, QListWidgetItem, QLineEdit, QCheckBox, QPushButton, QSpinBox, QFileDialog, QMessageBox, QTableWidget, QTableWidgetItem, QProgressBar
from .adaptive_ui import Task
from .core import TARGETS,atomic_json
from .learning_ui import NAMES
from .remote_contracts import read_json,require,digest
from . import experiment_manager as E,learning_application as A


class Wizard(QDialog):
    created=Signal(object)
    def __init__(self,experiment,parent=None,*,snapshot=None,preferred=None,project_ids=(),remote_provider=None,assignment_keys=(),preferred_common=None):
        super().__init__(parent);self.experiment=Path(experiment);self.value=snapshot or E.read(experiment);self.provider=remote_provider
        self.task=None;self.preview_task=None;self.preview_value=None;self.pending=False;self.serial=0;self.dialogs=[]
        self.assignment_keys = tuple(assignment_keys)
        self.setWindowTitle(ui('Применить модели к выбранным проектам'));self.resize(1020,780)
        layout=QVBoxLayout(self);self.language_selector=language_bar(self,layout);intro=QLabel(ui('Новое обучение не запускается. Выберите сохранённые готовые модели и проекты.\nНовая generation сохранит прежние маски, QC и сводки. Полный возврат включает W, поля и манифесты.'));intro.setWordWrap(True);layout.addWidget(intro)
        form=QFormLayout();layout.addLayout(form);self.branch=QComboBox();self.branch.addItem(ui('AS_PROCESSED · локальная ветвь'),'AS_PROCESSED');self.branch.addItem(ui('COMMON_FROZEN · общий измерительный комплект'),'COMMON_FROZEN');form.addRow(ui('Ветвь'),self.branch)
        self.common=QComboBox();self.common.addItem(ui('Выберите зарегистрированный общий комплект'),None)
        self.branch.addItem(ui('Общий AF488 · автоматически'),'AUTO_AF488')
        for key,c in self.value['common_sets'].items():self.common.addItem(c['title']+' · '+key[:12],key)
        common_line=QHBoxLayout();common_line.addWidget(self.common,1);self.publish=QPushButton(ui('Создать общий комплект…'));self.publish.clicked.connect(self.publish_common);common_line.addWidget(self.publish)
        af488=QPushButton(ui('Проверить общий AF488…'));af488.clicked.connect(self.check_af488);common_line.addWidget(af488)
        form.addRow(ui('Общий комплект'),common_line)
        self.models={}
        for t in TARGETS:
            box=QComboBox();box.addItem(ui('Канал не выбран'),None)
            for mid,m in self.value['models'].items():
                if m['target']==t and m['status']=='FINAL_MODEL_READY':box.addItem(m['route']+' · '+m['data_environment']+' · n '+join_text(', ', (m['trained_biological_units']))+' · '+mid[:12],mid)
            if preferred and preferred.get(t):box.setCurrentIndex(max(0,box.findData(preferred[t])))
            self.models[t]=box;form.addRow(NAMES[t],box);box.currentIndexChanged.connect(self.changed)
        self.projects=QListWidget();self.projects.setMaximumHeight(155);layout.addWidget(QLabel(ui('Проекты применения · отмеченные проекты, все их сцены')));layout.addWidget(self.projects)
        for pid,p in self.value['projects'].items():
            if p['archived']:continue
            row=QListWidgetItem(p['biological_unit_id']+' · '+p['title']+' · '+p['environment']);row.setData(Qt.UserRole,pid);row.setFlags(row.flags()|Qt.ItemIsUserCheckable);row.setCheckState(Qt.Checked if pid in project_ids else Qt.Unchecked);self.projects.addItem(row)
        form=QFormLayout();layout.addLayout(form);self.xy_only=QCheckBox(ui('Только независимые XY · без 3D подсчёта'));form.addRow(self.xy_only)
        line=QHBoxLayout();self.assembly=QLineEdit();self.assembly.setPlaceholderText(ui('Готовый donor bundle; для SYN — явно объявленный G0'));line.addWidget(self.assembly,1)
        self.assembly_picker=QPushButton(ui('Выбрать сборку…'));self.assembly_picker.clicked.connect(self.pick_assembly);line.addWidget(self.assembly_picker);form.addRow(ui('Сборка Z'),line)
        self.where=QComboBox();self.where.addItem(ui('Этот компьютер'),'LOCAL');self.where.addItem(ui('Удалённый сервер · отдельный профиль'),'REMOTE');form.addRow(ui('Вычисление'),self.where)
        self.config=QLineEdit();self.config.setPlaceholderText(ui('Сохранённое подключение «Сервер · задания»'));line=QHBoxLayout();line.addWidget(self.config,1);pick=QPushButton(ui('Подключение…'));pick.clicked.connect(self.pick_config);line.addWidget(pick);form.addRow(ui('Сервер'),line)
        self.useg=QLineEdit('/home/ivan/Projects/czi-route-rebuild-20261028/environments/useg-017-py312-v1/bin/python');form.addRow(ui('Среда uSegment3D'),self.useg)
        self.hours=QSpinBox();self.hours.setRange(1,168);self.hours.setValue(24);form.addRow(ui('Общий лимит, часов'),self.hours)
        self.preview=QLabel(ui('Выберите модели и проекты.'));self.preview.setTextFormat(Qt.PlainText);self.preview.setWordWrap(True);layout.addWidget(self.preview)
        line=QHBoxLayout();layout.addLayout(line);self.go=QPushButton(ui('Закрепить и обработать выбранные проекты'));self.go.setEnabled(False);self.go.clicked.connect(self.start);line.addWidget(self.go);self.close_button=QPushButton(ui('Закрыть'));self.close_button.clicked.connect(self.reject);line.addWidget(self.close_button)
        if not self.assignment_keys:
            self.local_dataset=QPushButton(ui('Весь датасет с допуском CHECK…'))
            self.local_dataset.setObjectName('openLocalDataset')
            self.local_dataset.clicked.connect(self.open_local_dataset)
            line.insertWidget(0,self.local_dataset)
        self.debounce=QTimer(self);self.debounce.setSingleShot(True);self.debounce.timeout.connect(self.request_preview)
        self.projects.itemChanged.connect(self.changed);self.xy_only.toggled.connect(self.changed);self.assembly.textChanged.connect(self.changed)
        self.branch.currentIndexChanged.connect(self.common_changed);self.common.currentIndexChanged.connect(self.common_changed);self.where.currentIndexChanged.connect(self.changed)
        for b in self.findChildren(QtWidgets.QPushButton):b.setAutoDefault(False)
        from . import learning_af488 as AF
        kinds={self.value['projects'][p]['environment'] for p in self.ids()}
        if self.assignment_keys:
            self.branch.addItem(ui('Закреплённые поканальные выпуски'),'CATALOG_CHANNELS')
            self.branch.setCurrentIndex(self.branch.findData('CATALOG_CHANNELS'))
            self.branch.setEnabled(False)
            self.projects.setEnabled(False)
            self.publish.setEnabled(False)
            af488.setEnabled(False)
        elif not preferred and len(kinds)==1 and AF.active(self.value,next(iter(kinds))):
            self.branch.setCurrentIndex(self.branch.findData('AUTO_AF488'))
        if preferred_common and preferred_common in self.value['common_sets']:
            self.common.setCurrentIndex(self.common.findData(preferred_common))
            self.branch.setCurrentIndex(self.branch.findData('COMMON_FROZEN'))
        self.common_changed()

    def ids(self):return [self.projects.item(i).data(Qt.UserRole) for i in range(self.projects.count()) if self.projects.item(i).checkState()==Qt.Checked]
    def open_local_dataset(self):
        from .experiment_local_application_ui import LocalDatasetDialog
        from .learning_ui import keep_dialog
        dialog=keep_dialog(self.dialogs,LocalDatasetDialog(self.experiment,self.value,self,selected=self.ids()))
        dialog.show()

    def model_ids(self):return {t:b.currentData() for t,b in self.models.items() if b.currentData()}
    def selection(self):
        branch=self.branch.currentData()
        auto=branch=='AUTO_AF488'
        return dict(project_ids=self.ids(),models={} if auto or self.assignment_keys else self.model_ids(),
                    branch='COMMON_FROZEN' if auto else branch,
                    common_set_id=self.common.currentData() if branch=='COMMON_FROZEN' else None,
                    xy_only=self.xy_only.isChecked(),assembly_path=self.assembly.text().strip(),assignment_keys=self.assignment_keys)
    def changed(self,*_):
        self.serial+=1;self.preview_value=None;self.go.setEnabled(False);self.pending=True;self.debounce.start(200)
    def common_changed(self,*_):
        branch=self.branch.currentData();common=branch!='AS_PROCESSED';key=self.common.currentData()
        self.common.setEnabled(branch=='COMMON_FROZEN')
        for box in self.models.values():box.setEnabled(not common)
        self.xy_only.setEnabled(not common);self.assembly.setEnabled(not common)
        self.assembly_picker.setEnabled(not common)
        if common:
            self.xy_only.setChecked(False)
            if key and branch=='COMMON_FROZEN':
                models=self.value['common_sets'][key]['models']
                for t,box in self.models.items():
                    box.setCurrentIndex(max(0,box.findData(models.get(t))))
        self.changed()
    def pick_assembly(self):
        p=QFileDialog.getOpenFileName(self,ui('Замороженный комплект сборки'),filter='JSON (*.json)')[0]
        if p:self.assembly.setText(p)
    def pick_config(self):
        p=QFileDialog.getOpenFileName(self,ui('Сохранённое подключение к серверу'),filter='JSON (*.json)')[0]
        if p:self.config.setText(p)
    def options(self,s):
        options={k:v for k,v in s.items() if k not in ('project_ids','models','assembly_path')};path=s['assembly_path']
        if path and s['branch']=='AS_PROCESSED' and not s['xy_only']:
            from .learning_assembly import validate_authority,from_selected_set,is_authority
            value=read_json(path);options['assembly']=validate_authority(value) if is_authority(value) else from_selected_set(self.experiment,path,s['project_ids'],targets=list(s['models']))
        return options
    def request_preview(self):
        if self.preview_task or self.task:self.pending=True;return
        self.pending=False;serial=self.serial;s=self.selection();self.preview.setText(ui('Проверяются модели, подготовка и состав сцен…'))
        task=Task(lambda:A.preview(self.experiment,s['project_ids'],s['models'],**self.options(s)),self);self.preview_task=task
        def done(v):
            if serial!=self.serial:return
            self.preview_value=v;self.preview.setText(ui('Проектов: ')+str(len(v['project_ids']))+ui(' · сцен: ')+str(v['expected_scenes'])+ui(' · единиц «сцена × канал»: ')+str(v['expected_units'])+ui(' · входы не готовы: ')+str(v['blocked_inputs'])+
                ui('\nМетоды по каналам: ')+(join_text(', ', (NAMES[t]+': '+m for t,m in v['methods'].items())) or ui('Независимые XY / native 3D'))+
                ui('\nДиск с W/полями и backlog: ')+f"{v['conservative_bytes']/1024**3:.2f}"+ui(' GiB. Вычисление, получение и SHA-проверка учитываются отдельно.'))
            if v.get('catalog_channels'):
                for target, binding in v['catalog_channels'].items():
                    release = binding['release']
                    self.preview.setText(self.preview.text()+'\n'+NAMES[target]+' · '+release['title']+' · '
                                         +binding['check']['state']+' · '+release['weights']['sha256'][:12])
            if v.get('common_set_id'):
                self.preview.setText(self.preview.text()+ui('\nОбщий комплект ')+v['common_set_id'][:12])
                if v['common_semantics']=='CHECK_ADMITTED_TECHNICAL':
                    self.preview.setText(self.preview.text()+ui(' · инженерный допуск CHECK на выбранной области'))
            if self.branch.currentData()=='AUTO_AF488':
                for target,box in self.models.items():
                    with QSignalBlocker(box):
                        box.setCurrentIndex(max(0,box.findData(v['models'].get(target))))
            lines=[]
            for pid,check in v.get('af488_check_details',{}).items():
                title=self.value['projects'][pid]['title']
                if check['state']=='VERIFIED_RELEASE':
                    caption=ui('четыре CHECK вошли в допуск выпуска')
                elif check['state']=='LOCAL_CHECK_AVAILABLE':
                    caption=ui('четыре CHECK доступны для отдельной проверки')
                elif check['state']=='WAIT_GT':
                    caption=ui('ожидается локальная CHECK-разметка')
                else:
                    caption=ui('актуальных привязок CHECK {0}/4 · требуется сверка', (check['current']))
                lines.append(ui('{0} · {1}', (title), (caption)))
                lines.extend(row['message'] for row in check['rows'] if 'message' in row)
            if lines:
                self.preview.setText(self.preview.text()+'\n'+join_text('\n', (lines)))
            blockers=sorted({code for row in v['roster'] for code in row['reasons']})
            if blockers:
                self.preview.setText(self.preview.text()+ui('\nВходы к подготовке · ')+join_text(', ', (blockers)))
            self.go.setEnabled(v['blocked_inputs']<v['expected_units'])
        def failed(e):
            if serial==self.serial:self.preview.setText(diagnostic(e));self.go.setEnabled(False)
        def finished():
            self.preview_task=None;task.deleteLater()
            if self.pending:self.debounce.start(0)
        task.done.connect(done);task.failed.connect(failed);task.finished.connect(finished);task.start()
    def publish_common(self):
        from .learning_common_ui import CommonDialog
        if self.preview_task or self.task:return
        dialog=CommonDialog(self.experiment,self.model_ids(),self,project_ids=self.ids());self.dialogs.append(dialog)
        if dialog.exec()==QDialog.Accepted:
            self.value=E.read(self.experiment);key=dialog.common_id;self.common.addItem(self.value['common_sets'][key]['title']+' · '+key[:12],key);self.common.setCurrentIndex(self.common.findData(key));self.branch.setCurrentIndex(self.branch.findData('COMMON_FROZEN'))
    def check_af488(self):
        if self.preview_task or self.task:return
        from .learning_af488_ui import CheckDialog
        projects=self.ids()
        if len(projects) not in (1,2):
            self.preview.setText(ui('Выберите два проекта для первого выпуска AF488 или один для проверки действующего комплекта.'))
            return
        dialog=CheckDialog(self.experiment,projects,self)
        if dialog.exec()==QDialog.Accepted:
            self.value=E.read(self.experiment)
            key=dialog.release
            if self.common.findData(key)<0:
                self.common.addItem(self.value['common_sets'][key]['title']+' · '+key[:12],key)
            self.branch.setCurrentIndex(self.branch.findData('AUTO_AF488'))
            self.common_changed()
    def start(self):
        if self.task or self.preview_task or self.preview_value is None:return
        s=self.selection();shown=self.preview_value;hours=self.hours.value();remote=self.where.currentData()=='REMOTE';config=self.config.text().strip();python=self.useg.text().strip()
        self.go.setEnabled(False);self.close_button.setEnabled(False);self.projects.setEnabled(False);self.preview.setText(ui('Закрепляется новая generation и полный состав возврата…'))
        def work():
            require(not remote or config or self.provider,'APPLICATION_SERVER',ui('Выберите сохранённое подключение.'))
            root=A.create(self.experiment,self.experiment/'applications',s['project_ids'],s['models'],**self.options(s),maximum_seconds=hours*3600,expected_commit=shown['expected_commit'],expected_af488_preview=shown.get('af488_preview_sha256'),expected_catalog_preview=shown.get('catalog_preview_sha256'),useg_python=python,execution_location='REMOTE' if remote else 'LOCAL')
            if self.assignment_keys:
                state = read_json(root/'status.json')['state']
                if state != 'PENDING':
                    return root
            connection=config if remote else None
            if remote and self.provider:
                from .learning_remote import configuration_from_provider
                connection=configuration_from_provider(root,self.provider)
            A.launch(root,configuration=connection);return root
        task=Task(work,self);self.task=task;self.result=None
        def done(v):self.result=v;self.created.emit(v)
        def failed(e):self.preview.setText(diagnostic(e));QMessageBox.warning(self,ui('Применение не запущено'),diagnostic(e))
        def finished():
            self.task=None;task.deleteLater();self.close_button.setEnabled(True);self.projects.setEnabled(not self.assignment_keys)
            if self.result is not None:self.accept()
            else:self.changed()
        task.done.connect(done);task.failed.connect(failed);task.finished.connect(finished);task.start()
    def reject(self):
        if self.task or self.preview_task:return
        self.debounce.stop();self.pending=False
        super().reject()
    def closeEvent(self,e):
        if self.task or self.preview_task:e.ignore();return
        super().closeEvent(e)


class Monitor(QDialog):
    localProgress=Signal(int,int,str)
    localAccepted=Signal()

    def __init__(self,root,parent=None):
        super().__init__(parent);self.root=Path(root);self.task=None;self.refresh_task=None;self.rows=[];self.page=0;self.views=[];self.closed=False;self.plan=None
        from . import __version__
        self.setWindowTitle('COMPASS '+__version__+ui(' · применение моделей'));self.resize(1100,760)
        layout=QVBoxLayout(self);self.language_selector=language_bar(self,layout);self.title=QLabel(ui('Открывается сохранённое применение…'));self.title.setWordWrap(True);layout.addWidget(self.title)
        self.compute=QProgressBar();self.receive=QProgressBar();self.verify=QProgressBar()
        for label,bar in [(ui('Вычислено'),self.compute),(ui('Получено'),self.receive),(ui('Проверено · входы Analysis'),self.verify)]:line=QHBoxLayout();line.addWidget(QLabel(label));line.addWidget(bar,1);layout.addLayout(line)
        self.traffic=QLabel(ui('Передача: готовые единицы и SHA-сверка учитываются отдельно.'));self.traffic.setWordWrap(True);layout.addWidget(self.traffic)
        self.table=QTableWidget(0,7);self.table.setHorizontalHeaderLabels([ui('n / проект'),ui('Сцена'),ui('Канал'),ui('Вычисление'),ui('Получение'),'SHA/Analysis',ui('Состояние / причина')]);self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch);self.table.setSelectionBehavior(QTableWidget.SelectRows);self.table.setEditTriggers(QTableWidget.NoEditTriggers);layout.addWidget(self.table,1)
        line=QHBoxLayout();layout.addLayout(line);previous=QPushButton(ui('Предыдущие 50'));previous.clicked.connect(lambda:self.move(-1));line.addWidget(previous);self.page_label=QLabel();line.addWidget(self.page_label);next_=QPushButton(ui('Следующие 50'));next_.clicked.connect(lambda:self.move(1));line.addWidget(next_);open_=QPushButton(ui('Открыть XY / XZ / YZ'));open_.clicked.connect(self.open_mask);line.addWidget(open_)
        line=QHBoxLayout();layout.addLayout(line);self.pause=QPushButton(ui('Пауза'));self.resume=QPushButton(ui('Продолжить этот запуск'));self.cancel=QPushButton(ui('Отменить'));self.rx=QPushButton(ui('Пауза получения'));self.export_button=QPushButton(ui('Переносимый ZIP…'));self.check_button=QPushButton(ui('Полная сверка возврата'))
        for b in (self.pause,self.resume,self.cancel,self.rx,self.export_button,self.check_button):line.addWidget(b)
        self.hours=QSpinBox();self.hours.setRange(1,168);self.hours.setValue(24);line=QHBoxLayout();layout.addLayout(line);line.addWidget(QLabel(ui('Явное продление при исчерпании, часов')));line.addWidget(self.hours);line.addStretch(1)
        self.local_receive=QPushButton(ui('Принять локальные результаты…'));self.local_receive.setObjectName('applicationReceiveLocal')
        self.local_receive.setEnabled(False);self.local_receive.clicked.connect(self.receive_local);line.addWidget(self.local_receive)
        self.localProgress.connect(lambda done,total,_:self.note.setText(ui('Проверяю локальные файлы · {0} / {1}', (done), (total))))
        self.pause.clicked.connect(lambda:self.intent('PAUSE'));self.resume.clicked.connect(lambda:self.intent('RUN'));self.cancel.clicked.connect(lambda:self.intent('CANCEL'));self.rx.clicked.connect(self.receive_toggle);self.export_button.clicked.connect(self.export);self.check_button.clicked.connect(self.verify_all)
        self.note=QLabel('');self.note.setWordWrap(True);self.note.setTextInteractionFlags(Qt.TextSelectableByMouse);layout.addWidget(self.note)
        self.timer=QTimer(self);self.timer.timeout.connect(self.refresh);self.timer.start(1000);self.refresh()
        for b in self.findChildren(QtWidgets.QPushButton):b.setAutoDefault(False)
    def work(self,fn,done):
        if self.task:return
        pending=ui('Проверяются файлы и привязки…');self.note.setText(pending);self.note.setToolTip('')
        def failed(error):
            self.note.setText(diagnostic(error));self.note.setToolTip(diagnostic(error))
        def accepted(value):
            try:
                done(value)
                if source_text(self.note)==pending:self.note.setText(ui('Готово.'))
            except Exception as error:failed(error)
        task=Task(fn,self);self.task=task;task.done.connect(accepted);task.failed.connect(failed)
        def finished():self.task=None;task.deleteLater();self.refresh()
        task.finished.connect(finished);task.start()
    def refresh(self):
        if self.closed or self.refresh_task or self.task:return
        def load():
            from .learning_run import alive
            from .learning_application_return import LOCAL_PENDING,recover_local_report
            from .remote_contracts import RemoteError
            import time
            p=self.plan or A.plan(self.root)
            active=(self.root/'origin.json').exists() and alive(self.root)
            recovered=None
            if not active and (self.root/LOCAL_PENDING).is_file():
                try:
                    recovered=recover_local_report(self.root)
                except RemoteError as error:
                    if error.code!='APPLICATION_RECEIVE_WAIT_PAUSE':
                        raise
                    active=True
            r=recovered or read_json(self.root/'report.json')
            status=read_json(self.root/'status.json') if (self.root/'status.json').exists() else dict(state='OFFLINE')
            receive=[read_json(f) for f in (self.root/'receive-progress').glob('*.json')];now=time.time()
            transfer=dict(known=sum(v.get('known_bytes',0) for v in receive),received=sum(v.get('received_bytes',0) for v in receive),
                rate=sum(v.get('bytes_per_second',0) for v in receive if now-v.get('at',0)<3),upload=read_json(self.root/'upload-progress.json') if (self.root/'upload-progress.json').exists() else None)
            return p,r,status,active,read_json(self.root/'application-budget.json') if (self.root/'application-budget.json').exists() else None,transfer,dict(local=(self.root/'origin.json').exists(),remote=(self.root/'remote-launch.json').exists(),paused=(self.root/'receiving-intent.json').exists() and read_json(self.root/'receiving-intent.json')['intent']=='PAUSE')
        task=Task(load,self);self.refresh_task=task
        def done(v):
            self.plan,r,status,active,budget,traffic,flags=v;old_rows=self.rows;self.rows=r['rows'];n=r['expected_units'];self.title.setText(route_label(self.plan['branch'])+' · generation '+self.plan['application_id'][:12]+' · '+route_label(status['state'])+ui('\nПроектов ')+str(len(self.plan['project_ids']))+ui('; полный состав ')+str(n)+ui(' сцен/каналов. GT не загружается.'))
            for bar,key in [(self.compute,'computational_complete'),(self.receive,'transfer_complete'),(self.verify,'analysis_inputs_complete')]:
                count=sum(bool(row.get(key)) for row in self.rows);bar.setRange(0,max(1,n));bar.setValue(count);bar.setFormat(str(count)+' / '+str(n))
            text=ui('Получение доступных файлов: ')+ui('{0:.1f} / {1:.1f} МБ; {2:.1f} МБ/с', (traffic['received'] / 1024 ** 2), (traffic['known'] / 1024 ** 2), (traffic['rate'] / 1024 ** 2))
            if traffic['rate']>0:text+=ui('; остаток текущей очереди ≈ ')+str(round(max(0,traffic['known']-traffic['received'])/traffic['rate']))+' с'
            if traffic['upload'] and traffic['upload']['known_bytes']:
                u=traffic['upload'];text+=ui(' · Последняя передача входа: ')+str(round(100*u['received_bytes']/u['known_bytes']))+'%'
            self.traffic.setText(text if traffic['known'] or traffic['upload'] else ui('Локальные / офлайн данные. Полная готовность подтверждается отдельной SHA-сверкой.'))
            local=flags['local']
            individual=local and not A.is_local_dataset(self.plan)
            self.pause.setEnabled(individual and active and not self.task)
            self.cancel.setEnabled(individual and status['state']!='CANCELLED' and not self.task)
            self.resume.setEnabled(individual and not active and status['state'] not in ('COMPLETE','CANCELLED') and not self.task)
            self.rx.setEnabled(individual and flags['remote'])
            self.export_button.setEnabled(not active and not self.task)
            self.check_button.setEnabled(not active and not self.task)
            self.local_receive.setEnabled(local and not active and not self.task)
            self.rx.setText(ui('Продолжить получение') if flags['paused'] else ui('Пауза получения'));
            if old_rows!=self.rows:self.draw()
        def finished():self.refresh_task=None;task.deleteLater()
        task.done.connect(done);task.failed.connect(lambda e:self.note.setText(diagnostic(e)));task.finished.connect(finished);task.start()
    def move(self,delta):self.table.clearSelection();self.table.setCurrentCell(-1,-1);self.page=max(0,min(max(0,(len(self.rows)-1)//50),self.page+delta));self.draw()
    def draw(self):
        index=self.table.currentRow();prior=getattr(self,'visible_rows',[])
        key=lambda r:(r.get('project_id'),r.get('scene_id'),r.get('target'))
        selected=key(prior[index]) if 0<=index<len(prior) else None
        if selected is not None:
            i=next((i for i,r in enumerate(self.rows) if key(r)==selected),None)
            if i is not None:self.page=i//50
        self.page=min(self.page,max(0,(len(self.rows)-1)//50))
        self.visible_rows=self.rows[self.page*50:(self.page+1)*50];self.table.setRowCount(len(self.visible_rows))
        self.table.setCurrentCell(-1,-1)
        for i,r in enumerate(self.visible_rows):
            values=[r.get('biological_unit_id',r['project_id'][:12]),r.get('scene_id') or '—',NAMES[r['target']],
                ui('Готово') if r.get('computational_complete') else ui('Ожидается'),ui('Получено') if r.get('transfer_complete') else ui('Ожидается'),
                ui('Полные входы') if r.get('analysis_inputs_complete') else ui('Неполно'),route_label(r['state'])+(' · '+join_text(', ', (reason(x) for x in r.get('reasons',[]))) if r.get('reasons') else '')]
            for j,x in enumerate(values):self.table.setItem(i,j,QTableWidgetItem(text_value(x)))
        if selected is not None:
            for index,r in enumerate(self.visible_rows):
                if key(r)==selected:self.table.selectRow(index);break
        self.page_label.setText(str(self.page*50+1 if self.rows else 0)+'–'+str(min(len(self.rows),(self.page+1)*50))+' / '+str(len(self.rows)))
    def intent(self,value):
        hours=self.hours.value()
        def work():
            extend=None
            if value=='RUN' and read_json(self.root/'application-budget.json')['deadline']<=__import__('time').time():extend=hours*3600
            A.control(self.root,value,extend_seconds=extend)
            if value=='RUN':A.launch(self.root,configuration=read_json(self.root/'remote-launch.json')['configuration_file'] if (self.root/'remote-launch.json').exists() else None)
        self.work(work,lambda _:self.note.setText(ui('Управление сохранено. Исходный лимит без явного продления не сбрасывается.')))
    def receive_toggle(self):
        path=self.root/'receiving-intent.json'
        def run():
            v=read_json(path) if path.exists() else dict(intent='RUN')
            atomic_json(path,dict(intent='RUN' if v['intent']=='PAUSE' else 'PAUSE'))
        self.work(run,lambda _:None)
    def verify_all(self):
        from .learning_application_return import verify_all
        self.work(lambda:verify_all(self.root,ack=True),lambda v:self.note.setText(ui('Полная независимая SHA-сверка: ')+v['state']+ui('. Автоматической очистки/выключения сервера нет.')))
    def export(self):
        from .learning_application_return import export
        path=QFileDialog.getSaveFileName(self,ui('Переносимый результат'),str(self.root.with_suffix('.zip')),'ZIP (*.zip)')[0]
        if path:self.work(lambda:export(self.root,path),lambda v:self.note.setText(ui('Экспорт сохранён: ')+v['file']))
    def receive_local(self):
        from .learning_application_return import receive_local
        files,_=QFileDialog.getOpenFileNames(self,ui('Результаты этого запуска · выберите result.json'),str(self.root),
                                            ui('Единица применения (result.json)'))
        if not files:
            return

        def done(value):
            counts=value['counts']
            gaps=[ui('{0} · {1} · {2}', (r['scene_id'] or Path(r['path']).parent.name), (r['target'] or '—'), (r['message']))
                  for r in value['units'] if r['reason']]
            summary=(ui('Локальный приём · принято {0} · уже учтено {1} · ожидает {2} · отклонено {3}',
                         (counts.get('ACCEPTED', 0)), (counts.get('REUSED', 0)), (counts.get('WAIT', 0)), (counts.get('REJECTED', 0))))
            self.note.setText(summary+(ui('\n{0}', (gaps[0])) if gaps else '')+ui('\nКвитанция {0}', (value['id'][:12])))
            self.note.setToolTip(join_text('\n', (gaps)))
            self.localAccepted.emit()

        self.work(lambda:receive_local(self.root,files,progress=self.localProgress.emit),done)
    def open_mask(self):
        i=self.table.currentRow()
        if not 0<=i<len(getattr(self,'visible_rows',[])) or not self.visible_rows[i].get('unit_file'):return
        row=self.visible_rows[i]
        from .learning_viewer import load_rows,Viewer
        def show(v):dialog=Viewer(self.root,[row],self,prepared=v);self.views.append(dialog);dialog.show()
        self.work(lambda:load_rows(self.root,[row]),show)
    def closeEvent(self,e):
        if self.task or self.refresh_task:e.ignore();return
        self.closed=True;self.timer.stop();super().closeEvent(e)
    def reject(self):
        if self.task or self.refresh_task:return
        self.closed=True;self.timer.stop();super().reject()
