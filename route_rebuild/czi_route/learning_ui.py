"""Experiment learning wizard and offline-capable run monitor."""

from .ui_text import ui, join_text, diagnostic
import html
import json
import sys
from pathlib import Path

from PySide6.QtCore import Qt,QTimer,Signal
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView, QAbstractItemView
from .qt_text import text_value, QDialog, QFormLayout, QLabel, QComboBox, QCheckBox, QSpinBox, QPushButton, QLineEdit, QFileDialog, QTableWidget, QTableWidgetItem, QProgressBar, QTextBrowser, QTabWidget, QListWidget, QListWidgetItem, QMessageBox, QGroupBox, QWidget

from .core import TARGETS
from .remote_contracts import read_json,require
from .adaptive_ui import Task
from . import experiment_manager as E
from . import learning_protocol as P
from . import learning_run as R
from .learning_gui_support import PageRows, result_key, language_bar, bounded_header, label, reason

NAMES={'488_soma':ui('AF488 · сомы'),'647_soma':ui('AF647 · сомы'),'DAPI_nucleus':ui('DAPI · ядра')}
STATES={'PENDING':ui('Готов к запуску'),'RUNNING':ui('Выполняется'),'COMPLETE':ui('Завершён'),'PARTIAL':ui('Частичный результат'),'PAUSED':ui('Пауза'),
        'PAUSED_LIMIT':ui('Лимит исчерпан · состояние сохранено'),'PAUSED_DISK':ui('Недостаточно диска · состояние сохранено'),
        'CANCELLED':ui('Отменён'),'FAILED':ui('Ошибка'),'WAIT_RESOURCE':ui('Ресурс занят'),'WAIT_CONNECTION':ui('Ожидается подключение'),
        'WAIT_RECEIVE':ui('Вычисление завершено · получение'),'PREPARING':ui('Подготовка')}
STATES.update(FROZEN=ui('План закреплён · не запущен'),INTERRUPTED=ui('Процесс остановлен · доступно продолжение'),WAIT_RESULT=ui('Ожидается результат'),BLOCKED=ui('Нужны входы'),WAIT_GT=ui('Нужна готовая GT'),WAIT_MODEL=ui('Нужна модель'))
STATES.update(LEARNING_STALE_SOURCE=ui('Исходная W/GT изменилась или недоступна'),LEARNING_DRAFT_CHANGED=ui('Аннотация обновлена'),CHECK_FAILED=ui('Ошибка проверки'))
STAGES={'FINAL':ui('Итоговое обучение'),'INNER':ui('Внутренняя проверка TRAIN'),'TRAIN_VALIDATION':ui('Оценка TRAIN'),'CHECK':ui('Оценка CHECK'),'XY_INFERENCE':ui('Послойная сегментация'),'CHECK_3D':ui('Объёмная оценка CHECK'),'PROJECT_MASK_READY':ui('Готова маска проекта'),'CHECKPOINT_SAVED':ui('Состояние сохранено'),'FINAL_MODEL_READY':ui('Модель готова')}
STAGES.update(NO_INNER_GAIN=ui('Нет прироста по TRAIN'),APPLICATION=ui('Обработка сцен'))


def button(text,fn,layout):
    b=QPushButton(text);b.setAutoDefault(False);b.clicked.connect(fn);layout.addWidget(b);return b


def keep_dialog(dialogs,dialog):
    """Own a modeless window only until its close, including large array viewers."""
    dialogs.append(dialog);dialog.setAttribute(Qt.WA_DeleteOnClose,True)
    def forget(*_):
        if dialog in dialogs:dialogs.remove(dialog)
    dialog.destroyed.connect(forget)
    return dialog

def reason_text(value):
    return value.get('message',value.get('reason','')) if isinstance(value,dict) else str(value or '')

def readonly_table(table):
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)


class Wizard(QDialog):
    created=Signal(object)
    frozen=Signal(object)
    def __init__(self,experiment,source_ids,parent=None,*,python=None,base=None,preferred=None,remote_provider=None,snapshot=None,catalog_selection=None):
        super().__init__(parent)
        from copy import deepcopy
        self.experiment=Path(experiment);self.value=deepcopy(snapshot) if snapshot is not None else E.read(experiment)
        self.ids=list(source_ids);self.task=None;self.provider=remote_provider;self.preferred=preferred or {};self.run_root=None
        self.scope_ready=False;self.declared={};self.scope_gaps={};self.source_views=[];self._previewing=False
        self.catalog_selection = catalog_selection
        rows=[self.value['sources'][s] for s in self.ids]
        require(rows and all(s['role']=='TRAIN' for s in rows),'LEARNING_SOURCES',ui('Выберите TRAIN текущего запуска.'))
        self.environment=rows[0]['environment'];require(all(s['environment']==self.environment for s in rows),'LEARNING_ENVIRONMENT',ui('Разделите REAL и SYN наборы.'))
        self.setWindowTitle(ui('COMPASS · накопительное обучение и CHECK'));self.resize(1160,840)
        layout=QVBoxLayout(self);self.language_selector=language_bar(self,layout);intro=QLabel(self.value['title']+' · '+(ui('SYN: инженерная проверка без Cellpose') if self.environment=='SYNTHETIC' else ui('Реальные данные'))+'\n'+str(self.experiment))
        intro.setWordWrap(True);layout.addWidget(intro);self.steps=QTabWidget();layout.addWidget(self.steps,1)
        pages=[]
        for title in (ui('1 · Каналы'),ui('2 · Исходные веса'),ui('3 · Текущий TRAIN'),ui('4 · Режим и folds'),ui('5 · CHECK и проекты'),ui('6 · Ресурсы'),ui('7 · Проверка и запуск')):
            page=QWidget();v=QVBoxLayout(page);self.steps.addTab(page,title);pages.append(v)
        self.route=QComboBox();self.route.addItem(ui('2D · приобретённые XY'),'XY');self.route.addItem(ui('3D · ортогональные сечения'),'ORTHOGONAL')
        self.engine=QComboBox();self.engine.addItem(ui('Полный Cellpose-SAM v2'),'FULL_CPSAM')
        if self.environment=='SYNTHETIC':self.engine.addItem(ui('SYN · аналитическая проверка, без Cellpose'),'ANALYTICAL');self.engine.setCurrentIndex(1)
        parents=[self.value['models'][m] for m in self.preferred.values() if m in self.value['models']]
        if parents and len({m['route'] for m in parents})==1:self.route.setCurrentIndex(self.route.findData(parents[0]['route']))
        if parents and len({m['model_engine'] for m in parents})==1:self.engine.setCurrentIndex(self.engine.findData(parents[0]['model_engine']))
        form=QFormLayout();pages[0].addLayout(form);form.addRow(ui('Маршрут'),self.route);form.addRow(ui('Модель'),self.engine)
        channels=QHBoxLayout();pages[0].addLayout(channels);self.targets={}
        for t in TARGETS:
            w=QCheckBox(NAMES[t]);available=any(s['role']=='TRAIN' and s['target']==t and s['environment']==self.environment and s['reference_ready'] for s in E.latest_sources(self.value));w.setChecked(any(s['target']==t for s in rows));w.setEnabled(available);w.toggled.connect(self.preview);channels.addWidget(w);self.targets[t]=w
        note=QLabel(ui('Один проект — один биологический n. Текущий TRAIN, история предшественников и проверочные CHECK выбираются отдельно.\nПри продолжении от весов создаётся новый запуск и новый оптимизатор.'));note.setWordWrap(True);pages[0].addWidget(note);pages[0].addStretch()
        self.initial_tabs=QTabWidget();pages[1].addWidget(self.initial_tabs,1);self.initials={}
        for t in TARGETS:
            choices=QListWidget();choices.setSelectionMode(QListWidget.SingleSelection);choices.itemChanged.connect(self.preview);self.initials[t]=choices;self.initial_tabs.addTab(choices,NAMES[t])
        self.ancestry_view=QTextBrowser();pages[1].addWidget(self.ancestry_view,1);button(ui('Подробные основания выбранных весов…'),self.initial_details,pages[1])
        self.pool_rows=[s for s in E.latest_sources(self.value) if s['role']=='TRAIN' and s['environment']==self.environment and not self.value['projects'][s['project_id']]['archived']]
        self.pool_rows.sort(key=lambda s:(s['biological_unit_id'],s['scene_id'],TARGETS.index(s['target'])))
        self.pool_table=QTableWidget(len(self.pool_rows),8);self.pool_table.setObjectName('learningCurrentPool')
        self.pool_table.setHorizontalHeaderLabels([ui('Сейчас'),'n','TRAIN',ui('Канал'),ui('Видел родитель'),ui('История'),'GT / Z',ui('Доля')])
        self.pool_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);self.pool_table.horizontalHeader().setStretchLastSection(True)
        for i,s in enumerate(self.pool_rows):
            for j,x in enumerate(['',s['biological_unit_id'],s['scene_id'],NAMES[s['target']],'—','—',(ui('Готово') if s['reference_ready'] else ui('Нет GT'))+' · '+str(len(s['geometry']['source_z'])),'—']):
                item=QTableWidgetItem(text_value(x));item.setFlags(Qt.ItemIsEnabled|Qt.ItemIsSelectable);self.pool_table.setItem(i,j,item)
            item=self.pool_table.item(i,0);item.setFlags(item.flags()|Qt.ItemIsUserCheckable);item.setData(Qt.UserRole,s['id']);item.setCheckState(Qt.Checked if s['id'] in self.ids else Qt.Unchecked)
        self.pool_table.itemChanged.connect(self.preview);pages[2].addWidget(self.pool_table)
        line=QHBoxLayout();pages[2].addLayout(line)
        button(ui('Все готовые TRAIN'),lambda:self.set_pool('ALL'),line);button(ui('Исходный выбор'),lambda:self.set_pool('INITIAL'),line);button(ui('Очистить'),lambda:self.set_pool('NONE'),line)
        button(ui('Открыть выбранную W / GT…'),self.pool_details,line)
        self.mode=QComboBox();self.mode.addItem(ui('Стандартное · ровно 100 эпох'),'FIXED_100');self.mode.addItem(ui('Адаптивное · чистая проверка TRAIN'),'ADAPTIVE')
        self.seed=QSpinBox();self.seed.setRange(0,2**31-1);self.seed.setValue(42)
        form=QFormLayout();pages[3].addLayout(form);form.addRow(ui('Режим'),self.mode);form.addRow('Seed',self.seed)
        self.fold_view=QTextBrowser();pages[3].addWidget(self.fold_view,1)
        self.check_scope=QComboBox()
        from .learning_workflow import SCOPES
        for title,code in zip((ui('Участники обучения и проекты применения'),ui('Участники текущего обучения и истории'),ui('Проекты применения'),ui('Выбранные проекты CHECK')),SCOPES):self.check_scope.addItem(title,code)
        self.auto=QCheckBox(ui('После готовности моделей проверить CHECK: XY и объёмную ветвь'));self.auto.setChecked(True)
        form=QFormLayout();pages[4].addLayout(form);form.addRow(ui('Область CHECK'),self.check_scope);pages[4].addWidget(self.auto)
        scopes=QHBoxLayout();pages[4].addLayout(scopes);self.check_projects=QListWidget();self.application_projects=QListWidget()
        for title,widget in [(ui('Явный выбор CHECK'),self.check_projects),(ui('Проекты последующего применения'),self.application_projects)]:
            column=QVBoxLayout();scopes.addLayout(column);column.addWidget(QLabel(title));column.addWidget(widget)
            for pid,p in sorted(self.value['projects'].items(),key=lambda x:(x[1]['biological_unit_id'],x[0])):
                if p['environment']!=self.environment:continue
                item=QListWidgetItem(p['biological_unit_id']+' · '+p['title']+(ui(' · архив') if p['archived'] else ''));item.setData(Qt.UserRole,pid);item.setFlags(item.flags()|Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked if pid in {s['project_id'] for s in rows} else Qt.Unchecked);widget.addItem(item)
            widget.itemChanged.connect(self.preview)
        self.scope_view=QTextBrowser();pages[4].addWidget(self.scope_view,1)
        assembly_line=QHBoxLayout();pages[4].addLayout(assembly_line);self.assembly=QLineEdit();self.assembly.setPlaceholderText(ui('Готовый комплект сборки Z для объёмного CHECK'));assembly_line.addWidget(self.assembly,1)
        button(ui('Выбрать сборку…'),lambda:self.pick(self.assembly,False),assembly_line)
        self.place=QComboBox();self.place.addItem(ui('Этот компьютер · CPU'),'LOCAL');self.place.addItem(ui('Удалённый сервер'),'REMOTE')
        self.server=QComboBox();self.server.addItem(ui('Выберите сохранённый сервер…'),None)
        from .server_setup import saved_profiles
        for path,cfg in saved_profiles():self.server.addItem(cfg.get('name',path.parent.name),str(path))
        if self.provider:self.server.addItem(ui('Подключённый тестовый сервер'),'PROVIDER');self.server.setCurrentIndex(self.server.count()-1)
        self.hours=QSpinBox();self.hours.setRange(1,168);self.hours.setValue(24)
        form=QFormLayout();pages[5].addLayout(form)
        for title,w in [(ui('Где выполнять'),self.place),(ui('Сервер'),self.server),(ui('Общий лимит, часов'),self.hours)]:form.addRow(title,w)
        self.advanced=QGroupBox(ui('Вычислительная среда и результаты'));advanced=QFormLayout(self.advanced)
        candidate=Path.home()/'.local/share/compass-czi63x/environments/cellpose-cpu-py312-candidate-v2/bin/python'
        self.python=QLineEdit(str(python or (candidate if candidate.exists() else sys.executable)))
        self.base=QLineEdit(str(base or Path.home()/'.local/share/compass-czi63x/model-inputs/cpsam_v2-0f1cc3f7ecdd8a03/cpsam_v2'));self.directory=QLineEdit(str(self.experiment/'runs'))
        for name,edit,is_dir in [(ui('Исходные cpsam v2'),self.base,False),('Python Cellpose',self.python,False),(ui('Каталог результатов'),self.directory,True)]:
            line=QHBoxLayout();line.addWidget(edit);choose=QPushButton(ui('Выбрать…'));choose.setAutoDefault(False);line.addWidget(choose);advanced.addRow(name,line);choose.clicked.connect(lambda checked=False,e=edit,d=is_dir:self.pick(e,d))
        pages[5].addWidget(self.advanced);pages[5].addStretch()
        self.summary=QLabel();self.summary.setWordWrap(True);self.summary.setTextInteractionFlags(Qt.TextSelectableByMouse);pages[6].addWidget(self.summary)
        self.forecast=QTextBrowser();pages[6].addWidget(self.forecast,1)
        self.note=QLabel(ui('CHECK не выбирает веса, эпохи, LR или сборку. Новые данные/веса требуют нового запуска; продолжение восстанавливает прежний запуск.'));self.note.setWordWrap(True);layout.addWidget(self.note)
        actions=QHBoxLayout();layout.addLayout(actions);self.previous=button(ui('Назад'),lambda:self.steps.setCurrentIndex(max(0,self.steps.currentIndex()-1)),actions)
        self.next=button(ui('Далее'),lambda:self.steps.setCurrentIndex(min(6,self.steps.currentIndex()+1)),actions)
        self.start=button(ui('Зафиксировать и начать дообучение'),self.start_run,actions);self.start.setObjectName('learningFreezeStart');self.close_button=button(ui('Закрыть'),self.reject,actions)
        self.preview_debounce=QTimer(self);self.preview_debounce.setSingleShot(True);self.preview_debounce.timeout.connect(self.preview)
        for w in (self.route,self.engine):w.currentIndexChanged.connect(self.refresh_initials)
        for w in (self.mode,self.place,self.server,self.check_scope):w.currentIndexChanged.connect(self.preview)
        for edit in (self.base,self.directory,self.assembly):edit.textChanged.connect(self.queue_preview)
        for w in (self.seed,self.hours):w.valueChanged.connect(self.preview)
        self.auto.toggled.connect(self.preview);self.steps.currentChanged.connect(self.step_changed)
        if catalog_selection:
            self.route.setEnabled(False)
            self.engine.setEnabled(False)
            for target in self.targets.values():
                target.setEnabled(False)
            self.initial_tabs.setEnabled(False)
            pages[2].setEnabled(False)
            self.check_scope.setCurrentIndex(3)
            self.check_scope.setEnabled(False)
            self.check_projects.setEnabled(False)
            self.auto.setChecked(bool(catalog_selection['CHECK']) and
                                 all(r['state']=='ELIGIBLE' for r in catalog_selection['check_rows']))
        self.frozen.connect(self.started);self.refresh_initials();self.step_changed();QTimer.singleShot(0,self.load_scopes)

    def step_changed(self,*_):
        i=self.steps.currentIndex();self.previous.setEnabled(i>0 and self.task is None);self.next.setVisible(i<6);self.start.setVisible(i==6)

    def load_scopes(self):
        from .learning_workflow import declared_stacks
        def read():
            result={};gaps={}
            for pid in self.value['projects']:
                try:result[pid]=declared_stacks(self.value,pid)
                except Exception as error:result[pid]=[];gaps[pid]=str(error)
            return result,gaps
        self.task=Task(read,self);task=self.task;task.done.connect(lambda v:self.scopes_loaded(v));task.failed.connect(self.failed);task.finished.connect(lambda:self.finished(task));task.start()

    def scopes_loaded(self,value):self.declared,self.scope_gaps=value;self.scope_ready=True

    def selected_ids(self):
        enabled={t for t,w in self.targets.items() if w.isChecked()}
        return [s['id'] for i,s in enumerate(self.pool_rows) if s['target'] in enabled and self.pool_table.item(i,0).checkState()==Qt.Checked]

    def selected_projects(self,widget):return [widget.item(i).data(Qt.UserRole) for i in range(widget.count()) if widget.item(i).checkState()==Qt.Checked]

    def set_pool(self,kind):
        self.pool_table.blockSignals(True)
        for i,s in enumerate(self.pool_rows):self.pool_table.item(i,0).setCheckState(Qt.Checked if s['reference_ready'] and (kind=='ALL' or kind=='INITIAL' and s['id'] in self.ids) else Qt.Unchecked)
        self.pool_table.blockSignals(False);self.preview()

    def pool_details(self):
        i=self.pool_table.currentRow()
        if i<0:return
        from .learning_catalog_ui import RecordDialog
        dialog=keep_dialog(self.source_views,RecordDialog(self.experiment,self.pool_rows[i],self));dialog.destroyed.connect(self.preview);dialog.show();self.preview()

    def initial_details(self):
        item=self.initials[TARGETS[self.initial_tabs.currentIndex()]].currentItem()
        if item is None or item.data(Qt.UserRole) is None:return
        from .learning_catalog_ui import RecordDialog
        dialog=keep_dialog(self.source_views,RecordDialog(self.experiment,self.value['models'][item.data(Qt.UserRole)],self));dialog.destroyed.connect(self.preview);dialog.show();self.preview()

    def pick(self,edit,directory):
        path=QFileDialog.getExistingDirectory(self,ui('Каталог')) if directory else QFileDialog.getOpenFileName(self,ui('Файл'))[0]
        if path:edit.setText(path)

    def refresh_initials(self,*_):
        for t,choices in self.initials.items():
            choices.blockSignals(True);choices.clear()
            models=[(mid,m) for mid,m in self.value['models'].items() if m['target']==t and m['route']==self.route.currentData()
                    and m['model_engine']==self.engine.currentData() and m['data_environment']==self.environment
                    and m.get('status')=='FINAL_MODEL_READY'
                    and (m['model_engine']!='ANALYTICAL' or m['model_kind']=='SYNTHETIC_ANALYTICAL_EXPERIMENT_NOT_CPSAM')]
            preferred_available=self.preferred.get(t) in {mid for mid,_ in models}
            item=QListWidgetItem(ui('Исходные cpsam v2') if self.engine.currentData()=='FULL_CPSAM' else ui('SYN · исходная аналитическая модель'))
            item.setData(Qt.UserRole,None);item.setFlags(item.flags()|Qt.ItemIsUserCheckable);item.setCheckState(Qt.Unchecked if preferred_available else Qt.Checked);choices.addItem(item)
            for mid,m in sorted(models,key=lambda p:(p[1]['run_id'],p[0])):
                label=ui('Модель ')+m['run_id'][:8]+ui(' · история ')+join_text(', ', (m['trained_biological_units']))+' · '+mid[:10]
                if not E.exposures(self.value,mid)['history_known']:label+=ui(' · история TRAIN неполная')
                row=QListWidgetItem(label);row.setData(Qt.UserRole,mid);row.setToolTip(ui('Предшественник: ')+str(m['parent_model_id'] or 'BASE')+'\nSHA256 '+m['weights']['sha256'])
                row.setFlags(row.flags()|Qt.ItemIsUserCheckable);row.setCheckState(Qt.Checked if self.preferred.get(t)==mid else Qt.Unchecked);choices.addItem(row)
            choices.blockSignals(False)
        self.preview()

    def options(self):
        targets=[t for t,w in self.targets.items() if w.isChecked()]
        initializations={t:[self.initials[t].item(i).data(Qt.UserRole) for i in range(self.initials[t].count()) if self.initials[t].item(i).checkState()==Qt.Checked] for t in targets}
        return targets,initializations

    def queue_preview(self,*_):
        # File paths can arrive as a burst of VNC key events. Rebuilding the
        # complete CHECK closure per character starves native input/timers.
        self.preview_value=None;self.start.setEnabled(False)
        self.summary.setText(ui('Настройки изменены. Обновляется план TRAIN и CHECK…'))
        self.preview_debounce.start(200)

    def preview(self,*_):
        if not hasattr(self,'summary') or self._previewing:return
        self.preview_debounce.stop()
        self._previewing=True
        try:
            from . import learning_workflow as W
            targets,initializations=self.options();require(targets,'LEARNING_TARGETS',ui('Выберите канал.'))
            require(self.value.get('_composite_commit'),'OPERATION_AUTHORITY_MIGRATION_REQUIRED',ui('Сначала согласуйте идентичности и право записи эксперимента.'))
            ids=self.selected_ids();rows=[self.value['sources'][s] for s in ids]
            check_options = dict(check_projects=self.selected_projects(self.check_projects))
            if self.catalog_selection:
                checks = [sid for sid in self.catalog_selection['CHECK'] if self.value['sources'][sid]['target'] in targets]
                check_options = dict(check_projects=sorted({self.value['sources'][sid]['project_id'] for sid in checks}),check_ids=checks)
            prepared=W.preview(self.value,ids,targets,initializations=initializations,route=self.route.currentData(),mode=self.mode.currentData(),seed=self.seed.value(),
                application_projects=self.selected_projects(self.application_projects),check_scope=self.check_scope.currentData(),**check_options)
            self.preview_value=prepared;details={r['source_id']:r for r in prepared['sources']};counts=[];folds=[];history=[]
            self.pool_table.blockSignals(True)
            for i,s in enumerate(self.pool_rows):
                r=details.get(s['id']);known=prepared['ancestry'].get(s['target'])
                seen=ui('Неизвестно') if known and not known['history_known'] else ui('Да') if known and s['native_identity'] in known['source_identities'] else ui('Нет')
                for col,text in [(4,seen),(5,ui('Неполная') if known and not known['history_known'] else ui('Подтверждена')),(7,f"{r['share']:.4f}" if r else '—')]:self.pool_table.item(i,col).setText(text)
            self.pool_table.blockSignals(False)
            for t in targets:
                d=prepared['dose'][t];counts.append(NAMES[t]+ui(': {0} n · {1} TRAIN · {2} обновлений/эпоху · 100 эпох = {3} обновлений', (d['biological_units']), (d['unique_TRAIN']), (d['updates_per_epoch']), (d['fixed100_updates'])))
                for f in prepared['folds'][t]:
                    names=lambda ids:join_text(', ', (self.value['sources'][s]['biological_unit_id']+'/'+self.value['sources'][s]['scene_id'] for s in ids))
                    folds.append(NAMES[t]+' · '+f['id']+' · '+f['scope']+ui('\nОбучается: ')+names(f['fit'])+ui('\nПроверяется: ')+names(f['validation']))
                for mid in initializations[t]:
                    if mid is None:history.append(NAMES[t]+ui(': BASE · история проектов отсутствует'))
                    else:
                        m=self.value['models'][mid];known=E.exposures(self.value,mid)
                        history.append(NAMES[t]+': '+mid+'\nSHA '+m['weights']['sha256']+ui('\nРанее обучалась на ')+join_text(', ', (m['trained_biological_units']))+ui('\nИстория: ')+(ui('подтверждена') if known['history_known'] else 'ANCESTRY_UNKNOWN')+ui('\nПредшественники: ')+join_text(', ', (x['id'] for x in E.lineage(self.value,mid)[1:])))
            self.ancestry_view.setPlainText(join_text('\n\n', (history))+ui('\n\nИсторические данные не добавляются в текущий TRAIN автоматически.'))
            self.fold_view.setPlainText((join_text('\n\n', (folds)) if folds else ui('Фиксированная доза: 100 эпох без выбора короткой эпохи по CHECK.'))+ui('\n\nВсе преобразования и профили внутри folds используют только fit TRAIN. Финальная модель стартует заново от выбранных исходных весов.'))
            scope=W.check_plan(self.value,'PREVIEW',prepared,self.experiment,declared_scopes=self.declared)
            ready={s['id']:s for s in scope['sources']};lines=[]
            for r in scope['roster']:
                s=ready.get(r['source_id']);lines.append(r['biological_unit_id']+' / '+r['scene_id']+' / '+NAMES[r['target']]+' · '+(ui('GT готова') if s and s['reference_ready'] else ui('Ожидается GT')))
            for r in scope['unknown_rosters']:lines.append(r['biological_unit_id']+ui(' · состав CHECK не объявлен'))
            for pid,reason in self.scope_gaps.items():
                if pid in scope['expected_projects']:lines.append(self.value['projects'][pid]['title']+ui(' · чтение состава CHECK: ')+reason)
            self.scope_view.setPlainText((ui('Загружается состав CHECK…\n') if not self.scope_ready else '')+join_text('\n', (lines))+ui('\n\nCHECK не добавляет TRAIN. Повторная проверка прежних CHECK не является впервые слепой оценкой.'))
            if self.catalog_selection:
                lines = [r['scene_id']+' / '+NAMES[r['target']]+' · '+r['state']
                         for r in self.catalog_selection['check_rows'] if r['target'] in targets] or [ui('Редакция CHECK не выбрана для этих каналов.')]
                self.scope_view.setPlainText(join_text('\n', (lines)))
            self.check_projects.setEnabled(not self.catalog_selection and self.check_scope.currentData()=='EXPLICIT_PROJECTS')
            if self.auto.isChecked():require(prepared['check_project_ids'],'LEARNING_CHECK_SCOPE',ui('Выберите проекты CHECK или отключите автоматическую проверку.'))
            if self.place.currentData()=='REMOTE':require(self.server.currentData(),'LEARNING_SERVER',ui('Выберите сервер новой совместимой сборки.'))
            if self.engine.currentData()=='FULL_CPSAM':
                from .learning_resources import estimate
                import shutil
                base=Path(self.base.text()).expanduser();require(base.is_file(),'LEARNING_BASE',ui('Укажите закреплённые исходные cpsam v2.'))
                size=base.stat().st_size;resource=estimate(size,len(targets),adaptive=self.mode.currentData()=='ADAPTIVE',source_bytes=sum(s['data']['bytes'] for s in rows),candidates=max(map(len,initializations.values())))
                needed=resource['required_bytes']
                if self.place.currentData()=='REMOTE':
                    unique={self.value['models'][mid]['weights']['sha256']:self.value['models'][mid]['weights']['bytes'] for values in initializations.values() for mid in values if mid}
                    needed=size+sum(unique.values())+len(targets)*size+sum(s['data']['bytes'] for s in rows)+2*1024**3
                    counts.append(ui('Сервер: не менее {0:.1f} GiB; точная среда закрепляется перед первым обновлением.', (resource['required_bytes'] / 1024 ** 3)))
                directory=Path(self.directory.text()).expanduser()
                while not directory.exists() and directory!=directory.parent:directory=directory.parent
                require(shutil.disk_usage(directory).free>=needed,'LEARNING_DISK',ui('Недостаточно места для полного состояния. Выберите другой каталог.'))
                counts.append(ui('Этот компьютер: не менее {0:.1f} GiB. Дополнительные архивные доказательства проверяются при заморозке.', (needed / 1024 ** 3)))
            else:counts.append(ui('SYN: полный маршрут и механика состояний; реальный Cellpose не запускается.'))
            conditional=any(None in initializations[t] and len(initializations[t])>1 for t in targets)
            logical=sum(2+(any(mid is not None for mid in initializations[r['target']])) for r in scope['roster'])
            counts.append('CHECK: '+str(len(scope['expected_projects']))+ui(' проектов · ')+str(len(scope['roster']))+ui(' стек/канал · ')+(ui('до ') if conditional else '')+str(logical)+ui(' строк сравнения на ветвь')+(ui(' · состав частично неизвестен') if scope['unknown_rosters'] else ''))
            if self.route.currentData()=='XY' and self.environment=='REAL' and not self.assembly.text().strip():counts.append(ui('Для объёмной проверки потребуется ранее замороженный комплект сборки Z; XY CHECK доступен отдельно.'))
            counts.append(ui('Лимит: ')+str(self.hours.value())+' ч · '+(ui('Этот компьютер') if self.place.currentData()=='LOCAL' else ui('Удалённый сервер')))
            self.summary.setText(join_text('\n', (counts))+ui('\nТекущий вклад n равный; историческая доза не выравнивается. CHECK не выбирает политику.'));self.summary.setStyleSheet('color:#24445f')
            self.forecast.setPlainText(ui('ТЕКУЩИЙ TRAIN\n')+join_text('\n', (r['biological_unit_id']+' / '+r['scene_id']+' / '+NAMES[r['target']]+ui(' · доля ')+str(r['share']) for r in prepared['sources']))+ui('\n\nИСХОДНЫЕ ВЕСА И ИСТОРИЯ\n')+join_text('\n\n', (history))+ui('\n\nПРИМЕНЕНИЕ ПОСЛЕ ОБУЧЕНИЯ\n')+join_text(', ', (self.value['projects'][p]['title'] for p in prepared['application_project_ids'])))
            self.start.setEnabled(self.task is None and self.scope_ready and not self.source_views)
        except Exception as error:
            self.preview_value=None
            self.ancestry_view.setPlainText(ui('Текущий выбор требует исправления: ')+diagnostic(error))
            self.forecast.setPlainText(ui('Предыдущий расчёт не относится к текущему выбору. ')+diagnostic(error))
            self.summary.setText(diagnostic(error));self.summary.setStyleSheet('color:#a33b26');self.start.setEnabled(False)
            if getattr(error,'code','')=='WAIT_TRAIN_VALIDATION':self.fold_view.setPlainText(diagnostic(error)+ui('\n\nМожно выбрать стандартные 100 эпох, добавить подходящие TRAIN или начать от BASE. CHECK не заменяет TRAIN-validation.'))
        finally:self._previewing=False
        self.server.setEnabled(self.place.currentData()=='REMOTE');self.step_changed()

    def start_run(self):
        if self.preview_value is None or self.task is not None or not self.scope_ready:return
        self.preview_debounce.stop()
        targets,initializations=self.options();ids=self.selected_ids()
        args=dict(initializations=initializations,base=self.base.text(),route=self.route.currentData(),mode=self.mode.currentData(),
                  model_engine=self.engine.currentData(),seed=self.seed.value(),maximum_seconds=self.hours.value()*3600,auto_check=self.auto.isChecked(),execution_location=self.place.currentData(),
                  workflow_version=2,check_scope=self.check_scope.currentData(),check_projects=self.selected_projects(self.check_projects),application_projects=self.selected_projects(self.application_projects),expected_commit=self.value.get('_composite_commit'))
        if self.catalog_selection:
            args['collection_revisions'] = self.catalog_selection['revisions']
        destination=self.directory.text();place=self.place.currentData();server=self.server.currentData();python=self.python.text();assembly_path=self.assembly.text().strip();preview=self.preview_value
        self.start.setEnabled(False);self.summary.setText(ui('Проверка привязок и диска, закрепление TRAIN и исходных весов…'))
        def work():
            if assembly_path:
                from .learning_assembly import from_selected_set,validate_authority,is_authority
                value=read_json(assembly_path);args['assembly']=validate_authority(value) if is_authority(value) else from_selected_set(self.experiment,assembly_path,preview['check_project_ids'])
            root=R.create(self.experiment,destination,ids,targets,**args);self.frozen.emit(root)
            if place=='LOCAL':R.launch(root,python if args['model_engine']=='FULL_CPSAM' else sys.executable)
            elif server=='PROVIDER':
                from .learning_remote import configuration_from_provider,launch
                configuration=configuration_from_provider(root,self.provider);launch(root,configuration,sys.executable)
            else:
                from .learning_remote import launch
                launch(root,server,sys.executable)
            return root
        self.task=Task(work,self);task=self.task
        self.close_button.setEnabled(False)
        task.done.connect(self.started);task.failed.connect(self.failed);task.finished.connect(lambda:self.finished(task));task.start()

    def finished(self,task):
        if self.task is task:self.task=None
        task.deleteLater();self.close_button.setEnabled(True)
        if self.run_root is not None:self.accept()
        else:self.preview()

    def failed(self,error):self.summary.setText(diagnostic(error));QMessageBox.warning(self,ui('Запуск сохранён · проверьте его состояние') if self.run_root else ui('Дообучение не запущено'),diagnostic(error))

    def started(self,root):
        if self.run_root is not None:return
        self.run_root=Path(root);self.created.emit(self.run_root)

    def reject(self):
        if self.busy():return
        self.preview_debounce.stop()
        for view in list(self.source_views):view.close()
        super().reject()

    def busy(self):return bool(self.task and self.task.isRunning() or any(v.busy() for v in self.source_views))

    def closeEvent(self,event):
        if self.busy():event.ignore();self.summary.setText(ui('Дождитесь завершения текущей операции.'));return
        self.preview_debounce.stop()
        for view in list(self.source_views):view.close()
        super().closeEvent(event)


class RunDialog(QDialog):
    def __init__(self,root,parent=None,*,python=None,provider=None):
        super().__init__(parent);self.root=Path(root).resolve();self.plan=None;self.python=python;self.provider=provider;self.task=None;self.views=[]
        from .experiment_metadata import Client
        self.metadata_client=Client();self.metadata_task=None;self.close_pending=False;self.snapshot=None;self._action_generation=0;self._source_lookup={}
        from . import __version__
        self.setWindowTitle('COMPASS '+__version__+ui(' · накопительное дообучение · ')+self.root.name[:8]);self.resize(1230,850)
        layout=QVBoxLayout(self);self.language_selector=language_bar(self,layout)
        self.status=QLabel(ui('Проверяются сохранённые данные запуска…'));self.status.setWordWrap(True);layout.addWidget(self.status)
        bars=QFormLayout();self.compute=QProgressBar();self.receive=QProgressBar();bars.addRow(ui('Вычисление'),self.compute);bars.addRow(ui('Получение'),self.receive);layout.addLayout(bars)
        self.notice=QLabel();self.notice.setWordWrap(True);self.notice.setTextFormat(Qt.PlainText);self.notice.setTextInteractionFlags(Qt.TextSelectableByMouse);layout.addWidget(self.notice)
        self.coverage=QLabel();self.coverage.setWordWrap(True);self.coverage.setTextFormat(Qt.PlainText);self.coverage.setTextInteractionFlags(Qt.TextSelectableByMouse);layout.addWidget(self.coverage)
        self.progress_table=QTableWidget(0,7);self.progress_table.setHorizontalHeaderLabels([ui('Канал'),ui('Этап'),ui('Эпоха модели'),ui('Выполнено на этапе'),ui('Модель'),ui('Доза текущих n'),ui('Сохранено')]);self.progress_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch);layout.addWidget(self.progress_table)
        actions=QHBoxLayout();layout.addLayout(actions);self.pause=button(ui('Приостановить'),lambda:self.control('PAUSE'),actions)
        self.resume=button(ui('Продолжить этот запуск'),self.resume_run,actions);self.cancel=button(ui('Отменить'),lambda:self.control('CANCEL'),actions)
        self.extra=QSpinBox();self.extra.setRange(1,168);self.extra.setValue(24);actions.addWidget(QLabel(ui('Продление при исчерпании, ч')));actions.addWidget(self.extra)
        actions=QHBoxLayout();layout.addLayout(actions)
        self.report_button=button(ui('Открыть отчёт'),self.open_report,actions);self.export_button=button(ui('Переносимый ZIP…'),self.export,actions)
        self.new_button=button(ui('Новый запуск от весов…'),self.new_from_weights,actions)
        self.check_scope_button=button(ui('CHECK · выбрать проекты…'),self.choose_check_scope,actions)
        self.evaluation_button=button(ui('Многопроектный CHECK…'),self.open_evaluation,actions)
        self.evaluation_button.setObjectName('openMultiProjectCheck')
        self.apply_button=button(ui('Обработать проекты…'),self.apply_projects,actions)
        self.receive_pause=button(ui('Пауза получения'),self.toggle_receiving,actions)
        self.backup_button=button(ui('Эксперимент и состояния…'),self.backup,actions)
        runtime=QWidget();runtime_form=QHBoxLayout(runtime);runtime_form.setContentsMargins(0,0,0,0)
        local_python=str(python or '')
        self.runtime_python=QLineEdit(local_python);self.runtime_python.setPlaceholderText(ui('Python полной совместимой среды Cellpose'))
        runtime_form.addWidget(QLabel(ui('Среда локального продолжения')));runtime_form.addWidget(self.runtime_python,1)
        button(ui('Выбрать Python…'),self.choose_runtime,runtime_form);runtime.setVisible(False);self.runtime_widget=runtime;layout.addWidget(runtime)
        self.tabs=QTabWidget();layout.addWidget(self.tabs,1)
        self.check_table=QTableWidget(0,7);self.check_table.setHorizontalHeaderLabels(['n',ui('Стек'),ui('Канал'),ui('Вариант'),'AP50','AP75',ui('Состояние')]);self.check_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.check_table.setSelectionBehavior(QTableWidget.SelectRows);self.check_table.cellDoubleClicked.connect(lambda *_:self.open_mask())
        check_page=QWidget();check_layout=QVBoxLayout(check_page);check_layout.addWidget(self.check_table)
        self.check_pager=PageRows(self.check_table,check_layout,key=result_key,cells=lambda r:self.result_cells(r,'CHECK'))
        self.mask_button=button(ui('Открыть XY / XZ / YZ выбранного CHECK'),self.open_mask,check_layout);self.tabs.addTab(check_page,ui('CHECK и маски'))
        check3d_page=QWidget();c3=QVBoxLayout(check3d_page);self.check3d_table=QTableWidget(0,7);self.check3d_table.setHorizontalHeaderLabels(['n',ui('Стек'),ui('Канал'),ui('Вариант'),'AP50 · 3D','AP75 · 3D',ui('Метод / состояние')]);self.check3d_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch);self.check3d_table.setSelectionBehavior(QTableWidget.SelectRows);c3.addWidget(self.check3d_table)
        self.check3d_pager=PageRows(self.check3d_table,c3,key=result_key,cells=lambda r:self.result_cells(r,'CHECK 3D'))
        self.check3d_button=button(ui('Открыть объёмный CHECK'),lambda:self.open_saved_mask(self.check3d_table,getattr(self,'check3d_rows',[])),c3);self.tabs.addTab(check3d_page,ui('CHECK · сборка 3D'))
        project_page=QWidget();pv=QVBoxLayout(project_page);self.application_table=QTableWidget(0,5);self.application_table.setHorizontalHeaderLabels([ui('Проект / n'),ui('Сцена'),ui('Канал'),ui('Состояние'),ui('Объекты 3D')]);self.application_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch);self.application_table.setSelectionBehavior(QTableWidget.SelectRows);pv.addWidget(self.application_table)
        self.application_pager=PageRows(self.application_table,pv,key=result_key,cells=lambda r:self.result_cells(r,'APPLICATION'))
        self.project_mask_button=button(ui('Открыть готовый объём XY / XZ / YZ'),lambda:self.open_saved_mask(self.application_table,getattr(self,'application_rows',[])),pv);self.tabs.addTab(project_page,ui('Проект · все сцены'))
        self.macro_view=QTextBrowser();self.tabs.addTab(self.macro_view,ui('CHECK · сводка по n'))
        self.history=QTextBrowser();self.tabs.addTab(self.history,ui('Исходные веса и TRAIN'))
        report_page=QWidget();report_layout=QVBoxLayout(report_page)
        self.report_view=QTextBrowser();report_layout.addWidget(self.report_view,1)
        self.full_report_button=button(ui('Открыть полный сохранённый HTML'),self.open_full_report,report_layout)
        self.full_report_button.setEnabled(False);self.tabs.addTab(report_page,ui('Отчёт'))
        self.selection_detail=QLabel();self.selection_detail.setWordWrap(True);self.selection_detail.setTextFormat(Qt.PlainText);self.selection_detail.setTextInteractionFlags(Qt.TextSelectableByMouse);layout.addWidget(self.selection_detail)
        self.result_tables=[self.check_table,self.check3d_table,self.application_table]
        self.result_pagers=[self.check_pager,self.check3d_pager,self.application_pager]
        for pager in self.result_pagers:pager.changed=self.selection_info
        self._history_pin=None
        from .ui_language import application_language
        application_language().language_changed.connect(self.selection_info)
        for table in [self.progress_table,*self.result_tables]:readonly_table(table)
        for table in self.result_tables:
            table.itemSelectionChanged.connect(self.selection_info);table.currentCellChanged.connect(self.selection_info)
        self.tabs.currentChanged.connect(self.selection_info)
        self._check_stamp=None;self._report_stamp=None;self._check3d_stamp=None;self._application_stamp=None;self.coverage_values={}
        for control in (self.pause,self.resume,self.cancel,self.report_button,self.export_button,self.new_button,self.check_scope_button,self.evaluation_button,self.apply_button,self.receive_pause,self.backup_button):control.setEnabled(False)
        self.timer=QTimer(self);self.timer.timeout.connect(self.refresh);self.timer.start(1000);self.refresh()

    def work(self,fn,accept=lambda value:None):
        if self.task:return
        self._action_generation+=1
        for control in (self.pause,self.resume,self.cancel,self.new_button,self.check_scope_button,self.evaluation_button,self.apply_button,self.receive_pause):control.setEnabled(False)
        self.task=Task(fn,self);task=self.task;task.done.connect(accept);task.failed.connect(lambda e:QMessageBox.warning(self,'COMPASS',diagnostic(e)))
        task.finished.connect(lambda:self.finish(task));task.start()

    def finish(self,task):
        if self.task is task:self.task=None
        task.deleteLater();self.refresh()

    def operation_busy(self):
        return bool(self.task and self.task.isRunning() or any(getattr(d,'task',None) and d.task.isRunning() for d in self.views))

    def busy(self):return bool(self.metadata_task or self.operation_busy())

    def control(self,intent):
        if not self.snapshot or not self.snapshot['flags'].get('origin.json'):return
        def run():
            operation=read_json(self.root/'active-operation.json').get('operation','TRAIN') if (self.root/'active-operation.json').exists() else 'TRAIN'
            if operation=='APPLY':
                from .learning_apply import control
                return control(self.root,intent)
            return R.control(self.root,intent)
        self.status.setText(ui('Ожидается подтверждение ')+(ui('паузы') if intent=='PAUSE' else ui('отмены'))+ui('. Полное состояние будет сохранено.'))
        self.work(run)

    def resume_run(self):
        extra=self.extra.value()*3600
        requested_python=self.runtime_python.text().strip() or self.python
        def run():
            active=read_json(self.root/'active-operation.json') if (self.root/'active-operation.json').exists() else dict(operation='TRAIN')
            operation=active['operation']
            state=read_json(self.root/'status.json')['state']
            budget_file=self.root/('application-budget.json' if operation=='APPLY' else 'check-budget.json' if operation=='CHECK' else 'budget.json')
            import time
            expired=budget_file.exists() and read_json(budget_file)['deadline']<=time.time()
            extension=extra if state=='PAUSED_LIMIT' or expired else None
            from .learning_jobs import python_for
            python=sys.executable if active.get('configuration_file') else str(requested_python or python_for(self.root))
            if not active.get('configuration_file'):require(Path(python).is_file(),'LEARNING_ENVIRONMENT',ui('Выберите Python полной совместимой среды для продолжения.'))
            if operation=='APPLY':
                from .learning_apply import control
                control(self.root,'RUN',extend_seconds=extension)
            elif operation=='CHECK':
                R.control(self.root,'RUN')
                if extension:
                    from .learning_jobs import extend_check
                    extend_check(self.root,extension)
            else:R.control(self.root,'RUN',extend_seconds=extension)
            if active.get('configuration_file'):
                from .learning_remote import launch
                return launch(self.root,active['configuration_file'],sys.executable,phase=operation)
            if operation!='TRAIN':
                from .learning_jobs import launch
                return launch(self.root,operation,python=python)
            return R.launch(self.root,python)
        self.work(run)

    def choose_runtime(self):
        path=QFileDialog.getOpenFileName(self,ui('Python совместимой среды Cellpose'),self.runtime_python.text())[0]
        if path:self.runtime_python.setText(path)

    def missing_source(self,row):
        source=dict(self._source_lookup.get(row.get('source_id'),{}),**row)
        n=source.get('biological_unit_id') or source.get('project_id','—')
        return [n,source.get('scene_id') or ui('Не готова GT'),NAMES.get(source.get('target'),'—')]

    def result_cells(self,row,kind):
        status=label(row.get('state'))
        if row.get('reason'):status=status+' · '+reason(row['reason'])
        variant=row.get('variant') or '—'
        if variant.startswith('MODEL:'):variant=variant[:18]
        if not row.get('unit_file'):
            return self.missing_source(row)+([variant,'—','—',status] if kind!='APPLICATION' else [status,'—'])
        values=[row.get('biological_unit_id',row.get('project_id','—')),row['scene_id'],NAMES.get(row['target'],row['target'])]
        from .learning_results import metric_value
        if kind=='APPLICATION':return values+[status,row.get('object_count_core')]
        metrics=row['metrics']
        if kind=='CHECK':
            status=ui('Готов') if row['state']=='COMPLETE' else ui('Маски готовы · метрика не определена')
        else:status=row.get('method',status)
        return values+[variant,metric_value(metrics,'AP50'),metric_value(metrics,'AP75'),status]

    def selection_info(self,*_):
        if not hasattr(self,'result_pagers'):return
        buttons=(self.mask_button,self.check3d_button,self.project_mask_button)
        for pager,button in zip(self.result_pagers,buttons):
            row=pager.record();button.setEnabled(bool(row and row.get('unit_file')))
        tab=self.tabs.currentIndex();self.selection_detail.setVisible(0<=tab<3)
        if not 0<=tab<3:return
        table=self.result_tables[tab];index=table.currentRow()
        if index<0:self.selection_detail.setText(ui('Выберите строку: здесь появятся полные сведения и причина ожидания.'));return
        from .qt_text import source_text
        values=[source_text(table.horizontalHeaderItem(i))+': '+source_text(table.item(index,i)) for i in range(table.columnCount()) if table.item(index,i) and table.item(index,i).text()!='—']
        self.selection_detail.setText(join_text(' · ',values)+(ui(' · Маска для этой строки пока недоступна.') if not buttons[tab].isEnabled() else ''))

    def coverage_text(self):
        result=[]
        for label,completed,expected in [('CHECK','completed_rows','expected_rows'),('CHECK 3D','completed_rows','expected_rows'),(ui('Проект'),'completed_units','expected_units')]:
            value=self.coverage_values.get(label)
            if not value:result.append(label+ui(': не запускался'));continue
            missing=len(value.get('missing',[])) if label!='Проект' else value.get('blocked_units',0)
            count=lambda k:str(value[k]) if type(value.get(k)) is int else '—'
            result.append(label+': '+count(completed)+'/'+count(expected)+(ui(' · пропуски: ')+str(missing) if missing else ''))
        return join_text('  |  ', (result))

    def refresh(self):
        if self.close_pending or self.metadata_task or self.task:return
        stamps={'CHECK_HEAD.json':self._check_stamp,'CHECK3D_HEAD.json':self._check3d_stamp,
            'APPLICATION_HEAD.json':self._application_stamp,'report.html':self._report_stamp}
        generation=self._action_generation
        task=Task(lambda:self.metadata_client.request(self.root,run_stamps=stamps),self);self.metadata_task=task
        def accepted(value):
            if self.close_pending or generation!=self._action_generation:return
            self.snapshot=value;self.plan=value['plan']
            if not self.runtime_python.text():self.runtime_python.setText(value['python'])
            self.runtime_widget.setVisible(self.plan['model_engine']=='FULL_CPSAM')
            self.display_metadata(value)
        def failed(error):
            if self.close_pending or generation!=self._action_generation:return
            self.status.setText(ui('Не удалось обновить состояние: ')+diagnostic(error))
            for control in (self.pause,self.resume,self.cancel,self.apply_button,self.new_button,self.check_scope_button):control.setEnabled(False)
        def finished():
            self.metadata_task=None;task.deleteLater()
            if self.close_pending:self.close()
        task.done.connect(accepted);task.failed.connect(failed);task.finished.connect(finished);task.start()

    def display_metadata(self,data):
        try:
            has=lambda name:data['flags'].get(name,False)
            saved=lambda name:data['files'].get(name,{})
            state=saved('status.json');active=data['active']
            if not active and state['state'] in ('RUNNING','PREPARING','WAIT_RECEIVE','PENDING') and has('active-operation.json'):
                state=dict(state,state='INTERRUPTED',reason=ui('Сервис завершился. Продолжение использует последнюю подтверждённую точку и прежние задания.'))
            status=label(state['state'])
            description=('2D · XY' if self.plan['route']=='XY' else ui('3D · ортогональные сечения'))+' · '+label(self.plan['mode'])+' · '+(ui('SYN · аналитическая проверка, без Cellpose') if self.plan['model_engine']=='ANALYTICAL' else ui('полный Cellpose · ')+(ui('реальные данные') if self.plan['data_environment']=='REAL' else 'SYN'))
            self.status.setText(status+' · '+description+'\n'+reason(state.get('reason') or state.get('error')))
            self.progress_table.setRowCount(len(self.plan['targets']));total_done=0;total_updates=0
            collection=saved('model-collection.json') if has('model-collection.json') else {}
            for i,t in enumerate(self.plan['targets']):
                v=data['progress'][t];done=data['received'][t]
                stage=v.get('stage',ui('Ожидается'));values=[NAMES[t],STAGES.get(stage,label(stage)) if isinstance(stage,str) and stage not in ('Ожидается',) else stage,f"{v['epoch']:.2f}" if v.get('epoch') is not None else '—',str(v.get('update',v.get('completed','—')))+' / '+str(v.get('total','—')),ui('Получена') if done else ui('Ожидается')]
                if done:
                    card=data['cards'][t];values[2]=str(card['epochs'])
                if not done and (stage=='NO_INNER_GAIN' or collection.get('outcomes',{}).get(t)=='NO_INNER_GAIN'):values[-1]=ui('Нет прироста по TRAIN · модель не создана')
                if not done and t in collection.get('failures',{}):values[1]=ui('Ошибка обучения');values[-1]=reason(collection['failures'][t]['message'])
                if (stage=='CHECK' or state.get('phase')=='CHECK') and hasattr(self,'check_rows'):
                    selection=saved('check-plan.json');count=sum(r['target']==t for r in self.check_rows);expected=sum(r['target']==t for r in self.coverage_values.get('CHECK',{}).get('roster',[])) if selection['schema'].endswith('/2') else 3*sum(s['target']==t for s in selection['sources'])
                    values[3]=str(count)+' / '+str(expected)
                d=self.plan['dose'][t];values.append(str(d['updates_per_epoch'])+ui(' / эпоха · ')+str(d['biological_units'])+' n')
                st=data['target_states'][t].get('stages',{})
                values.append(join_text(' · ', (name+': '+str(v['update']) for name,v in st.items())) or v.get('checkpoint_sha256','—'))
                for j,x in enumerate(values):self.progress_table.setItem(i,j,QTableWidgetItem(text_value(x)))
                if v.get('total'):total_done+=min(v.get('update',0) or 0,v['total']);total_updates+=v['total']
            received=sum(data['received'].values());self.receive.setRange(0,len(self.plan['targets']));self.receive.setValue(received);self.receive.setFormat(str(received)+' / '+str(len(self.plan['targets']))+ui(' моделей'))
            if has('remote-receive.json'):
                rx=saved('remote-receive.json');self.receive.setFormat(rx.get('text',self.receive.format()))
            self.pause.setEnabled(has('origin.json') and state['state'] in ('RUNNING','PENDING','WAIT_RECEIVE'))
            self.cancel.setEnabled(has('origin.json') and state['state'] not in ('COMPLETE','CANCELLED'))
            self.resume.setEnabled(has('origin.json') and not active and state['state'] in ('PAUSED','PAUSED_LIMIT','PAUSED_DISK','WAIT_RESOURCE','WAIT_CONNECTION','FAILED','PARTIAL','INTERRUPTED'))
            self.resume.setText(ui('Продолжить этот запуск · ещё ')+str(self.extra.value())+ui(' ч') if state['state']=='PAUSED_LIMIT' else ui('Продолжить этот запуск'))
            registered=has('registered-models.json') and bool(saved('registered-models.json'))
            self.new_button.setEnabled(not active and not self.task and registered and has('origin.json'))
            self.check_scope_button.setEnabled(has('model-collection.json') and state['state']!='CANCELLED' and not active and not self.task and registered and has('origin.json'))
            self.report_button.setEnabled(has('report.html'));self.export_button.setEnabled(has('report.json') and not self.task)
            self.evaluation_button.setEnabled(bool(not active and not self.task and registered and has('origin.json') and self.plan['schema'].endswith('/2'))
                                              or has('EVALUATION_HEAD.json'))
            self.apply_button.setEnabled(not active and not self.task and all(data['received'].values()) and has('origin.json'))
            managed='operation_context' in self.plan
            self.backup_button.setEnabled(not managed and not active and not self.task and has('origin.json'))
            if managed:self.backup_button.setToolTip(ui('Полный перенос эксперимента с сохранёнными состояниями пока недоступен. Кнопка «Переносимый ZIP» сохраняет модели, CHECK и отчёт для автономного просмотра.'))
            self.receive_pause.setEnabled(active and has('remote-launch.json'))
            paused=has('receiving-intent.json') and saved('receiving-intent.json')['intent']=='PAUSE'
            self.receive_pause.setText(ui('Продолжить получение') if paused else ui('Пауза получения'))
            source_pin=(data['plan_sha256'],data.get('check_plan_stamp'))
            if source_pin!=getattr(self,'_source_pin',None):
                self._source_lookup={s['id']:s for s in self.plan['sources']}
                self._source_lookup.update({s['id']:s for s in saved('check-plan.json').get('sources',[])})
                self._source_pin=source_pin
            if self._history_pin!=data['plan_sha256']:
                groups={}
                for source in self.plan['sources']:groups.setdefault(source['biological_unit_id'],set()).add(source['scene_id'])
                from .ui_text import escape_text
                text=ui('<h3>TRAIN текущего запуска</h3>')+join_text('', ('<p>'+html.escape(n)+': '+html.escape(', '.join(sorted(ids)))+'</p>' for n,ids in sorted(groups.items())))
                text+=ui('<h3>Исходные веса</h3>')
                for t,choices in self.plan['initializations'].items():
                    for item in choices:
                        text+='<p>'+escape_text(NAMES[t])+': '+html.escape(item['model_id'] or 'BASE')+ui(' · история ')+escape_text(', '.join(item['ancestry']['biological_units']) or ui('нет проектов эксперимента'))+'</p>'
                self.history.setHtml(text+ui('<p>CHECK не используется для подбора. Равный вклад n относится к текущему запуску.</p>'))
                self._history_pin=data['plan_sha256']
            for head,key,pager,attr,stamp_attr in (
                ('CHECK_HEAD.json','CHECK',self.check_pager,'check_rows','_check_stamp'),
                ('CHECK3D_HEAD.json','CHECK 3D',self.check3d_pager,'check3d_rows','_check3d_stamp'),
                ('APPLICATION_HEAD.json','APPLICATION',self.application_pager,'application_rows','_application_stamp')):
                stamp=data['stamps'][head]
                if stamp==getattr(self,stamp_attr):continue
                result=data['results'].get(key,{})
                rows=result.get('rows',[])
                # Sorting is performed by the disposable metadata reader.
                # Legacy test snapshots can still arrive without this projection.
                if not result.get('ui_sorted'):
                    rows=sorted(rows,key=lambda r:(r.get('biological_unit_id',r.get('project_id','')),r['scene_id'],TARGETS.index(r['target']),({'BASE':0,'PARENT':1,'CHILD':2}.get(r.get('variant','CHILD'),3),r.get('variant','CHILD'))))
                setattr(self,attr,rows)
                self.coverage_values['Проект' if key=='APPLICATION' else key]=result
                pager.set([*rows,*result.get('missing',[])])
                setattr(self,stamp_attr,stamp)
            # Saved final-model events have no update denominator. During CHECK
            # or project processing use their own committed unit counts instead.
            phase=state.get('phase')
            if phase=='APPLY' and has('application-plan.json'):
                application=saved('application-plan.json');denominator=len(application['roster'])
                completed=sum(r.get('state')=='COMPLETE' for r in getattr(self,'application_rows',[]));caption=ui('Сцены')
                for i,t in enumerate(self.plan['targets']):
                    expected=sum(r['target']==t for r in application['roster']);count=sum(r.get('state')=='COMPLETE' and r['target']==t for r in getattr(self,'application_rows',[]))
                    self.progress_table.setItem(i,1,QTableWidgetItem(STAGES['APPLICATION']));self.progress_table.setItem(i,3,QTableWidgetItem(text_value(count)+' / '+str(expected)))
                progress=saved('application-progress.json')
                if progress.get('stage')=='CHECK_3D' and not completed:completed=progress.get('completed',0);denominator=progress.get('total',0);caption='CHECK · 3D'
            elif phase!='TRAIN' and self.coverage_values.get('CHECK 3D'):
                value=self.coverage_values['CHECK 3D'];completed=value['completed_rows'];denominator=value['expected_rows'] or value.get('known_expected_rows',0);caption='CHECK · 3D'
                for i,t in enumerate(self.plan['targets']):
                    expected=sum(r['target']==t for r in value['roster']) if 'roster' in value else 3*sum(r['target']==t for r in saved('check-plan.json')['sources']);count=sum(r['target']==t for r in value['rows'])
                    self.progress_table.setItem(i,1,QTableWidgetItem(STAGES['CHECK_3D']));self.progress_table.setItem(i,3,QTableWidgetItem(text_value(count)+' / '+str(expected)))
            elif (phase=='CHECK' or any(p.get('stage')=='CHECK' for p in data['progress'].values())) and has('check-plan.json'):
                check=self.coverage_values.get('CHECK',{});denominator=check.get('expected_rows') or check.get('known_expected_rows') or 3*len(saved('check-plan.json')['sources']);completed=len(getattr(self,'check_rows',[]));caption='CHECK'
                for i,t in enumerate(self.plan['targets']):
                    expected=sum(r['target']==t for r in check.get('roster',[])) if check.get('roster') else 3*sum(s['target']==t for s in saved('check-plan.json')['sources']);count=sum(r['target']==t for r in check.get('rows',[]))
                    self.progress_table.setItem(i,1,QTableWidgetItem(STAGES['CHECK']));self.progress_table.setItem(i,3,QTableWidgetItem(text_value(count)+' / '+str(expected)))
            elif total_updates:
                completed=total_done;denominator=total_updates;caption=ui('Обновления')
            else:
                completed=received+sum(v=='NO_INNER_GAIN' for v in collection.get('outcomes',{}).values());denominator=len(self.plan['targets']);caption=ui('Каналы')
            self.compute.setRange(0,max(1,denominator));self.compute.setValue(min(completed,max(1,denominator)))
            self.compute.setFormat(caption+' · '+str(completed)+' / '+str(denominator)+' · %p%')
            stamp=data['stamps']['report.html']
            if stamp!=self._report_stamp:
                self.report_view.setHtml(data['report_html'] if data['report_html'] is not None else ui('Полный сохранённый отчёт доступен по кнопке ниже.') if has('report.html') else ui('Отчёт появится после сохранения первого результата.'))
                self.full_report_button.setEnabled(has('report.html'));self._report_stamp=stamp
            macro_stamp=(self._check_stamp,self._check3d_stamp)
            if macro_stamp!=getattr(self,'_macro_stamp',None):
                position=self.macro_view.verticalScrollBar().value();self.macro_view.setHtml(self.summary_html());self.macro_view.verticalScrollBar().setValue(position);self._macro_stamp=macro_stamp
            self.coverage.setText(self.coverage_text());self.selection_info()
        except Exception as error:self.status.setText(ui('Не удалось обновить состояние: ')+diagnostic(error))

    def summary_html(self):
        from .learning_report_views import check_html
        return join_text('', ('<h2>'+title+'</h2>'+check_html(value,include_rows=False) for title,value in [(ui('XY / ортогональная'),self.coverage_values.get('CHECK')),(ui('Сборка 3D'),self.coverage_values.get('CHECK 3D'))]))

    def new_from_weights(self):
        def load():
            origin=read_json(self.root/'origin.json')['experiment']
            value=E.read(origin)
            preferred={t:mid for t,mid in read_json(self.root/'registered-models.json').items() if mid in value['models']}
            require(preferred,'LEARNING_PARENT_MISSING',ui('Веса ещё не зарегистрированы. Дождитесь приёма модели.'))
            return origin,value,preferred
        def show(result):
            origin,value,preferred=result
            from .learning_route_ui import TrainingRouteWizard
            dialog=keep_dialog(self.views,TrainingRouteWizard(origin,self,preset='CUMULATIVE',prefill=dict(parents=preferred,targets=list(preferred),route=self.plan['route'],environment=self.plan['data_environment'])))
            owner=self.parentWidget()
            while owner is not None and not hasattr(owner,'open_roster_task'):owner=owner.parentWidget()
            if owner is not None:dialog.annotationRequested.connect(owner.open_roster_task)
            dialog.show()
        self.work(load,show)

    def open_new_monitor(self,root):
        dialog=keep_dialog(self.views,RunDialog(root,self,python=self.python));dialog.show()

    def open_evaluation(self):
        from .learning_evaluation_ui import Dialog
        def load():
            from .learning_workflow import read_check
            origin=read_json(self.root/'origin.json')['experiment'] if (self.root/'origin.json').is_file() else None
            value=E.read(origin) if origin and Path(origin).is_dir() else None
            return origin,value,R.plan(self.root),read_check(self.root)
        def show(out):
            origin,value,plan,selection=out
            dialog=keep_dialog(self.views,Dialog(self.root,origin,self,snapshot=value,prepared=(plan,selection)))
            dialog.started.connect(lambda:self.refresh());dialog.show()
        self.work(load,show)

    def choose_check_scope(self):
        from .learning_workflow import read_check
        if read_check(self.root).get('evaluation'):return self.open_evaluation()
        origin=read_json(self.root/'origin.json')['experiment']
        def show(value):
            dialog=keep_dialog(self.views,CheckScopeDialog(self.root,origin,value,self));dialog.started.connect(lambda:self.refresh());dialog.show()
        self.work(lambda:E.read(origin),show)

    def open_report(self):self.tabs.setCurrentWidget(self.report_view.parentWidget());self.refresh()

    def open_full_report(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        path=self.root/'report.html'
        if self.snapshot and self.snapshot['flags'].get('report.html'):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def toggle_receiving(self):
        from .core import atomic_json
        path=self.root/'receiving-intent.json'
        def run():
            old=read_json(path) if path.exists() else dict(intent='RUN')
            atomic_json(path,dict(intent='RUN' if old['intent']=='PAUSE' else 'PAUSE'))
        self.work(run)

    def apply_projects(self):
        try:
            from .learning_workflow import read_check
            if self.plan['schema'].endswith('/2') and read_check(self.root).get('evaluation'):
                return self.open_evaluation()
            if self.plan['schema'].endswith('/2'):
                from .learning_application_ui import Wizard,Monitor
                experiment=read_json(self.root/'origin.json')['experiment'];registered=read_json(self.root/'registered-models.json')
                dialog=keep_dialog(self.views,Wizard(experiment,self,preferred=registered))
                def opened(root):keep_dialog(self.views,Monitor(root,self)).show()
                dialog.created.connect(opened);dialog.show();return
            from .learning_apply_ui import ApplicationDialog
            dialog=keep_dialog(self.views,ApplicationDialog(self.root,self));dialog.started.connect(lambda _:self.refresh());dialog.show()
        except Exception as error:QMessageBox.warning(self,'COMPASS',diagnostic(error))

    def open_mask(self):
        self.open_saved_mask(self.check_table,getattr(self,'check_rows',[]))

    def open_saved_mask(self,table,available):
        pager=self.result_pagers[self.result_tables.index(table)]
        selected=pager.record()
        if not selected or not selected.get('unit_file'):return
        rows=[r for r in available if r['source_id']==selected['source_id'] and r.get('unit_file')]
        if len(rows)>3:rows=[selected]+[r for r in rows if r!=selected][:2]
        def load():
            from .learning_viewer import load_rows
            return load_rows(self.root,rows)
        def show(result):
            from .learning_viewer import Viewer
            view=keep_dialog(self.views,Viewer(self.root,rows,self,prepared=result));view.show()
        self.work(load,show)

    def export(self):
        path=QFileDialog.getSaveFileName(self,ui('Переносимый результат'),str(self.root.parent/(self.plan['run_id']+'.zip')),'ZIP (*.zip)')[0]
        if path:
            from .learning_results import export
            self.work(lambda:export(self.root,path),lambda value:self.notice.setText(ui('Сохранён переносимый результат: ')+value['file']))

    def backup(self):
        path=QFileDialog.getSaveFileName(self,ui('Эксперимент, происхождение и сохранённые состояния'),str(self.root.parent/(self.plan['run_id']+'-experiment.zip')),'ZIP (*.zip)')[0]
        if path:
            from .learning_bundle import export
            self.work(lambda:export(self.root,path),lambda value:self.status.setText(ui('Переносимый эксперимент сохранён: ')+value['file']))

    def closeEvent(self,event):
        if self.operation_busy():event.ignore();self.status.setText(ui('Дождитесь завершения чтения, отправки или экспорта.'));return
        if self.metadata_task:
            self.close_pending=True;self.timer.stop();self.metadata_client.close();event.ignore();return
        if self.busy():event.ignore();self.status.setText(ui('Дождитесь завершения чтения, отправки или экспорта.'));return
        for view in list(self.views):view.close()
        self.timer.stop();self.metadata_client.close();super().closeEvent(event)

    def reject(self):
        if self.metadata_task:self.close();return
        if self.busy():return
        for view in list(self.views):view.close()
        self.timer.stop();self.metadata_client.close();super().reject()


class CheckScopeDialog(QDialog):
    started=Signal()
    def __init__(self,root,experiment,value,parent=None):
        super().__init__(parent);self.root=Path(root);self.experiment=experiment;self.value=value;self.plan=R.plan(root);self.task=None
        self.setWindowTitle(ui('CHECK · независимый состав проектов'));self.resize(780,650);layout=QVBoxLayout(self);self.language_selector=language_bar(self,layout)
        note=QLabel(ui('Новая редакция CHECK не меняет TRAIN, политику или веса. Недостающая GT остаётся в составе как ожидание. Повторно просмотренные CHECK не считаются впервые слепой оценкой.'));note.setWordWrap(True);layout.addWidget(note)
        self.projects=QListWidget();layout.addWidget(self.projects)
        chosen=read_json(self.root/'check-plan.json')['expected_projects']
        for pid,p in sorted(value['projects'].items(),key=lambda x:x[1]['biological_unit_id']):
            if p['environment']!=self.plan['data_environment']:continue
            count=sum(s['role']=='CHECK' and s['project_id']==pid and s['target'] in self.plan['targets'] and s['reference_ready'] for s in E.latest_sources(value))
            item=QListWidgetItem(p['biological_unit_id']+' · '+p['title']+ui(' · готовых стек/канал: ')+str(count));item.setData(Qt.UserRole,pid);item.setFlags(item.flags()|Qt.ItemIsUserCheckable);item.setCheckState(Qt.Checked if pid in chosen else Qt.Unchecked);self.projects.addItem(item)
        self.info=QLabel(ui('Выбор действует только на CHECK. Для добавления TRAIN используйте новый запуск от весов.'));self.info.setWordWrap(True);layout.addWidget(self.info)
        line=QHBoxLayout();layout.addLayout(line);self.start=button(ui('Сохранить состав и проверить'),self.run,line);self.close_button=button(ui('Закрыть'),self.reject,line)
    def run(self):
        ids=[self.projects.item(i).data(Qt.UserRole) for i in range(self.projects.count()) if self.projects.item(i).checkState()==Qt.Checked]
        if not ids:self.info.setText(ui('Выберите хотя бы один проект.'));return
        self.start.setEnabled(False);self.close_button.setEnabled(False)
        def work():
            from .learning_results import add_check
            from .learning_jobs import launch_check
            add_check(self.root,self.experiment,None,project_ids=ids)
            active=read_json(self.root/'active-operation.json') if (self.root/'active-operation.json').exists() else {}
            launch_check(self.root,remote_configuration=active.get('configuration_file'))
        self.task=Task(work,self);task=self.task;task.done.connect(lambda _:self.started.emit());task.failed.connect(lambda e:self.info.setText(diagnostic(e)));task.finished.connect(lambda:self.finished(task));task.start()
    def finished(self,task):
        self.task=None;task.deleteLater();self.start.setEnabled(True);self.close_button.setEnabled(True)
    def busy(self):return bool(self.task and self.task.isRunning())
    def reject(self):
        if not self.busy():super().reject()
    def closeEvent(self,event):
        if self.busy():event.ignore()
        else:super().closeEvent(event)
