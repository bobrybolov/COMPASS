"""Read-only pair preview; the owning annotator commits accepted chains."""

from .ui_text import ui, join_text, diagnostic
from threading import Event

from PySide6.QtCore import Qt, QThread, Signal, QTimer
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QSplitter
from PySide6 import QtWidgets
from .qt_text import QDialog, QLabel, QPushButton, QComboBox, QTreeWidget, QTreeWidgetItem, QTabWidget, QWidget, QCheckBox

from .annotation_z_links import propose, REASONS
from .canvas import AnnotationCanvas
from .core import RouteError


class Planner(QThread):
    ready = Signal(object)
    failed = Signal(object)
    progress = Signal(int, int, str)

    def __init__(self, state, parent):
        super().__init__(parent)
        self.state, self.cancel = state, Event()

    def run(self):
        def boundary():
            if self.cancel.is_set():
                raise RouteError('Z_LINK_CANCELLED', ui('Предпросмотр отменён; разметка не изменена.'))
        try:
            self.ready.emit(propose(self.state, boundary=boundary, progress=self.progress.emit))
        except Exception as error:
            self.failed.emit(error)


class ZLinkDialog(QDialog):
    def __init__(self, owner, state):
        super().__init__(owner)
        self.owner, self.state = owner, state
        self.plan, self.worker, self.closing = None, None, False
        self.groups, self.pairs, self.pair_index = {}, [], 0
        self.resize(1220, 820)
        target = {'488_soma': ui('AF488 · сомы'), '647_soma': ui('AF647 · сомы'), 'DAPI_nucleus': ui('DAPI · ядра')}.get(state['lineage'].get('target'), ui('Канал не определён'))
        self.setWindowTitle(ui('Автосвязь масок по Z · ')+target+ui(' · предпросмотр'))
        layout = QVBoxLayout(self)
        note = QLabel(target+ui('. Только соседние исходные Z. Меняются ID, контуры и поддержка сохраняются. '
                      'Уже заданные связи защищены. Отметьте цепочки после просмотра; спорные пары остаются для ручного решения. '
                      'Геометрическое сходство не доказывает биологическую идентичность.'))
        note.setWordWrap(True)
        layout.addWidget(note)
        row = QHBoxLayout()
        self.scope = QComboBox()
        self.scope.addItem(ui('Весь текущий канал'), None)
        if owner.object_id.value():
            self.scope.addItem(ui('Только выбранный ID ')+str(owner.object_id.value()), owner.object_id.value())
        self.scope.currentIndexChanged.connect(self.filter_scope)
        row.addWidget(self.scope)
        self.view = QComboBox()
        self.view.addItem(ui('V · просмотр'), 'V')
        self.view.addItem(ui('W · рабочее'), 'W')
        self.view.setCurrentIndex(owner.view_combo.currentIndex())
        self.view.currentIndexChanged.connect(self.show_pair)
        row.addWidget(self.view)
        self.masks = QCheckBox(ui('Маски'))
        self.masks.setChecked(True)
        self.masks.toggled.connect(self.show_pair)
        row.addWidget(self.masks)
        for text, value in [(ui('Отметить все'), True), (ui('Снять отметки'), False)]:
            button = QPushButton(text)
            button.clicked.connect(lambda _, checked=value: self.check_all(checked))
            row.addWidget(button)
        layout.addLayout(row)
        split = QSplitter()
        layout.addWidget(split, 1)
        self.tabs = QTabWidget()
        self.tree, self.unresolved = QTreeWidget(), QTreeWidget()
        for tree in (self.tree, self.unresolved):
            tree.setHeaderLabels([ui('Цепочка / пара ID'), ui('Z / основание')])
            tree.setColumnWidth(0, 200)
            tree.setMinimumWidth(300)
            tree.currentItemChanged.connect(self.pick)
        self.tree.itemChanged.connect(self.update_count)
        self.tabs.addTab(self.tree, ui('Готовые цепочки'))
        self.tabs.addTab(self.unresolved, ui('Ручная проверка'))
        self.tabs.currentChanged.connect(self.tab_changed)
        split.addWidget(self.tabs)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        previews = QHBoxLayout()
        right_layout.addLayout(previews, 1)
        self.panes, self.captions = [], []
        for _ in range(2):
            column = QVBoxLayout()
            caption = QLabel(ui('Выберите пару'))
            caption.setWordWrap(True)
            column.addWidget(caption)
            pane = AnnotationCanvas()
            pane.setMinimumSize(240, 240)
            pane.set_tool('pan')
            column.addWidget(pane, 1)
            controls = QHBoxLayout()
            for label, action in [('−', lambda _=False, p=pane: p.zoom_by(1/1.10)),
                                  (ui('Вписать'), pane.fit_image), ('+', lambda _=False, p=pane: p.zoom_by(1.10))]:
                button = QPushButton(label)
                button.clicked.connect(action)
                controls.addWidget(button)
            column.addLayout(controls)
            previews.addLayout(column)
            self.panes.append(pane)
            self.captions.append(caption)
        self.metrics = QLabel('')
        self.metrics.setWordWrap(True)
        right_layout.addWidget(self.metrics)
        row = QHBoxLayout()
        for text, delta in [(ui('← Предыдущая пара'), -1), (ui('Следующая пара →'), 1)]:
            button = QPushButton(text)
            button.clicked.connect(lambda _, d=delta: self.step(d))
            row.addWidget(button)
        right_layout.addLayout(row)
        split.addWidget(right)
        split.setSizes([380, 800])
        self.status = QLabel(ui('Проверяются принятые маски…'))
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        close = QPushButton(ui('Закрыть без применения'))
        close.clicked.connect(self.reject)
        self.apply_button = QPushButton(ui('Применить выбранные цепочки'))
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self.accept)
        row.addWidget(close)
        row.addWidget(self.apply_button)
        layout.addLayout(row)
        for b in self.findChildren(QtWidgets.QPushButton):
            b.setAutoDefault(False)
        QTimer.singleShot(0, self.start)

    def start(self):
        if self.closing or self.worker is not None or self.plan is not None:
            return
        worker = Planner(self.state, self)
        self.worker = worker
        worker.progress.connect(lambda done, total, text: self.status.setText(ui('{0} · {1}/{2}', (text), (done), (total))))
        worker.ready.connect(self.populate)
        worker.failed.connect(lambda e: self.status.setText(diagnostic(e)))
        worker.finished.connect(self.finished_planning)
        worker.start()

    def finished_planning(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        self.update_count()
        if self.closing:
            super().reject()

    def populate(self, plan):
        if self.closing:
            return
        self.plan = plan
        self.tree.blockSignals(True)
        for group in plan['groups']:
            item = QTreeWidgetItem([join_text(', ', (map(str, group['ids'])))+' → '+str(group['destination']),
                                    str(len(group['planes']))+' Z'])
            item.setData(0, Qt.UserRole, group)
            item.setToolTip(0, item.text(0))
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(0, Qt.Checked)
            self.tree.addTopLevelItem(item)
            self.groups[group['key']] = item
            for pair in group['pairs']:
                child = self.pair_item(pair)
                item.addChild(child)
        self.tree.blockSignals(False)
        weak = QTreeWidgetItem([ui('Слабые перекрытия'), ui('Не предлагаются')])
        self.unresolved.addTopLevelItem(weak)
        for pair in plan['unresolved']:
            item = self.pair_item(pair)
            (weak.addChild if pair['reason'] == 'OVERLAP' else self.unresolved.addTopLevelItem)(item)
        if not weak.childCount():
            self.unresolved.takeTopLevelItem(self.unresolved.indexOfTopLevelItem(weak))
        self.filter_scope()
        if not plan['groups'] and self.unresolved.topLevelItemCount():
            self.tabs.setCurrentIndex(1)
            self.tab_changed()
        self.update_count()

    def pair_item(self, pair):
        source = self.plan['input']['source_z']
        item = QTreeWidgetItem([ui('{0} ↔ {1} · Z {2}/{3}', (pair['a']), (pair['b']), (source[pair['z']] + 1), (source[pair['next_z']] + 1)),
                                REASONS.get(pair['reason'], f"IoU {pair['iou']:.3f}")])
        item.setData(0, Qt.UserRole, pair)
        for column in (0, 1):
            item.setToolTip(column, item.text(column))
        return item

    def selected_keys(self):
        return [key for key, item in self.groups.items() if not item.isHidden() and item.checkState(0) == Qt.Checked]

    def filter_scope(self):
        selected = self.scope.currentData()
        for item in self.groups.values():
            item.setHidden(selected is not None and selected not in item.data(0, Qt.UserRole)['ids'])
        visible = [item for item in self.groups.values() if not item.isHidden()]
        self.tree.setCurrentItem(visible[0] if visible else None)
        self.pick(visible[0] if visible else None)
        self.update_count()

    def check_all(self, value):
        for item in self.groups.values():
            if not item.isHidden():
                item.setCheckState(0, Qt.Checked if value else Qt.Unchecked)
        self.update_count()

    def update_count(self):
        keys = set(self.selected_keys())
        count = sum(len(g['mapping']) for g in (self.plan or {}).get('groups', []) if g['key'] in keys)
        self.apply_button.setText(ui('Применить цепочки ({0}) · связать ID ({1})', (len(keys)), (count)))
        self.apply_button.setEnabled(bool(keys) and self.worker is None and not self.closing)
        if self.plan:
            p = self.plan
            self.status.setText(ui('Масок по слоям: {0} · цепочек: {1} · уже связанных пар: {2} · спорных/слабых: {3}. Разрывов исходного Z: {4}. Применение отменяется одним Ctrl+Z. Требуется проверка слоёв; GT не фиксируется.',
                                    (p['mask_instances']), (len(p['groups'])), (p['existing']), (len(p['unresolved'])), (len(p['source_z_gaps']))))

    def tab_changed(self):
        tree = self.tree if self.tabs.currentIndex() == 0 else self.unresolved
        item = tree.currentItem()
        if item is None and tree.topLevelItemCount():
            item = tree.topLevelItem(0)
            if item.data(0, Qt.UserRole) is None and item.childCount():
                item = item.child(0)
            tree.setCurrentItem(item)
        self.pick(item)

    def pick(self, item, *_):
        value = item.data(0, Qt.UserRole) if item is not None else None
        self.pairs = value.get('pairs', []) if value and 'pairs' in value else [value] if value and 'z' in value else []
        self.pair_index = 0
        self.show_pair()

    def step(self, delta):
        if self.pairs:
            self.pair_index = (self.pair_index+delta) % len(self.pairs)
            self.show_pair()

    def show_pair(self, *_):
        if not self.pairs or not self.plan:
            self.metrics.setText(ui('Для выбранного ID нет готовой цепочки. Выберите пару или откройте весь канал.'))
            for pane, caption in zip(self.panes, self.captions):
                pane.clear_plane()
                caption.setText(ui('Нет выбранной пары'))
            return
        pair = self.pairs[self.pair_index]
        images = self.owner.image_arrays[self.view.currentData()]
        interval = (0, 1) if self.view.currentIndex() == 0 else (float(images.min()), float(images.max()))
        for pane, caption, z, ident in zip(self.panes, self.captions,
                                         (pair['z'], pair['next_z']), (pair['a'], pair['b'])):
            pane.show_plane(images[z], self.state['labels'][z], self.state['support'][z],
                            show_masks=self.masks.isChecked(), show_ids=False, selected=ident,
                            interval=interval, mask_alpha=40)
            pane.fit_image()
            caption.setText(ui('Исходный Z {0} · ID {1}', (self.plan['input']['source_z'][z] + 1), (ident)))
        self.metrics.setText(ui('{0} · пара {1}/{2}\nIoU {3:.3f} · перекрытие меньшей маски {4:.3f} · отношение площадей {5:.3f} · расстояние {6:.3f} мкм',
                                 (REASONS.get(pair['reason'], 'Предлагается связь')), (self.pair_index + 1), (len(self.pairs)), (pair['iou']), (pair['containment']), (pair['area_ratio']), (pair['distance_um'])))

    def accept(self):
        if self.worker is None and self.plan is not None and self.selected_keys():
            super().accept()

    def reject(self):
        self.closing = True
        if self.worker is not None:
            self.worker.cancel.set()
            self.status.setText(ui('Завершается проверка; разметка не меняется…'))
            return
        super().reject()

    def closeEvent(self, event):
        if self.worker is not None:
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)
