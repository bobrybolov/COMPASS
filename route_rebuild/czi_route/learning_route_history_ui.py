"""Read-only catalogue views and explicit import of a verified history."""
from pathlib import Path

from PySide6.QtCore import Qt, Signal, QSignalBlocker
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView
from .qt_text import QDialog, QWidget, QComboBox, QLabel, QLineEdit, QPlainTextEdit, QFileDialog, QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem
from .learning_gui_support import language_bar,bounded_header,PageRows,label as route_label,reason
from .learning_training_plot import DosePlot
from .ui_text import ui, join_text, diagnostic
from .adaptive_ui import Task
from .learning_ui import NAMES, button, readonly_table, keep_dialog
from .core import TARGETS
from . import experiment_manager as E, learning_route_history as H


STATES={
    'REGISTERED_NOT_RECHECKED':ui('В каталоге · без повторной сверки'),
    'VERIFIED_MODEL':ui('Проверенные веса'),
    'VERIFIED_REGISTERED_MODEL':ui('Проверенные веса'),
    'VERIFIED_NO_INNER_GAIN':ui('Поиск завершён · нет прироста'),
    'WEIGHTS_MISSING':ui('Веса недоступны'),
    'ARCHIVE_RESULT_NOT_REGISTERED':ui('Сохранённый результат · без модели в каталоге'),
    'EVIDENCE_UNAVAILABLE':ui('Основания недоступны'),
    'RESEARCH_HISTORY':ui('Исследовательская история'),
    'RESEARCH_ARCHIVE_READBACK':ui('Архив исследовательской истории'),
    'RESEARCH_WEIGHT_VERIFIED':ui('Исследовательские веса проверены'),
    'HISTORICAL_3D_NEEDS_SET':ui('Нужен исходный 3D-комплект'),
}


def state_text(code):
    if isinstance(code,str) and code.startswith('SAVED_'):
        return ui('Сохранённый снимок: ')+state_text(code[6:])
    return STATES.get(code,show(code))


def show(value):
    return '—' if value is None else str(value)


def codes(values):
    return join_text(', ', (str(v) for v in values or [])) or '—'


def history_text(row):
    opt=row.get('optimizer') or {}
    availability=show(opt.get('state'))
    if opt.get('available') or opt.get('missing'):
        count=len(opt.get('available', []))
        availability+=f" ({count}/{count+len(opt.get('missing', []))})"
    return join_text('\n', [
        NAMES.get(row.get('target'), '—')+' · '+show(row.get('route'))+' · '+show(row.get('mode')),
        ui('Состояние: ')+state_text(row.get('state'))+' / '+show(row.get('terminal')),
        ui('Вес: ')+show(row.get('weights_sha256')),
        ui('Рецепт: ')+show(row.get('recipe_sha256')),
        ui('Доза: {0} эпох · {1} обновлений', show(row.get('epochs')), show(row.get('updates'))),
        ui('Наблюдаемые обновления поиска: ')+show(row.get('observed_search_updates')),
        ui('TRAIN текущего шага: ')+codes(row.get('current_TRAIN')),
        ui('Животные текущего обучения: ')+codes(row.get('gradient_n')),
        ui('Животные в истории весов: ')+codes(row.get('trained_n')),
        ui('Предшественник: ')+show(row.get('selected_parent')),
        ui('Повторно использованные TRAIN: ')+codes(row.get('replay_TRAIN')),
        ui('История: ')+('KNOWN' if row.get('ancestry_known') else 'ANCESTRY_UNKNOWN'),
        ui('Полный optimizer: ')+availability,
        ui('CHECK для алгоритмического подбора: ')+show(row.get('CHECK_algorithm_selection')),
        ui('Использование CHECK человеком: ')+show(row.get('CHECK_human_use')),
        ui('Причины / ограничения: ')+codes(row.get('reasons')),
        ui('Состояние не означает научный допуск или разрешение продолжить optimizer.') ])


class ArchiveDialog(QDialog):
    changed = Signal()
    def __init__(self, root, parent=None):
        super().__init__(parent)
        self.root = Path(root)
        self.task = None
        self.rows = []
        self.revision = None
        self.pick_buttons=[]
        self.setWindowTitle(ui('COMPASS · проверка архива обучения'))
        self.resize(970, 680)
        layout = QVBoxLayout(self);self.language_selector=language_bar(self,layout)
        label = QLabel(ui('Выберите терминальный отчёт и исходный план. Для F07 доступны cursor.json + job.json либо архив inputs.json. Проект и обучение не изменяются.'))
        label.setWordWrap(True)
        layout.addWidget(label)
        self.report, self.plan, self.pool, self.weights = QLineEdit(), QLineEdit(), QLineEdit(), QLineEdit()
        for title, edit, name, folder in ((ui('Отчёт / cursor'), self.report, 'historyReportPath', False),
            (ui('План / job'), self.plan, 'historyPlanPath', False),
            (ui('Исходный TRAIN pool (необязательно)'), self.pool, 'historyPoolPath', True),
            (ui('Файл весов (если отдельно)'), self.weights, 'historyWeightPath', False)):
            line = QHBoxLayout()
            layout.addLayout(line)
            line.addWidget(QLabel(title))
            edit.setObjectName(name)
            line.addWidget(edit, 1)
            self.pick_buttons.append(button(ui('Выбрать…'), lambda _, e=edit, f=folder: self.pick(e, f), line))
            edit.textChanged.connect(self.invalidate)
        self.feedback = QLabel()
        self.feedback.setWordWrap(True)
        layout.addWidget(self.feedback)
        line = QHBoxLayout();layout.addLayout(line)
        self.inspect_button = button(ui('Проверить архив'), self.inspect, line)
        self.inspect_button.setObjectName('historyArchiveInspect')
        self.points = QComboBox()
        self.points.setObjectName('historyArchivePoints')
        line.addWidget(self.points, 1)
        self.points.currentIndexChanged.connect(self.selected)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        layout.addWidget(self.detail, 1)
        line = QHBoxLayout();layout.addLayout(line)
        self.save_button = button(ui('Сохранить историю'), lambda: self.save(False), line)
        self.adopt_button = button(ui('Добавить проверенные исходные веса'), lambda: self.save(True), line)
        self.save_button.setObjectName('historyArchiveSave')
        self.adopt_button.setObjectName('historyArchiveAdopt')
        line.addStretch()
        self.close_button = button(ui('Закрыть'), self.reject, line)
        self.invalidate()

    def pick(self, edit, folder):
        path = QFileDialog.getExistingDirectory(self, ui('Каталог TRAIN pool')) if folder else QFileDialog.getOpenFileName(
            self, ui('Манифест обучения') if edit is not self.weights else ui('Сохранённые веса'),
            filter='JSON (*.json)' if edit is not self.weights else '')[0]
        if not path:
            return
        edit.setText(path)
        if edit is self.report:
            p = Path(path)
            candidate = p.parent/('job.json' if p.name == 'cursor.json' else 'plan.json')
            if not candidate.is_file() and p.parent.parent.name == 'targets':
                candidate = p.parent.parent.parent/'plan.json'
            if candidate.is_file():
                self.plan.setText(str(candidate))

    def invalidate(self, *_):
        self.rows = []
        with QSignalBlocker(self.points):
            self.points.clear()
        self.revision = None
        self.detail.clear()
        self.feedback.clear()
        self.selected()

    def selected(self, *_):
        i = self.points.currentIndex()
        row = self.rows[i] if 0 <= i < len(self.rows) else None
        self.detail.setPlainText(history_text(row) if row else '')
        writable = not (self.root/'PORTABLE.json').exists()
        eligible = bool(row and self.revision is not None and row.get('experiment_matches', True))
        self.save_button.setEnabled(not self.task and writable and eligible)
        self.adopt_button.setEnabled(not self.task and writable and eligible and bool(row.get('initial_eligible')))

    def work(self, fn, accept):
        if self.task:
            return
        self.feedback.setText(ui('Проверяются контрольные суммы и исходный журнал…'))
        for w in (self.report, self.plan, self.pool, self.weights, self.inspect_button, self.points,
                  self.save_button, self.adopt_button, self.close_button,*self.pick_buttons):
            w.setEnabled(False)
        task = Task(fn, self);self.task = task
        result = []
        task.done.connect(result.append)
        task.failed.connect(lambda e: self.feedback.setText(diagnostic(e)))
        def finished():
            self.task = None
            task.deleteLater()
            for w in (self.report, self.plan, self.pool, self.weights, self.inspect_button, self.points, self.close_button,*self.pick_buttons):
                w.setEnabled(True)
            if result:
                try:
                    accept(result[0])
                except Exception as error:
                    self.feedback.setText(diagnostic(error))
            self.selected()
        task.finished.connect(finished)
        task.start()

    def inspect(self):
        self.invalidate()
        report, plan = self.report.text().strip(), self.plan.text().strip()
        pool = self.pool.text().strip() or None
        weight=self.weights.text().strip() or None
        if not report or (not plan and Path(report).name!='inputs.json'):
            self.feedback.setText(ui('Укажите отчёт и исходный план.'))
            return
        def read():
            value = E.read(self.root)
            if Path(report).name == 'inputs.json':
                rows=H.f07_archive(Path(report).parent)
                return value['revision'],rows,all(r['experiment_id']==value['experiment_id'] for r in rows)
            if Path(report).name == 'cursor.json':
                rows = H.f07_job(plan, report)
                # Do not mutate sealed observations with inferred authority.
                if any(r['experiment_id'] != value['experiment_id'] for r in rows):
                    return value['revision'], rows, False
            else:
                rows = [H.inspect_unit(self.root, report, plan, pool_root=pool,weight_path=weight,value=value)]
            return value['revision'], rows, True
        def loaded(result):
            self.revision, self.rows, own = result
            with QSignalBlocker(self.points):
                self.points.clear()
                for r in self.rows:
                    self.points.addItem(NAMES[r['target']]+' · '+r['terminal']+' · '+show(r.get('updates')))
            own=own and all(r.get('experiment_matches',True) for r in self.rows)
            self.feedback.setText(ui('Проверка завершена. Обучение не запускалось.') if own else ui('Архив другого эксперимента. Только просмотр.'))
            if not own:
                self.revision = None
        self.work(read, loaded)

    def save(self, adopt):
        i = self.points.currentIndex()
        if not 0 <= i < len(self.rows) or self.revision is None:
            return
        item, revision = self.rows[i], self.revision
        def commit():
            result=H.register_observation(self.root,item,expected_revision=revision,adopt_model=adopt)
            return result,E.read(self.root)['revision']
        def saved(outcome):
            result,self.revision=outcome
            self.feedback.setText(ui('История уже сохранена.') if result['idempotent'] else ui('История сохранена. Обучение не запускалось.'))
            self.changed.emit()
        self.work(commit,saved)

    def busy(self):
        return self.task is not None

    def reject(self):
        if not self.busy():super().reject()

    def closeEvent(self, event):
        if self.busy():event.ignore()
        else:super().closeEvent(event)


class HistoryPanel(QWidget):
    """Browsable graph of registered/observed weights; no training handlers."""
    choose = Signal(str)
    def __init__(self, catalog):
        super().__init__(catalog)
        self.catalog = catalog
        self.rows = []
        self.selected_rows = []
        self.verified = None
        layout = QVBoxLayout(self)
        line = QHBoxLayout();layout.addLayout(line)
        self.channel = QComboBox()
        self.channel.addItem(ui('Все каналы'), None)
        for t in TARGETS:self.channel.addItem(NAMES[t], t)
        line.addWidget(self.channel)
        self.mode=QComboBox();self.mode.addItem(ui('Все режимы'),None);line.addWidget(self.mode)
        self.archive = button(ui('Проверить архив обучения…'), self.import_archive, line)
        self.archive.setObjectName('learningHistoryArchive')
        self.verify_button = button(ui('Проверить веса и происхождение'), self.verify, line)
        self.verify_button.setObjectName('learningHistoryVerify')
        self.choose_button = button(ui('Выбрать исходные веса'), self.use, line)
        self.choose_button.setObjectName('learningHistoryChoose')
        self.export_button=button(ui('Экспорт проверочного манифеста…'),self.export,line)
        self.export_button.setObjectName('learningHistoryManifest')
        line.addStretch(1)
        self.caption = QLabel()
        self.caption.setWordWrap(True)
        layout.addWidget(self.caption)
        self.table = QTableWidget(0, 7)
        self.table.setObjectName('learningHistoryTable')
        self.table.setHorizontalHeaderLabels([ui('Канал / маршрут'), ui('Режим'), ui('Текущие n'),
            ui('История n'), ui('Эпохи / обновления'), ui('Результат'), 'SHA256'])
        readonly_table(self.table);self.table.setSelectionBehavior(QTableWidget.SelectRows)
        layout.addWidget(self.table, 3)
        self.pager=PageRows(self.table,layout,key=self.row_identity,cells=self.cells)
        self.plot=DosePlot(self)
        layout.addWidget(self.plot)
        legend=QLabel(ui('Синий — от BASE; бирюзовый — от предшественника; оранжевый — 3D; фиолетовый — F07.'))
        legend.setWordWrap(True);layout.addWidget(legend)
        bottom = QHBoxLayout();layout.addLayout(bottom, 2)
        self.tree = QTreeWidget();self.tree.setHeaderLabels([ui('Граф происхождения')])
        bottom.addWidget(self.tree, 2)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        bottom.addWidget(self.detail, 3)
        self.channel.currentIndexChanged.connect(self.draw)
        self.mode.currentIndexChanged.connect(self.draw)
        self.pager.changed=self.selected
        self.table.itemSelectionChanged.connect(self.selected)

    @staticmethod
    def row_identity(row):
        return row.get('model_id') or row.get('id') or (row.get('plan_sha256'),row.get('target'),row.get('mode'),row.get('weights_sha256'),row.get('updates'))

    @staticmethod
    def cells(r):
        return [NAMES.get(r.get('target'), '—')+' · '+route_label(r.get('route')), route_label(r.get('mode')),
                show(len(r['gradient_n']) if r.get('gradient_n') is not None else None),
                show(len(r['trained_n']) if r.get('trained_n') is not None else None),
                show(r.get('epochs'))+' / '+show(r.get('updates')), state_text(r.get('state')),
                (r.get('weights_sha256') or '—')[:12]]

    def loaded(self, rows):
        self.rows = rows
        self.verified = None
        previous=self.mode.currentData()
        with QSignalBlocker(self.mode):
            self.mode.clear();self.mode.addItem(ui('Все режимы'),None)
            for mode in sorted({r['mode'] for r in rows if r.get('mode')}):self.mode.addItem(route_label(mode),mode)
            self.mode.setCurrentIndex(max(0,self.mode.findData(previous)))
        self.draw()

    def draw(self, *_):
        t=self.channel.currentData();mode=self.mode.currentData()
        self.selected_rows=[r for r in self.rows if (t is None or r.get('target')==t) and (mode is None or r.get('mode')==mode)]
        self.pager.set(self.selected_rows)
        if self.current() is None and self.pager.visible:self.table.selectRow(0)
        self.caption.setText(ui('Записей: {0}. Сохранённый поиск без прироста не создаёт исходные веса.', len(self.selected_rows)))

    def current(self):
        return self.pager.record()

    def selected(self, *_):
        row = self.current()
        mid = row.get('model_id') if row else None
        self.verify_button.setEnabled(bool(mid) and self.catalog.task is None)
        self.export_button.setEnabled(bool(mid) and self.catalog.task is None)
        self.plot.set_rows(self.pager.visible,row)
        self.choose_button.setEnabled(bool(mid and self.verified==mid))
        self.detail.setPlainText(history_text(row) if row else '')
        self.tree.clear()
        if mid and self.catalog.value:
            v=self.catalog.value
            def branch(mid, parent=None, seen=None):
                seen = set() if seen is None else set(seen)
                if mid in seen or mid not in v['models']:
                    return
                seen.add(mid);m=v['models'][mid]
                node=QTreeWidgetItem([NAMES[m['target']]+' · '+mid[:12]+' · '+m['weights']['sha256'][:12]])
                if parent is None:self.tree.addTopLevelItem(node)
                else:parent.addChild(node)
                for ancestor in dict.fromkeys([m.get('parent_model_id'),*m.get('selection_model_ids',[])]):
                    if ancestor:branch(ancestor,node,seen)
                if not m.get('parent_model_id'):node.addChild(QTreeWidgetItem(['BASE']))
            branch(mid)
            self.tree.expandAll()
        elif row:
            self.tree.addTopLevelItem(QTreeWidgetItem([ui('Историческая запись · не исходные веса')]))

    def verify(self):
        row = self.current()
        if not row or not row.get('model_id'):
            return
        mid, v = row['model_id'], self.catalog.value
        self.verified=None
        if row['state']=='VERIFIED_REGISTERED_MODEL':
            row['state']='REGISTERED_NOT_RECHECKED'
        self.draw()
        def check():
            from .learning_catalog_history import describe
            from .learning_catalog_contracts import read_evidence,eligibility
            info=describe(self.catalog.root,v,mid)
            m=v['models'][mid]
            read_evidence(self.catalog.root,m)
            from .remote_contracts import digest,read_json,require
            require(E.read(self.catalog.root)['revision']==v['revision'],'EXPERIMENT_STALE','Состав изменился.')
            opt=dict(state='HISTORY_ONLY' if (row.get('optimizer') or {}).get('events') else 'NOT_RECORDED')
            run=v['runs'].get(m['run_id'])
            if run:
                folder=Path(run['path']);planfile=folder/'plan.json'
                if planfile.is_file() and (folder/'targets'/m['target']).is_dir():
                    plan=read_json(planfile)
                    card=read_json(E.checked(self.catalog.root,m['card']))
                    if digest(plan)==card.get('plan_sha256'):
                        opt=H._optimizer(folder/'targets'/m['target'],digest(plan),[])
            return info,eligibility(self.catalog.root,m),opt
        def done(result):
            info,eligible,opt=result
            if self.current() is not row:return
            self.verified=mid if eligible['fixed_initial'] else None
            item=info['ancestry'][0]
            row.update(ancestry_known=info['history_state']=='KNOWN', replay_TRAIN=item['replay_TRAIN'],
                       gradient_n=item['gradient_n'],trained_n=item['trained_n'],current_TRAIN=item['TRAIN'],
                       state='VERIFIED_REGISTERED_MODEL',optimizer=opt)
            self.draw()
            self.detail.setPlainText(history_text(row)+'\n'+ui('История предшественников: ') +
                codes([a['id'] for a in info['ancestry'][1:]])+'\n'+
                ui('Сохранённые проверки CHECK: ')+str(len(item['check_generations'])))
            self.catalog.status.setText(ui('Файлы весов и карточек проверены по SHA256.'))
        self.catalog.work(check,done)

    def export(self):
        row=self.current()
        if not row or not row.get('model_id') or self.catalog.task:return
        mid=row['model_id'];v=self.catalog.value
        path=QFileDialog.getSaveFileName(self,ui('Проверочный манифест модели'),mid[:12]+'-manifest.json','JSON (*.json)')[0]
        if not path:return
        def collect():
            from .learning_catalog_history import describe
            from .analysis_contracts import sealed,require
            from .core import atomic_json
            info=describe(self.catalog.root,v,mid)
            require(E.read(self.catalog.root)['revision']==v['revision'],'EXPERIMENT_STALE','Состав изменился.')
            evidence=sealed(dict(schema='compass.model-audit-manifest/1',experiment_id=v['experiment_id'],revision=v['revision'],
                history=info,source_bindings={sid:{'data_sha256':v['sources'][sid]['data']['sha256'],
                    'native_identity':v['sources'][sid]['native_identity'],'role':'TRAIN'} for sid in info['TRAIN']},
                arrays_included=False,scientific_qualification=False))
            atomic_json(Path(path),evidence)
        self.catalog.work(collect,lambda _:self.catalog.status.setText(ui('Манифест сохранён. Большие массивы не копировались.')))

    def use(self):
        row=self.current()
        if row and row.get('model_id')==self.verified:self.choose.emit(self.verified)

    def import_archive(self):
        child=keep_dialog(self.catalog.dialogs,ArchiveDialog(self.catalog.root,self.catalog))
        child.changed.connect(lambda:self.catalog.saved(ui('История сохранена. Обучение не запускалось.')))
        child.show()
