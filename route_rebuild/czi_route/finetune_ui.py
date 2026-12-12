"""Training plan, O06 evidence and honest executor qualification UI."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic

import json,time
from pathlib import Path

from PySide6.QtCore import Qt,Signal,QTimer,QUrl
from PySide6.QtGui import QPainter,QColor,QPen
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView
from .qt_text import display, QWidget, QFormLayout, QLabel, QPushButton, QComboBox, QSpinBox, QTableWidget, QTableWidgetItem, QPlainTextEdit, QTabWidget, QTextBrowser, QCheckBox

from .core import RouteError
from .datasets import inside
from .training_plan import create_plan


class LossPlot(QWidget):
    def __init__(self):
        super().__init__();self.rows=[];self.setMinimumHeight(120)

    def paintEvent(self,event):
        painter=QPainter(self);painter.fillRect(self.rect(),QColor('#f7fafc'))
        painter.setPen(QColor('#234'));painter.drawText(12,20,display(ui('Training loss на фантомах — не метрика точности сегментации')))
        if not self.rows:return
        values=[r['loss'] for r in self.rows];low=min(values);high=max(values)
        if high==low:high=low+1
        pen=QPen(QColor('#177d9e'),2);painter.setPen(pen)
        from PySide6.QtCore import QPointF
        points=[QPointF(15+i*(self.width()-30)/max(1,len(values)-1),35+(high-v)*(self.height()-50)/(high-low)) for i,v in enumerate(values)]
        for a,b in zip(points,points[1:]):painter.drawLine(a,b)


class FinetunePage(QWidget):
    experimentRequested=Signal()
    catalogRequested=Signal()
    routeRequested=Signal()
    savePlanRequested=Signal(object)
    pilotRequested=Signal()
    contextRequested=Signal()
    probeRequested=Signal()
    engineeringRequested=Signal(object)
    resumeRequested=Signal(object)
    controlRequested=Signal(object)
    productRequested=Signal(object)
    reportRequested=Signal(object)
    failed=Signal(object)

    def __init__(self,target_names):
        super().__init__();self.project=None;self.plan=None;self.busy=False;self.target_names=target_names
        self.active_run=None;self.display_rows={}
        layout=QVBoxLayout(self)
        self.scope=QLabel(ui('Дообучение: выберите маршрут и закрепите TRAIN. Профили зависят от выбранного рецепта.'))
        self.scope.setWordWrap(True);layout.addWidget(self.scope)
        geometry_row=QHBoxLayout();geometry_row.addWidget(QLabel(ui('Применение модели')))
        self.geometry=QComboBox();self.geometry.addItem(ui('3D · существующий маршрут'),0);self.geometry.addItem(ui('2D · только приобретённые XY'),8)
        geometry_row.addWidget(self.geometry);geometry_row.addStretch();layout.addLayout(geometry_row)
        from .branding import style_action
        self.new_training_route=QPushButton(ui('Новый запуск обучения…'))
        self.new_training_route.setObjectName('projectTrainingRoute')
        style_action(self.new_training_route,primary=True)
        self.new_training_route.clicked.connect(self.routeRequested.emit);layout.addWidget(self.new_training_route)
        self.experiment_learning=QPushButton(ui('Эксперимент · добавить TRAIN и продолжить прежние модели…'))
        self.experiment_learning.clicked.connect(self.experimentRequested.emit);layout.addWidget(self.experiment_learning)
        self.training_catalog=QPushButton(ui('Каталог TRAIN/CHECK и история весов…'))
        self.training_catalog.setObjectName('projectTrainingCatalog')
        self.training_catalog.clicked.connect(self.catalogRequested.emit);layout.addWidget(self.training_catalog)
        self.form_widget=QWidget();form=QHBoxLayout(self.form_widget);form.setContentsMargins(0,0,0,0)
        self.target=QComboBox()
        for key,title in target_names.items():self.target.addItem(title,key)
        self.seed=QSpinBox();self.seed.setRange(0,2**31-2);self.seed.setValue(42)
        self.microbatch=QSpinBox();self.microbatch.setRange(1,3);self.microbatch.setValue(1)
        self.threads=QSpinBox();self.threads.setRange(1,4);self.threads.setValue(1)
        self.updates=QSpinBox();self.updates.setRange(2,400);self.updates.setValue(64)
        for title,widget in [(ui('Канал'),self.target),(ui('Seed нового запуска'),self.seed)]:
            form.addWidget(QLabel(title));form.addWidget(widget)
        form.addStretch();layout.addWidget(self.form_widget)
        self.resource_options=QWidget();resources=QHBoxLayout(self.resource_options)
        resources.setContentsMargins(0,0,0,0)
        for title,widget in [(ui('Размер microbatch'),self.microbatch),(ui('Потоков CPU'),self.threads)]:
            resources.addWidget(QLabel(title));resources.addWidget(widget)
        self.update_title=QLabel(ui('Проверка мини-сети: updates/fold'))
        resources.addWidget(self.update_title);resources.addWidget(self.updates);resources.addStretch()
        layout.addWidget(self.resource_options)
        actions=QHBoxLayout()
        self.audit=QPushButton(ui('Проверить входы'));self.save=QPushButton(ui('Зафиксировать план'))
        self.pilot=QPushButton(ui('Пилот O06 · только TRAIN'));self.probe=QPushButton(ui('Проверить веса и ресурсы'))
        self.start=QPushButton(ui('Запустить дообучение'));self.report_button=QPushButton(ui('Сохранить отчёт'))
        for button in [self.audit,self.save,self.pilot,self.probe,self.start,self.report_button]:actions.addWidget(button)
        layout.addLayout(actions)
        self.content=QTabWidget();layout.addWidget(self.content,1)
        plan_page=QWidget();v=QVBoxLayout(plan_page)
        self.sources=QTableWidget(0,4);self.sources.setHorizontalHeaderLabels(['TRAIN',ui('GT целевого канала'),'W lineage','Core Z'])
        self.sources.setEditTriggers(QTableWidget.NoEditTriggers);self.sources.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);self.sources.horizontalHeader().setStretchLastSection(True)
        self.sources.setMaximumHeight(150);v.addWidget(self.sources)
        self.detail=QPlainTextEdit();self.detail.setReadOnly(True);v.addWidget(self.detail)
        self.content.addTab(plan_page,ui('План и готовность'))
        self.norm_table=QTableWidget(0,6);self.norm_table.setHorizontalHeaderLabels([ui('TRAIN / канал'),ui('Область'),'Source Z','P1','P99.8',ui('Состояние')])
        self.norm_table.setEditTriggers(QTableWidget.NoEditTriggers);self.norm_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);self.norm_table.horizontalHeader().setStretchLastSection(True)
        norm_page=QWidget();nv=QVBoxLayout(norm_page)
        self.prepare_context=QPushButton(ui('Подготовить W-контекст двух TRAIN из CZI'))
        self.use_context=QCheckBox(ui('Пилот по отдельному P05-контексту · существующая GT не меняется'))
        self.context_state=QLabel(ui('Текущий аннотационный W и отдельный W-контекст имеют разные lineage.'))
        self.context_state.setWordWrap(True)
        nv.addWidget(self.prepare_context);nv.addWidget(self.use_context);nv.addWidget(self.context_state);nv.addWidget(self.norm_table,1)
        self.content.addTab(norm_page,ui('O06: данные для решения'))
        run_page=QWidget();v=QVBoxLayout(run_page)
        note=QLabel(ui('Проверка исполнителя использует синтетические фантомы и небольшую тестовую сеть. '
                    'Проверяются updates, равные веса, pause/resume и checkpoints. Это не дообучение Cellpose и не модель C.'))
        note.setWordWrap(True);v.addWidget(note)
        controls=QHBoxLayout()
        self.engineering=QPushButton(ui('Проверить исполнитель на фантомах'))
        self.runs=QComboBox();self.runs.setMinimumContentsLength(24)
        self.pause=QPushButton(ui('Пауза'));self.resume=QPushButton(ui('Продолжить'));self.cancel=QPushButton(ui('Отменить'))
        for w in [self.engineering,self.runs,self.pause,self.resume,self.cancel]:controls.addWidget(w)
        v.addLayout(controls)
        self.run_detail=QPlainTextEdit();self.run_detail.setReadOnly(True);self.run_detail.setMaximumHeight(180);v.addWidget(self.run_detail)
        self.plot=LossPlot();v.addWidget(self.plot,1)
        self.content.addTab(run_page,ui('Проверка исполнителя'))
        self.report=QTextBrowser();self.report.setOpenExternalLinks(False);self.content.addTab(self.report,ui('Отчёт'))
        from .synthetic_ui import SyntheticRoutePage
        self.synthetic=SyntheticRoutePage(self.options);self.synthetic.failed.connect(self.failed.emit)
        self.content.addTab(self.synthetic,ui('Сквозной 3D-цикл'))
        from .real_training_ui import RealTrainingPage
        self.real=RealTrainingPage();self.real.failed.connect(self.failed.emit)
        self.content.addTab(self.real,ui('Реальные TRAIN · 50 эпох'))
        from .real_data_ui import RealDataPage
        self.owner_data=RealDataPage();self.owner_data.failed.connect(self.failed.emit)
        self.content.addTab(self.owner_data,ui('Реальные GT · TRAIN / CHECK'))
        from .adaptive_ui import AdaptiveTrainingPage
        self.adaptive=AdaptiveTrainingPage();self.adaptive.failed.connect(self.failed.emit);self.content.addTab(self.adaptive,ui('Два TRAIN · адаптивное'))
        from .xy_ui import XYTrainingPage
        self.xy=XYTrainingPage();self.xy.failed.connect(self.failed.emit);self.content.addTab(self.xy,ui('2D XY ·обучение и CHECK'))
        def show_controls(index):
            self.content.tabBar().setVisible(index!=8)
            self.geometry.blockSignals(True);self.geometry.setCurrentIndex(1 if index==8 else 0);self.geometry.blockSignals(False)
            self.form_widget.setVisible(index not in (5,6,7,8))
            self.resource_options.setVisible(index in (0,2))
            self.update_title.setVisible(index==2);self.updates.setVisible(index==2)
            for b in (self.audit,self.save,self.start):b.setVisible(index==0)
            self.pilot.setVisible(index in (0,1));self.probe.setVisible(index in (0,2,4))
            self.report_button.setVisible(index in (0,3))
            # The 3D panel displays the selected run's own live state. A saved
            # message from an earlier operation must not describe another run.
            if hasattr(self,'saved'):self.saved.setVisible(index not in (4,5,6,7,8))
            if index==8:self.scope.setText(ui('2D XY: два TRAIN, выбранные каналы,100 эпох или adaptive. После final — те же4 CHECK;2D шкала отдельно от3D.'))
            if index==6:
                self.scope.setText(ui('Исправленные Mac-маски: два TRAIN в обучении, четыре CHECK для последующей независимой оценки.'))
            if index==7:
                self.scope.setText(ui('Адаптивное обучение P08/0.5: два TRAIN, внутренний выбор длительности и новая финальная модель. CHECK не используется для настройки.'))
            if index==5:
                ready=self.project is not None and self.project.setting('real_train_input_manifest')
                self.scope.setText(ui('Реальное дообучение P07/P08 0.4: оба TRAIN, фиксированная доза, отдельные модели трёх каналов.')
                    if ready else ui('Реальное дообучение P07/P08 0.4: откройте проект и зафиксируйте входы двух TRAIN.'))
        self._show_controls=show_controls
        self.content.currentChanged.connect(show_controls)
        self.geometry.currentIndexChanged.connect(lambda *_:self.content.setCurrentIndex(self.geometry.currentData()))
        show_controls(0)
        self.saved=QLabel('');self.saved.setWordWrap(True);layout.addWidget(self.saved)
        self.audit.clicked.connect(self.refresh_plan)
        self.target.currentIndexChanged.connect(self.refresh_plan)
        self.save.clicked.connect(lambda:self._plan_action(self.savePlanRequested))
        self.start.clicked.connect(lambda:self._plan_action(self.productRequested))
        self.pilot.clicked.connect(self.pilotRequested.emit);self.probe.clicked.connect(self.probeRequested.emit)
        self.prepare_context.clicked.connect(self.contextRequested.emit)
        self.engineering.clicked.connect(lambda:self.engineeringRequested.emit(self.options()))
        self.pause.clicked.connect(lambda:self.send_control('PAUSE'))
        self.cancel.clicked.connect(lambda:self.send_control('CANCEL'))
        self.resume.clicked.connect(lambda:self.resumeRequested.emit(self.runs.currentData()))
        self.runs.currentIndexChanged.connect(self.refresh_run)
        self.report_button.clicked.connect(lambda:self.reportRequested.emit(self.target.currentData()))
        self.timer=QTimer(self);self.timer.setInterval(500);self.timer.timeout.connect(self.refresh_run);self.timer.start()
        self.set_project(None)
        self.content.setCurrentIndex(5)

    def options(self):
        return {'target':self.target.currentData(),'seed':self.seed.value(),'microbatch':self.microbatch.value(),
                'threads':self.threads.value(),'updates':self.updates.value()}

    def _plan_action(self,signal):
        self.refresh_plan()
        if self.plan:signal.emit(self.plan)

    def set_project(self,project):
        changed=project is not self.project;self.project=project
        if changed:
            self.plan=None;self.active_run=None;self.runs.clear();self.detail.clear();self.run_detail.clear()
            self.norm_table.setRowCount(0);self.sources.setRowCount(0);self.report.clear();self.report.clearHistory();self.plot.rows=[];self.plot.update();self.saved.clear()
            self.use_context.setChecked(False)
            self.context_state.setText(ui('Пилот O06 в этом проекте ещё не выбран. W-контекст и GT имеют отдельную lineage.'))
        self.refresh_plan();self.refresh_runs();self.set_busy(self.busy)
        self.synthetic.set_project(project)
        self.real.set_project(project)
        self.adaptive.set_project(project)
        self.xy.set_project(project)
        self.owner_data.set_project(project)
        self._show_controls(self.content.currentIndex())
        if project:
            pilots=project.list('normalization_pilot')
            if pilots:
                latest=sorted(pilots,key=lambda p:p.get('at',''))[-1]
                if changed:self.use_context.setChecked(all(r.get('working_set')=='INDEPENDENT_P05_CONTEXT_NOT_GT_WORKING' for r in latest['rows']))
                self.accept_pilot(latest,select=False)

    def refresh_plan(self,*_):
        if self.project is None:
            self.plan=None;self.scope.setText(ui('Дообучение: откройте проект и зафиксируйте выборку.'))
            self.detail.setPlainText(ui('Откройте проект и зафиксируйте выборку.'));return
        try:
            o=self.options();self.plan=create_plan(self.project,o['target'],o['seed'],o['microbatch'],o['threads'])
            p=self.plan['inputs'];self.sources.setRowCount(len(p['sources']))
            names={'MISSING_HUMAN_TRAIN_REFERENCE':ui('Нет frozen GT'),'ENGINEERING_REFERENCE_NOT_HUMAN_GT':ui('Инженерная, не человеческая GT'),'FROZEN_HUMAN_REFERENCE':'Frozen human GT'}
            for i,row in enumerate(p['sources']):
                values=[row['name'],names[row['reference_state']],'P05/3.0' if row['preparation_ready_technical'] else ui('Нужна полная lineage P05'),str(row['core_source_z'])]
                for j,x in enumerate(values):self.sources.setItem(i,j,QTableWidgetItem(x))
            blockers=join_text('\n', ('• '+b['code']+': '+b['message'] for b in self.plan['blockers']))
            self.detail.setPlainText(ui('План {0} · {1}\nЧеловеческая GT: {2}/2 для выбранного канала.\n\nДва fold A→B / B→A; затем новый старт от исходной модели на A+B.\nЭффективный batch: 3 во внутренних folds, 6 в итоговом обучении.\nAdamW: LR 1e-6 → 1e-5; weight decay 0.1; clip norm 1.0.\nCycle и stock epoch различаются. M требует обоих tile pools; K — измеренного времени полной 3D-валидации.\nCHECK не читается. O06 не выбирается автоматически.\n\n',
                                         (self.plan['id'][:12]), (self.plan['state']), (self.plan['human_GT_complete']))+blockers)
            self.scope.setText(ui('Дообучение ')+self.target.currentText()+': '+str(self.plan['human_GT_complete'])+ui('/2 человеческих TRAIN GT. '
                               'Открытые O06 и профиль полной 3D-валидации сохраняются. Фантомы учитываются отдельно.'))
        except RouteError as e:
            self.plan=None;self.sources.setRowCount(0);self.detail.setPlainText(e.code+'\n'+diagnostic(e))
            self.scope.setText(ui('Дообучение на реальных данных: ')+diagnostic(e)+ui(' Синтетический маршрут доступен во вкладке «Сквозной 3D-цикл».'))

    def set_busy(self,busy):
        self.busy=busy;active=self.project is not None and not busy
        self.new_training_route.setEnabled(active)
        self.synthetic.set_busy(busy)
        self.real.set_busy(busy)
        self.adaptive.set_busy(busy)
        self.xy.set_busy(busy)
        self.owner_data.set_busy(busy)
        for w in [self.target,self.seed,self.microbatch,self.threads,self.updates,self.audit,self.save,self.pilot,self.probe,self.start,self.report_button,self.engineering,self.runs,self.prepare_context,self.use_context]:w.setEnabled(active)
        self.pause.setEnabled(busy and self.active_run is not None);self.cancel.setEnabled(busy and self.active_run is not None)
        self.refresh_run()

    def refresh_runs(self):
        selected=self.runs.currentData();self.runs.blockSignals(True);self.runs.clear()
        if self.project:
            records=self.project.list('training_run')
            for record in sorted(records,key=lambda r:r.get('created_at','')):
                self.runs.addItem(ui('ФАНТОМЫ · ')+record['id'][:8],record['path'])
        index=self.runs.findData(selected)
        if index>=0:self.runs.setCurrentIndex(index)
        elif self.runs.count():self.runs.setCurrentIndex(self.runs.count()-1)
        self.runs.blockSignals(False);self.refresh_run()

    def refresh_run(self,*_):
        path=self.active_run if self.busy else self.runs.currentData()
        if self.project is None or not path:
            self.resume.setEnabled(False);return
        try:
            directory=inside(self.project.directory,path);state=json.loads((directory/'run.json').read_text())
            intent=json.loads((directory/'control.json').read_text())['intent']
            plan=json.loads((directory/'plan.json').read_text());deadline=plan['deadline_unix']
            self.run_detail.setPlainText(ui('ФАНТОМЫ · {0}\nСостояние: {1} · intent: {2}\nOptimizer updates: {3}\nCheckpoint: {4}\nЗафиксированный план этого запуска: {5} updates/fold; seed {6}; microbatch {7}; CPU {8}.\nСохранение: оба optimizer/model, RNG, sampler, controller, hashes.\nПолная 3D-валидация: не выполнялась. Научная модель C: не создана.',
                    (state['run_id']), (state['state']), (intent), (state.get('updates', {})), (state.get('checkpoint_generation', 'ещё не создан')), (plan['updates_per_fold']), (plan['seed']), (plan['microbatch']), (plan['threads'])))
            resumable=state['state'] in ['PAUSED','RUNNING','FAILED','LIMIT_WALL_TIME']
            self.resume.setEnabled(not self.busy and intent!='CANCEL' and resumable and time.time()<deadline and (directory/'latest.json').exists())
            if resumable and time.time()>=deadline:
                self.run_detail.appendPlainText(ui('Исходный срок проверки истёк. Для нового запуска создайте новый ID.'))
            d=directory/'diagnostics.json'
            self.plot.rows=json.loads(d.read_text())['rows'] if d.exists() else []
            self.plot.update()
        except (OSError,ValueError,KeyError,RouteError) as error:
            self.resume.setEnabled(False)
            self.plot.rows=[];self.plot.update()
            self.run_detail.setPlainText(ui('Состояние недоступно: ')+diagnostic(error))

    def send_control(self,intent):
        path=self.active_run if self.busy else self.runs.currentData()
        if path:self.controlRequested.emit({'path':path,'intent':intent})

    def accept_plan(self,plan):
        self.saved.setText(ui('Неизменяемый план сохранён: ')+plan['id'][:12]+' · '+plan['state'])

    def accept_pilot(self,pilot,select=True):
        rows=pilot['rows'];self.norm_table.setRowCount(len(rows))
        for i,row in enumerate(rows):
            values=[row['name']+' · '+self.target_names[row['target']],row['domain'],str(row['requested_source_z']),
                    '—' if row.get('P1') is None else f"{row['P1']:.6g}",'—' if row.get('P99_8') is None else f"{row['P99_8']:.6g}",row['state']]
            for j,value in enumerate(values):self.norm_table.setItem(i,j,QTableWidgetItem(value))
        if select:self.content.setCurrentIndex(1)
        self.saved.setText(ui('O06: описательный пилот сохранён. Профиль не принят; W и GT не изменены.'))
        sets={r.get('working_set','CURRENT_ANNOTATION_WORKING') for r in rows}
        self.context_state.setText(ui('Вход показанного пилота: ')+join_text(', ', (sorted(sets)))+ui(' · GT не перепривязана.'))

    def accept_context(self,result):
        self.norm_table.setRowCount(0)
        self.use_context.setChecked(True)
        self.context_state.setText(ui('Готовы отдельные P05-контексты двух TRAIN: все наблюдаемые Z, три канала. '
                                  'Для сравнения областей нажмите «Пилот O06». GT не перепривязана.'))
        self.saved.setText(ui('W-контексты сохранены отдельно; область нормализации остаётся открытой.'))
        self.content.setCurrentIndex(1)

    def accept_probe(self,result):
        self.detail.setPlainText(self.detail.toPlainText()+ui('\n\nФактический backend: ')+result['state']+ui('\nОдна модель: оценка weights/grad/AdamW {0:.2f} GiB без activations.\nДва одновременно размещённых folds: {1:.2f} GiB · {2}.\nДоступно: {3:.2f} GiB. Полный forward/backward: NOT_RUN.\nВесовые массивы не выделялись: checkpoint прочитан на meta device.',
                    (result['estimated_CPU_float32_weight_grad_AdamW_bytes'] / 1024 ** 3), (result['estimated_two_resident_folds_bytes'] / 1024 ** 3), (result['paired_resident_capacity']), (result['memory']['MemAvailable'] / 1024 ** 3)))
        self.content.setCurrentIndex(0)

    def accept_run(self,result):
        self.active_run=None;self.refresh_runs();self.saved.setText(ui('Фантомы: ')+result['state']+ui(' · научная модель не создана.'))
        self.content.setCurrentIndex(2)

    def accept_report(self,result):
        self.report.setSource(QUrl.fromLocalFile(str(inside(self.project.directory,result['path'])/'report.html')))
        self.content.setCurrentIndex(3)
        self.saved.setText(ui('Отчёт сохранён: ')+result['path'])
