"""Experiment → common operators → P10 / CHECK."""

from .learning_gui_support import language_bar,bounded_header,label as route_label,reason
from .ui_text import ui, join_text, diagnostic
from pathlib import Path
from threading import Event

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QHeaderView, QVBoxLayout
from .qt_text import QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QLineEdit, QProgressBar, QPushButton, QTabWidget, QTableWidget, QTableWidgetItem, QWidget

from . import experiment_comparison as C,experiment_manager as E
from . import learning_channel_catalog as Catalog,learning_collections as L
from . import learning_channel_validation as V,learning_channel_worker as W
from .adaptive_ui import Task
from .core import Cancelled,TARGETS,check_cancel
from .learning_ui import keep_dialog
from .remote_contracts import require

NAMES=dict(zip(TARGETS,('AF488 · TH','AF647 · NeuN','DAPI')))
STATES={
    'PASS':ui('Допущено'),'FAIL':ui('Проверка выявила отклонение'),'WAIT_CHECK':ui('Ожидает CHECK'),
    'WAIT_GT':ui('Ожидает GT'),'WAIT_CHECK_RESULT':ui('Ожидает результат'),'CHECK_P10_ERROR':ui('Превышен предел ошибки P10'),
    'CHECK_AP50':ui('AP50 ниже предела'),'CHECK_AP75':ui('AP75 ниже предела'),'CHECK_SPLITS':ui('Разделения выше предела'),
    'CHECK_MERGES':ui('Слияния выше предела'),'CHECK_NO_INFORMATIVE_GT':ui('Без совпадений TP50'),
    'WAIT_FOUR_NUMERIC_CHECK':ui('Требуются четыре численных CHECK'),'WAIT_FROZEN_CHECK_ROSTER':ui('Нужна закреплённая выборка'),
    'ENGINEERING_PASS':ui('Инженерный допуск'),'WAIT_LOCAL_CHECK':ui('Ожидает локальные CHECK'),
    'FAIL_LOCAL_CHECK':ui('Есть провал локального CHECK'),'FAIL_BETWEEN_BIAS':ui('Превышен предел ошибки контраста'),
    'WAIT_COMPARABLE_SAMPLING':ui('Нужно основание сопоставимого отбора'),
    'WAIT_COMPARABLE_STRATA':ui('Страты двух групп различаются'),
    'IRREGULAR_GUARD_EROSION_UNQUALIFIED':ui('Нерегулярная опора требует проверенной эрозии'),
    'COORDINATE_MARGIN_UNKNOWN':ui('Неизвестен физический допуск'),
    'EMPTY_GUARD_DOMAIN':ui('Пустая внутренняя рамка'),
    'WITHIN_DECLARED_BUDGET':ui('В пределах заявленного бюджета'),
    'OUTSIDE_DECLARED_BUDGET':ui('Выше заявленного бюджета'),
    'WAIT_ENGINEERING_EVIDENCE':ui('Ожидает инженерный допуск'),
    'WAIT_INDEPENDENT_CHECK':ui('Нужен новый независимый CHECK'),
    'LOCAL_CHECK_PASSED':ui('Допущено'),'LOCAL_CHECK_FAILED':ui('Проверка выявила отклонение'),
    'CHECK_BETWEEN_PROJECT_BIAS':ui('Ошибка межпроектного контраста выше предела'),
    'DESCRIPTIVE_ONLY_MARGIN_UNSET':ui('Описательный результат'),'LOCAL_ONLY':ui('Проверка одного животного'),
    'RETROSPECTIVE':ui('Ретроспективная проверка'),'PROSPECTIVE':ui('Закреплённый вопрос'),
    'NOT_APPLICABLE':ui('Не применяется'),
}


def human(key):
    return STATES.get(key,route_label(key))


def number(value):
    if type(value) not in (int,float):
        return '—'
    return f'{value:,.0f}'.replace(',',' ') if abs(value)>=1000 else f'{value:.5g}'


def button(layout,title,slot,name):
    widget=QPushButton(title)
    widget.setAutoDefault(False)
    widget.setObjectName(name)
    widget.clicked.connect(slot)
    layout.addWidget(widget)
    return widget


class Setup(QDialog):
    def __init__(self,base,state,target,release,parent,*,train):
        super().__init__(parent)
        self.setWindowTitle(ui('Исходные TRAIN для пределов') if train else ui('Закрепить вопрос CHECK'))
        self.setObjectName('densitySetup')
        self.train=train
        self.choice={}
        self.setMinimumWidth(690)
        layout=QVBoxLayout(self)
        form=QFormLayout()
        layout.addLayout(form)
        rows=[(pid,r) for pid,r in C.members(base,state).items() if
              r['environment']==release['environment'] and not r['archived']]
        known=sorted({E.canonical(base,base['sources'][sid]['project_id']) for sid in release['TRAIN']})
        for i,(pid,row) in enumerate(sorted(rows,key=lambda item:item[1]['label'])):
            if train:
                choice=QCheckBox(ui('Включить в TRAIN'))
                choice.setChecked(pid in known or len(known)<2 and i<2)
            else:
                choice=QComboBox()
                for title,key in ((ui('Вне вопроса'),None),(ui('A · референс'),'left'),(ui('B · сравнение'),'right')):
                    choice.addItem(title,key)
                choice.setCurrentIndex(i+1 if i<2 else 0)
            choice.setObjectName('densityMember'+str(i))
            factors=join_text(' · ', (str(v) for v in row['values'].values() if v is not None))
            form.addRow(row['label']+(' · '+factors if factors else ''),choice)
            self.choice[pid]=choice
        self.collection=QComboBox()
        self.collection.setObjectName('densityCollection')
        self.collection.addItem(ui('Актуальные редакции зарегистрированных стеков'),None)
        role='TRAIN' if train else 'CHECK'
        for revision in sorted(L.index(base)['revisions'].values(),key=lambda r:r['id']):
            if revision['role']==role and any(r['target']==target for r in revision['rows']):
                self.collection.addItem(revision.get('title',revision['id'][:12]),revision['id'])
        form.addRow(ui('Закреплённая выборка'),self.collection)
        self.inputs={}
        if not train:
            for label,key,placeholder in (
                (ui('Вопрос'),'title',ui('Например, разность плотности между сроками')),
                (ui('Сопоставимый отбор'),'sampling',ui('Протокол или ссылка на подтверждение отбора CHECK')),
                (ui('Перенос пределов'),'transfer',ui('Свидетельство для нового состава или группы')),
                (ui('Бюджет ошибки, обнаружений/мм³'),'budget',ui('Оставьте пустым для описательного вывода')),
            ):
                edit=QLineEdit()
                edit.setObjectName('densityScope'+key)
                edit.setPlaceholderText(placeholder)
                form.addRow(label,edit)
                self.inputs[key]=edit
            self.strata={}
            for row in state['design']['factors']:
                c=QCheckBox(row['label'])
                form.addRow(ui('Страта'),c)
                self.strata[row['factor_id']]=c
        controls=QHBoxLayout()
        layout.addLayout(controls)
        button(controls,ui('Продолжить'),self.accept,'densityConfirm')
        button(controls,ui('Отмена'),self.reject,'densityCancelSetup')

    def options(self):
        if self.train:
            return [p for p,w in self.choice.items() if w.isChecked()]
        values={k:w.text().strip() for k,w in self.inputs.items()}
        budget=values['budget']
        values['biological_budget_mm3']=float(budget.replace(',','.')) if budget else None
        return ([p for p,w in self.choice.items() if w.currentData()=='left'],
                [p for p,w in self.choice.items() if w.currentData()=='right'],
                dict(title=values['title'],sampling_evidence=values['sampling'],transfer_evidence=values['transfer'],
                     biological_budget_mm3=values['biological_budget_mm3'],strata=[k for k,c in self.strata.items() if c.isChecked()]))


class Channel(QWidget):
    def __init__(self,dialog,target):
        super().__init__(dialog)
        self.dialog,self.root,self.target=dialog,dialog.root,target
        self.check=None
        self.report=None
        self.plan=None
        self.rows=[]
        self.release=QComboBox()
        self.release.setObjectName('densityRelease')
        self.release.currentIndexChanged.connect(self.reload_receipts)
        layout=QVBoxLayout(self)
        form=QFormLayout()
        layout.addLayout(form)
        form.addRow(ui('Поканальный выпуск'),self.release)
        self.operator=QLabel()
        self.operator.setWordWrap(True)
        form.addRow(ui('Техническая область'),self.operator)
        default=Path.home()/'.cellpose/models/cpsam_v2'
        self.weights=QLineEdit(str(default) if default.is_file() else '')
        self.weights.setObjectName('densityWeights')
        self.path_field(form,ui('Исходные веса BASE'),self.weights,folder=False)
        self.train=QLineEdit()
        self.train.setObjectName('densityTrainFolder')
        self.path_field(form,ui('Расчёт BASE на TRAIN'),self.train)
        self.destination=QLineEdit(str(self.root/'channel-check-work'))
        self.destination.setObjectName('densityWorkspace')
        self.path_field(form,ui('Рабочая папка'),self.destination)
        self.receipts=QComboBox()
        self.receipts.setObjectName('densityReceipts')
        self.receipts.activated.connect(self.open_receipt)
        form.addRow(ui('Закреплённые результаты'),self.receipts)
        actions=QHBoxLayout()
        layout.addLayout(actions)
        self.train_btn=button(actions,ui('Рассчитать BASE на TRAIN'),self.calculate,'densityTrain')
        self.stage_btn=button(actions,ui('Подготовить CHECK'),self.stage,'densityStage')
        self.run=button(actions,ui('Локальный CHECK'),self.execute,'densityRun')
        button(actions,ui('Открыть работу…'),self.open_work,'densityOpen')
        delivery=QHBoxLayout()
        layout.addLayout(delivery)
        self.reuse=button(delivery,ui('Принять из матрицы CHECK'),self.reuse_saved,'densityReuseMatrix')
        self.reuse.setToolTip(ui('Применяет закреплённые пределы к совместимым сохранённым объёмным маскам.'))
        self.remote=button(delivery,ui('Серверный CHECK'),self.execute_remote,'densityRemote')
        self.remote.setToolTip(ui('Использует действующий профиль очереди эксперимента и восстанавливает принятое задание.'))
        self.receive=button(delivery,ui('Принять результат сервера…'),self.receive_result,'densityReceive')
        self.save=button(delivery,ui('Закрепить результат'),self.publish,'densityPublish')
        self.status=QLabel(ui('Выберите выпуск и подготовьте пределы на TRAIN.'))
        self.status.setObjectName('densityStatus')
        self.status.setWordWrap(True)
        self.summary=QLabel()
        self.summary.setObjectName('densitySummary')
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.status)
        layout.addWidget(self.summary)
        self.table=QTableWidget(0,9)
        self.table.setObjectName('densityTable')
        self.table.setHorizontalHeaderLabels([ui('Животное'),ui('Стек'),'N GT',ui('N прогноз'),ui('INNER, мкм³'),
                                              '3D AP50','3D AP75','XY AP50',ui('Состояние')])
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.cellDoubleClicked.connect(lambda row,_:self.open_stack(row))
        self.table.currentCellChanged.connect(lambda row,*_:self.describe_stack(row))
        layout.addWidget(self.table,1)
        self.detail=QLabel()
        self.detail.setObjectName('densityDetail')
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)
        self.controls()

    def path_field(self,form,title,widget,folder=True):
        row=QHBoxLayout()
        row.addWidget(widget,1)
        def pick():
            path=(QFileDialog.getExistingDirectory(self,title,widget.text()) if folder else
                  QFileDialog.getOpenFileName(self,title)[0])
            if path:
                widget.setText(path)
        button(row,ui('Выбрать…'),pick,'densityPath')
        form.addRow(title,row)

    def load_catalogue(self):
        base=self.dialog.base
        saved=self.release.currentData()
        self.release.blockSignals(True)
        self.release.clear()
        self.release.addItem(ui('Выберите выпуск из каталога'),None)
        for key,row in sorted(Catalog.index(base)['releases'].items()):
            if row['target']==self.target and row['route'] in ('XY','ORTHOGONAL'):
                self.release.addItem(ui('{0} · {1} · {2}', (row['title']), (row['environment']), (key[:10])),key)
        previous=self.release.findData(saved)
        self.release.setCurrentIndex(previous if previous>0 else 1 if self.release.count()==2 else 0)
        self.release.blockSignals(False)
        self.reload_receipts()

    def reload_receipts(self):
        self.receipts.clear()
        self.receipts.addItem(ui('Выберите опубликованный CHECK'),None)
        for ref in sorted(self.dialog.state.get(V.SLOT,{}).values(),key=lambda r:r['order'],reverse=True):
            if ref['release_id']==self.release.currentData():
                self.receipts.addItem(ui('Редакция {0} · {1}', (ref['order']), (ref['id'][:12])),ref)
        row=Catalog.index(self.dialog.base)['releases'].get(self.release.currentData())
        if row:
            p=(row['assembly'] or {}).get('profiles',{}).get(self.target,{})
            self.operator.setText(ui('{0} · {1} · сборка {2} · {3} подтверждённых доменов · веса {4}',
                                      (row['environment']), (row['route']), (p.get('method', '—')), (len(row['domains'])), (row['weights']['sha256'][:12])))
        else:
            self.operator.setText(ui('Выберите поканальный выпуск.'))
        self.controls()

    def controls(self):
        can=bool(self.release.currentData())
        same=bool(self.plan and self.plan['release']['id']==self.release.currentData())
        self.train_btn.setEnabled(can)
        self.stage_btn.setEnabled(can)
        pending=bool(self.check and same and self.report and
                     self.report['computed']+self.report['pending_input']<self.report['expected'])
        self.run.setEnabled(pending)
        self.reuse.setEnabled(pending)
        submitted=bool(self.check and same and (self.check/'remote-commands'/'check.json').is_file())
        self.remote.setEnabled(pending or submitted)
        self.remote.setText(ui('Сверить серверный CHECK') if submitted else ui('Серверный CHECK'))
        self.receive.setEnabled(bool(self.check and same))
        self.save.setEnabled(bool(self.check and same and self.report and self.report['computed']))

    def configured(self,*,train):
        rid=self.release.currentData()
        release=Catalog.index(self.dialog.base)['releases'].get(rid)
        if not release:
            return None
        dialog=Setup(self.dialog.base,self.dialog.state,self.target,release,self,train=train)
        if dialog.exec():
            try:
                return rid,dialog.options(),dialog.collection.currentData()
            except ValueError:
                self.status.setText(ui('Бюджет ошибки должен быть числом.'))
        return None

    def calculate(self):
        picked=self.configured(train=True)
        if not picked:
            return
        rid,projects,collection=picked
        workspace,weights=self.destination.text().strip(),self.weights.text().strip()
        def action(cancel,progress):
            require(workspace and weights,'CHANNEL_BASE_WEIGHTS',ui('Укажите рабочую папку и файл весов BASE.'))
            check_cancel(cancel)
            folder=V.stage_train(self.root,workspace,rid,projects,weights,revision=collection)
            return folder,W.execute(folder,boundary=lambda:check_cancel(cancel),progress=progress)
        def show(result):
            folder,report=result
            self.train.setText(str(folder))
            self.status.setText(ui('Пределы BASE на TRAIN готовы.') if report['limits'] else human(report['reason']))
            self.summary.setText(self.threshold_text(dict(id=report['id'],derived_at=report['completed_at'],
                                   limits=report['limits'])) if report['limits'] else '')
        self.dialog.work(self,action,show,ui('Рассчитываю BASE на TRAIN…'))

    def stage(self):
        training,workspace=self.train.text().strip(),self.destination.text().strip()
        if not training or not workspace:
            self.status.setText(ui('Сначала укажите сохранённый расчёт BASE на TRAIN и рабочую папку.'))
            return
        picked=self.configured(train=False)
        if not picked:
            return
        rid,(left,right,options),collection=picked
        def action(cancel,_):
            check_cancel(cancel)
            scope=V.scope(self.root,rid,left,right,**options)
            folder=V.stage_check(self.root,workspace,scope,training,revision=collection)
            return self.load_check(folder)
        self.dialog.work(self,action,self.show_check,ui('Закрепляю вопрос, пределы и опись CHECK…'))

    def load_check(self,folder):
        plan=V.read_work(folder)
        require(plan['phase']=='CHECK' and plan['release']['target']==self.target
                and plan['release']['experiment_id']==self.dialog.base['experiment_id'],
                'CHANNEL_CHECK_SCOPE',ui('Выберите CHECK текущего канала и эксперимента.'))
        return Path(folder),plan,W.read_report(folder),plan['scope']

    def open_work(self):
        folder=QFileDialog.getExistingDirectory(self,ui('Расчёт CHECK'),self.destination.text())
        if folder:
            self.dialog.work(self,lambda *_:self.load_check(folder),self.show_check,ui('Читаю CHECK…'))

    def open_receipt(self,*_):
        ref=self.receipts.currentData()
        if ref:
            def action(*_):
                doc=V.load_receipt(self.root,ref)
                return None,None,doc['report'],doc['scope']
            self.dialog.work(self,action,self.show_check,ui('Читаю закреплённый результат…'))

    def execute(self):
        if self.check:
            folder=self.check
            def action(cancel,progress):
                V.current_check(self.root,V.read_work(folder))
                try:
                    W.execute(folder,boundary=lambda:check_cancel(cancel),progress=progress)
                except Cancelled:
                    return self.load_check(folder)
                return self.load_check(folder)
            self.dialog.work(self,action,self.show_check,ui('Считаю CHECK на закреплённых условиях…'),cancellable=True)

    def reuse_saved(self):
        from .learning_check_reuse import accept

        folder,plan=self.check,self.plan
        def action(cancel,progress):
            added,report=accept(self.root,folder,boundary=lambda:check_cancel(cancel),progress=progress)
            return added,(folder,plan,report,plan['scope'])

        def show(value):
            added,result=value
            self.show_check(result)
            self.status.setText(ui('Принято из матрицы CHECK {0} · ', (added))+self.status.text() if added else
                                ui('Для незаполненных стеков нужны совместимые объёмные маски из матрицы CHECK.'))

        self.dialog.work(self,action,show,ui('Сверяю маски и пересчитываю показатели с пределами TRAIN…'),cancellable=True)

    def execute_remote(self):
        from .learning_channel_remote import run
        folder=self.check

        def action(pause,progress):
            outcome=run(self.root,folder,pause=pause,progress=progress,
                        received=self.dialog.receive_progress.emit)
            base=E.read(self.root)
            return outcome,self.load_check(folder),base,C.read_registry(self.root,base)

        def show(result):
            outcome,report,self.dialog.base,self.dialog.state=result
            self.show_check(report)
            status=outcome['state']
            if status=='LOCAL_CHECK_VERIFIED':
                self.status.setText(self.status.text()+ui(' · серверный результат принят'))
                self.dialog.changed.emit()
            elif error:=outcome.get('error'):
                self.status.setText(error.get('message') or error.get('code') or diagnostic(error))
            else:
                messages={'PAUSED':ui('Серверный CHECK сохранён на паузе.'),
                          'WAIT_DISK_RESERVE':ui('Ожидается место для получения CHECK.'),
                          'WAIT_RETURN_BACKLOG':ui('Ожидается возврат прежних результатов.'),
                          'CANCELLED':ui('Серверный CHECK отменён.')}
                self.status.setText(messages.get(status,human(status)))

        self.dialog.work(self,action,show,ui('Сверяю серверный CHECK и его контрольную точку…'),cancellable=True)

    def receive_result(self):
        incoming=QFileDialog.getExistingDirectory(self,ui('Возврат CHECK с сервера'))
        if incoming:
            def action(*_):
                W.transfer(incoming,self.check,receiving=True)
                return self.load_check(self.check)
            self.dialog.work(self,action,self.show_check,ui('Проверяю SHA и пересчитываю числа по возвращённым маскам…'))

    def publish(self):
        if self.check:
            def action(*_):
                result=V.publish(self.root,self.check)
                base=E.read(self.root)
                return result,base,C.read_registry(self.root,base)
            def show(result):
                receipt,self.dialog.base,self.dialog.state=result
                self.reload_receipts()
                self.status.setText(ui('Закреплён результат ')+receipt['id'][:12])
                self.dialog.changed.emit()
            self.dialog.work(self,action,show,ui('Проверяю и закрепляю результат…'))

    @staticmethod
    def threshold_text(threshold):
        l=threshold['limits']
        return (ui('Пределы BASE на TRAIN · {0} · {1}\n|B| ≤ {2} · A ≤ {3} · |ΔB| ≤ {4} обнаружений/мм³ · AP50 ≥ {5} · AP75 ≥ {6} · разделения ≤ {7} · слияния ≤ {8}',
                    (threshold['id'][:12]), ((threshold['derived_at'] or '—')[:10]), (number(l['max_abs_bias'])), (number(l['max_mean_abs_error'])), (number(l['max_between_project_bias'])), (number(l['min_ap50'])), (number(l['min_ap75'])), (l['max_splits']), (l['max_merges'])))

    def show_check(self,result):
        self.check,self.plan,self.report,scope=result
        release=self.report['release_id']
        self.release.blockSignals(True)
        self.release.setCurrentIndex(max(0,self.release.findData(release)))
        self.release.blockSignals(False)
        self.reload_receipts()
        self.rows=sorted(self.report['rows'],key=lambda r:(scope['members'][r['project_id']],r['scene_id']))
        self.status.setText(ui('{0} · {1}/{2} CHECK · ', (scope['title']), (self.report['computed']), (self.report['expected']))
                            +human(self.report['history'])+(ui(' · ожидает входы {0}', (self.report['pending_input'])) if self.report['pending_input'] else '')
                            +(ui(' · сохранённая редакция') if self.plan is None else ''))
        lines=[self.threshold_text(self.report['threshold'])]
        for pid,g in self.report['animals'].items():
            m=g['metrics'] or {}
            admission=V.admission_state(self.report,pid) if g['state'] in ('PASS','FAIL') else g['state']
            lines.append(ui('{0} · {1}/{2} пригодны · {3} · B {4} · A {5} обнаружений/мм³',
                             (scope['members'][pid]), (g['numeric']), (g['expected']), (human(admission)), (number(m.get('bias_mm3'))), (number(m.get('absolute_error_mm3')))))
        contrast=self.report['contrast']
        contrast_status=human(contrast['state'])
        qualification=human(contrast['scientific_state'])
        if self.report['history']=='RETROSPECTIVE' and contrast['state']=='ENGINEERING_PASS':
            contrast_status=ui('Численные пороги выдержаны')
            qualification=human('WAIT_INDEPENDENT_CHECK')
        lines.append(ui('{0} · ΔB {1} · {2}', (contrast_status), (number(contrast['difference_mm3'])), (qualification)))
        self.summary.setText(join_text('\n', (lines)))
        self.table.setRowCount(len(self.rows))
        for i,row in enumerate(self.rows):
            r=row['result'] or {}
            xy=r.get('xy_metrics') or {}
            xy50=xy.get('AP50',(xy.get('metrics') or {}).get('AP50',{}).get('value'))
            scene=row['scene_id']
            label=scene if len(scene)<=27 else scene[:14]+'…'+scene[-8:]
            if scene.startswith('EXPECTED_CHECK_'):
                label=ui('Позиция CHECK ')+scene.rsplit('_',1)[-1]
            cells=[scope['members'][row['project_id']],label,*(number(r.get(k)) for k in
                ('N_GT','N_pred','V_um3','ap50','ap75')),number(xy50),
                join_text(', ', (map(human,row['reasons']))) if row['reasons'] else ui('Вычислено')]
            for j,x in enumerate(cells):
                cell=QTableWidgetItem(x)
                if j==1:
                    cell.setToolTip((row['source_id'] or ui('Ожидается источник'))+'\n'+row['scene_id'])
                self.table.setItem(i,j,cell)
        if self.rows:
            self.table.selectRow(0)
            self.describe_stack(0)
        self.controls()

    def describe_stack(self,index):
        res=self.rows[index]['result'] if 0<=index<len(self.rows) else None
        if not res:
            self.detail.setText('')
            return
        support=res['count_support']
        frame=support['frame']
        if not frame:
            self.detail.setText(human(support['reason']))
            return
        margin=join_text(' × ', (number(x) for x in frame['margin_xyz_um']))
        d95=join_text(' × ', (number(2*(m-e)) for m,e in zip(frame['margin_xyz_um'],frame['epsilon_xyz_um'])))
        pieces=[]
        for key,title in (('GT','GT'),('prediction',ui('Прогноз'))):
            o=support[key]
            bins=o['complete_bbox_distribution']
            ranges=join_text(' × ', (f'{number(min(b["size_xyz_um"][k] for b in bins))}–'
                             f'{number(max(b["size_xyz_um"][k] for b in bins))}' for k in range(3))) if bins else '—'
            pieces.append(ui('{0} · усечено {1}/{2} · размеры полных XYZ {3} мкм', (title), (o['truncated']), (o['objects']), (ranges)))
        self.detail.setText(ui('D95 XYZ {0} мкм · отступ рамки XYZ {1} мкм\n', (d95), (margin))+join_text('\n', (pieces)))

    def open_stack(self,index):
        if not self.check or not self.rows[index]['result']:
            return
        from .learning_viewer import Viewer
        from .xy_volume_input import stack
        item=next(r for r in self.plan['rows'] if r['slot']==self.rows[index]['slot'])
        folder=self.check
        plan=self.plan
        status=self.status.text()
        def action(*_):
            unit=W.read_unit(folder,plan,item)
            image,truth,_=W._images(folder/'pool',item,reference=True)
            labels=stack(folder/'units'/item['slot']/'labels.ome.tif',list(image.shape))
            row=dict(variant=ui('Прогноз и GT'),scene_id=item['scene_id'],target=self.target,
                biological_unit_id=item['biological_unit_id'],metrics=unit['numbers']['volume_metrics'])
            wrapped=dict(schema='compass.experiment-check3d-unit/2',geometry=item['geometry']['grid'],
                         source=item['source'],binding=dict(route='XY'),label_space='GLOBAL_3D')
            return row,dict(row=row,unit=wrapped,image=image,truth=truth,labels=labels)
        def show(result):
            row,data=result
            viewer=keep_dialog(self.dialog.views,Viewer(folder,[row],self.dialog,prepared=[data]))
            viewer.setWindowTitle(ui('Объёмный CHECK · GT и прогноз'))
            viewer.gt.setChecked(True)
            viewer.show()
            self.status.setText(status)
        self.dialog.work(self,action,show,ui('Читаю совместный объём GT и прогноза…'))


class CheckDialog(QDialog):
    changed=Signal()
    progress=Signal(int,int)
    receive_progress=Signal(object)

    def __init__(self,root,parent=None):
        super().__init__(parent)
        self.root=Path(root)
        self.base=E.read(root)
        self.state=C.read_registry(root,self.base)
        self.task=None
        self.cancel=None
        self.views=[]
        self.setWindowTitle(ui('Общие операторы · Проверка'))
        self.resize(1280,790)
        layout=QVBoxLayout(self);self.language_selector=language_bar(self,layout)
        self.tabs=QTabWidget()
        self.tabs.setObjectName('densityTabs')
        layout.addWidget(self.tabs,1)
        for target in TARGETS:
            channel=Channel(self,target)
            self.tabs.addTab(channel,NAMES[target])
            channel.load_catalogue()
        self.bar=QProgressBar()
        self.bar.hide()
        row=QHBoxLayout()
        layout.addLayout(row)
        row.addWidget(self.bar,1)
        self.transfer_bar=QProgressBar()
        self.transfer_bar.setRange(0,1000)
        self.transfer_bar.hide()
        row.addWidget(self.transfer_bar,1)
        self.pause=button(row,ui('Пауза'),self.stop,'densityPause')
        self.pause.hide()
        self.progress.connect(self.update_progress)
        self.receive_progress.connect(self.update_transfer)

    def update_progress(self,n,k):
        self.bar.setRange(0,k)
        self.bar.setValue(n)

    def update_transfer(self,value):
        done,total=(value[k] for k in ('received_bytes','known_bytes'))
        self.transfer_bar.setValue(min(1000,int(1000*done/total)) if total else 0)
        self.transfer_bar.setFormat(ui('Получение · %p% · {0:.1f} / {1:.1f} МиБ', (done / 1024 ** 2), (total / 1024 ** 2)))
        self.transfer_bar.show()

    def work(self,channel,action,show,name,*,cancellable=False):
        if self.task:
            return
        channel.status.setText(name)
        self.cancel=Event()
        self.bar.setRange(0,0)
        self.bar.show()
        self.pause.setVisible(cancellable)
        self.tabs.setEnabled(False)
        task=Task(lambda:action(self.cancel,self.progress.emit),self)
        self.task=task
        def accept(result):
            try:
                show(result)
                if self.cancel.is_set() and cancellable:
                    channel.status.setText(channel.status.text()+ui(' · сохранена пауза'))
            except Exception as error:
                channel.status.setText(diagnostic(error))
        def done():
            self.task=None
            self.cancel=None
            self.bar.hide()
            self.transfer_bar.hide()
            self.pause.hide()
            self.tabs.setEnabled(True)
        task.done.connect(accept)
        task.failed.connect(lambda error:channel.status.setText(diagnostic(error)))
        task.finished.connect(done)
        task.finished.connect(task.deleteLater)
        task.start()

    def stop(self):
        if self.cancel:
            self.cancel.set()

    def busy(self):
        return self.task is not None

    def reject(self):
        if self.task:
            self.stop()
        else:
            super().reject()

    def closeEvent(self,event):
        if self.task:
            self.stop()
            event.ignore()
        else:
            super().closeEvent(event)
