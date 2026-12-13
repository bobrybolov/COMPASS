"""The experiment workspace for sample revisions, model releases and assignment."""

from .learning_gui_support import language_bar,bounded_header
from .ui_text import ui, join_text, diagnostic
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QHeaderView
from .qt_text import text_value, QComboBox, QDialog, QFileDialog, QFormLayout, QInputDialog, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem, QWidget

from . import experiment_manager as E, learning_channel_catalog as O, learning_collections as L
from .adaptive_ui import Task
from .core import TARGETS
from .learning_ui import NAMES, button, keep_dialog
from .remote_contracts import read_json, require

PAGE_SIZE = 100
STATUS = {
    'KNOWN': ui('История весов подтверждена'),
    'REGISTERED_GT': ui('Разметка добавлена'),
    'ALL_PLANES_REVIEWED': ui('Слои проверены'),
    'REFERENCE_Z_WINDOW_CHANGED': ui('Изменилось окно Z'),
    'REFERENCE_GT_CHANGED': ui('Изменилась редакция GT'),
    'WAIT_SAMPLE': ui('Нужно подтвердить выборку'),
    'READY_D04_CHECK': ui('Проверку можно запустить из сохранённого обучения'),
    'WAIT_CHECK_EXECUTION_LINK': ui('Требуется исходный запуск D04 с этими весами'),
    'WAIT_CHECK_INDEPENDENCE': ui('Требуется подтвердить независимость CHECK'),
    'WAIT_SOURCE_REGISTRATION': ui('Готовая разметка ещё не добавлена в каталог'),
    'WAIT_GT': ui('Ожидается разметка'),
    'LOCAL_CHECK_AVAILABLE': ui('Доступна отдельная проверка CHECK'),
    'TRAIN_OVERLAP': ui('Пересекается с TRAIN'),
    'ELIGIBLE': ui('Допустим для независимого CHECK'),
    'ANCESTRY_UNKNOWN': ui('История весов подтверждена частично'),
    'CURRENT_SAMPLE': ui('Закреплённая выборка проекта'),
    'REGISTERED_HISTORY': ui('Исторические записи каталога'),
    'STALE_SAMPLE': ui('Выборка проекта устарела'),
    'FROZEN_SAMPLE': ui('Сохранённая выборка без исходного проекта'),
    'OUTSIDE_DECLARED_ROSTER': ui('Исторический стек вне текущей выборки'),
    'SOURCE_DATA_UNAVAILABLE': ui('Файлы источника недоступны'),
    'TRAIN_CHECK_OVERLAP': ui('Физическое пересечение TRAIN и CHECK'),
    'DUPLICATE_ACQUISITION': ui('Повторная физическая область'),
    'CATALOG_ROSTER_CONFLICT': ui('Неоднозначный состав или редакция'),
    'PROJECT_METADATA_CONFLICT': ui('Недоступна корректная база проекта'),
    'ACQUISITION_UNKNOWN': ui('Native-привязка не подтверждена'),
    'VALID_EMPTY': ui('Проверенная пустая GT'),
    'WAIT_GT_REVIEW': ui('Ожидается проверка GT'),
    'SYNTHETIC': ui('Синтетика'),
    'WAIT_CHANNEL_RELEASE': ui('Ожидается выпуск канала'),
    'WAIT_ACQUISITION_DOMAIN': ui('Требуется подтвердить совместимость съёмки'),
}


def label(code):
    return STATUS.get(code, code)


def combo_values(box, rows, *, keep=True):
    before = box.currentData() if keep else None
    with QSignalBlocker(box):
        box.clear()
        for title, key in rows:
            box.addItem(title, key)
        box.setCurrentIndex(max(0, box.findData(before)))


def table(headers, stretch):
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.setSelectionBehavior(QTableWidget.SelectRows)
    widget.setEditTriggers(QTableWidget.NoEditTriggers)
    h = widget.horizontalHeader()
    bounded_header(widget,stretch)
    widget.verticalHeader().hide()
    return widget


def populate(widget, rows):
    with QSignalBlocker(widget):
        widget.setRowCount(len(rows))
        for i, values in enumerate(rows):
            for j, value in enumerate(values):
                item = QTableWidgetItem(text_value(value))
                item.setToolTip(text_value(value))
                widget.setItem(i, j, item)


def pane(tabs, title):
    widget = QWidget()
    tabs.addTab(widget, title)
    return QVBoxLayout(widget)


class Catalog(QDialog):
    changed = Signal()
    created = Signal(object)

    def __init__(self, root, parent=None, *, remote_provider=None):
        super().__init__(parent)
        self.root = Path(root).resolve()
        self.provider = remote_provider
        self.value = None
        self.task = None
        self.dialogs = []
        self.draft = None
        self.selected_sources = set()
        self.offset = 0
        self.request = None
        self.visible_sources = []
        self.saved_message = None
        self.pending_refresh = False
        self.verified_roster = None
        self.verified_rosters = {}
        self.preferred_project=None;self.preferred_model=None
        self.setWindowTitle(ui('COMPASS · участники и модели'))
        self.resize(1160, 780)
        outer = QVBoxLayout(self);self.language_selector=language_bar(self,outer)
        top = QHBoxLayout()
        outer.addLayout(top)
        self.caption = QLabel()
        top.addWidget(self.caption, 1)
        button(ui('Обновить'), self.refresh, top)
        button(ui('Закрыть'), self.reject, top)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        outer.addWidget(self.status)
        self._members_page(pane(self.tabs, ui('Участники')))
        self._sources_page(pane(self.tabs, ui('Редакции TRAIN/CHECK')))
        self._models_page(pane(self.tabs, ui('Модели и выпуски')))
        self._assignment_page(pane(self.tabs, ui('Назначение проекту')))
        from .learning_route_history_ui import HistoryPanel
        self.history_panel=HistoryPanel(self)
        self.tabs.addTab(self.history_panel,ui('История обучения'))
        self.history_panel.choose.connect(self.choose_history_model)
        self.refresh()

    def _members_page(self, layout):
        row = QHBoxLayout()
        layout.addLayout(row)
        self.projects = QComboBox()
        row.addWidget(self.projects, 1)
        self.import_sources = button(ui('Добавить TRAIN/CHECK…'), lambda: self.import_d03('SOURCES'), row)
        self.from_project = button(ui('Создать штатный черновик…'), self.project_draft, row)
        self.design = QLabel()
        self.design.setWordWrap(True)
        layout.addWidget(self.design)
        self.roster_summary=QLabel()
        self.roster_summary.setWordWrap(True)
        layout.addWidget(self.roster_summary)
        tools=QHBoxLayout();layout.addLayout(tools)
        self.verify_train=button(ui('Проверить файлы TRAIN'),lambda:self.verify_roster('TRAIN'),tools)
        self.verify_check=button(ui('Проверить файлы CHECK'),lambda:self.verify_roster('CHECK'),tools)
        self.verify_train.setObjectName('catalogVerifyTRAIN')
        self.verify_check.setObjectName('catalogVerifyCHECK')
        self.save_roster_button=button(ui('Сохранить снимок состава'),self.save_roster,tools)
        self.save_roster_button.setEnabled(False)
        tools.addStretch(1)
        self.samples = table([ui('Роль'), ui('Стек'), *[NAMES[t] for t in TARGETS]], 1)
        layout.addWidget(self.samples, 1)
        self.projects.currentIndexChanged.connect(self.draw_member)

    def _sources_page(self, layout):
        form = QFormLayout()
        layout.addLayout(form)
        self.series = QComboBox()
        form.addRow(ui('Сохранённый набор'), self.series)
        self.history = QComboBox()
        form.addRow(ui('Редакция для просмотра'), self.history)
        self.name = QLineEdit()
        self.name.setMaxLength(120)
        form.addRow(ui('Название'), self.name)
        row = QHBoxLayout()
        form.addRow(ui('Новый черновик'), row)
        self.role = QComboBox()
        self.env = QComboBox()
        combo_values(self.role, [(r, r) for r in L.ROLES])
        combo_values(self.env, [(ui('Реальные данные'), 'REAL'), (ui('Синтетика'), 'SYNTHETIC')])
        row.addWidget(self.role)
        row.addWidget(self.env)
        button(ui('Новый набор'), self.reset_draft, row)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.search = QLineEdit()
        self.search.setPlaceholderText(ui('Имя проекта, n, стек или идентификатор'))
        row.addWidget(self.search, 1)
        self.filter_target = QComboBox()
        combo_values(self.filter_target, [(ui('Все каналы'), None)]+[(NAMES[t], t) for t in TARGETS])
        row.addWidget(self.filter_target)
        button('←', lambda: self.page(-1), row)
        self.page_label = QLabel('0')
        row.addWidget(self.page_label)
        button('→', lambda: self.page(1), row)
        self.sources = table([ui('В составе'), ui('Проект / n'), ui('Стек'), ui('Канал'), 'Z', ui('GT / физическая связь')], 2)
        layout.addWidget(self.sources, 3)
        self.source_detail = QPlainTextEdit()
        self.source_detail.setReadOnly(True)
        self.source_detail.setMaximumHeight(118)
        layout.addWidget(self.source_detail)
        row = QHBoxLayout()
        layout.addLayout(row)
        button(ui('Отметить найденные'), self.add_matches, row)
        self.save_button = button(ui('Сохранить черновик'), self.save, row)
        self.freeze_button = button(ui('Закрепить редакцию'), self.freeze, row)
        button(ui('Открыть W / GT…'), self.open_source, row)
        self.overlap_button = button(ui('Связать повторные области…'), self.overlap, row)
        self.series.currentIndexChanged.connect(self.open_series)
        self.history.currentIndexChanged.connect(self.draw_sources)
        self.search.textChanged.connect(self.first_page)
        self.filter_target.currentIndexChanged.connect(self.first_page)
        self.role.currentIndexChanged.connect(self.first_page)
        self.env.currentIndexChanged.connect(self.first_page)
        self.sources.itemChanged.connect(self.source_changed)
        self.sources.itemSelectionChanged.connect(self.show_source)

    def _models_page(self, layout):
        row = QHBoxLayout()
        layout.addLayout(row)
        self.import_models = button(ui('Добавить модели…'), lambda: self.import_d03('MODELS'), row)
        self.import_old = button(ui('Добавить карточку AF488 / D11…'), self.import_legacy, row)
        row.addStretch(1)
        form = QFormLayout()
        layout.addLayout(form)
        self.target = QComboBox()
        self.operator_env = QComboBox()
        combo_values(self.target, [(NAMES[t], t) for t in TARGETS])
        combo_values(self.operator_env, [(ui('Реальные данные'), 'REAL'), (ui('Синтетика'), 'SYNTHETIC')])
        row = QHBoxLayout()
        row.addWidget(self.target)
        row.addWidget(self.operator_env)
        form.addRow(ui('Канал и данные'), row)
        self.model = QComboBox()
        form.addRow(ui('Исходные веса'), self.model)
        self.legacy = QComboBox()
        form.addRow(ui('Старый выпуск (при наличии)'), self.legacy)
        self.train_set, self.check_set = QComboBox(), QComboBox()
        form.addRow(ui('Замороженный TRAIN'), self.train_set)
        form.addRow(ui('Замороженный CHECK'), self.check_set)
        self.lineage = QPlainTextEdit()
        self.lineage.setReadOnly(True)
        self.lineage.setMaximumHeight(155)
        layout.addWidget(self.lineage, 1)
        row = QHBoxLayout()
        layout.addLayout(row)
        button(ui('История и файлы…'), self.model_details, row)
        self.route_button = button(ui('Новый маршрут обучения…'),self.open_route,row)
        self.train_button = button(ui('Продолжить обучение…'), self.continue_training, row)
        self.train_button.setToolTip(ui('Использовать прежний маршрут с точной замороженной коллекцией TRAIN.'))
        self.check_button = button(ui('Подготовить CHECK'), self.prepare_check, row)
        self.run_check_button = button(ui('Запустить CHECK'), self.run_check, row)
        self.publish_button = button(ui('Закрепить выпуск канала…'), self.publish, row)
        self.releases = table([ui('Выпуск'), ui('Модель'), ui('Приоритет (0 = выключен)')], 0)
        layout.addWidget(self.releases, 1)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.policy_button = button(ui('Сохранить приоритеты'), self.save_policy, row)
        self.compose_button = button(ui('Закрепить составной выпуск…'), self.compose, row)
        self.composition = QComboBox()
        row.addWidget(self.composition, 1)
        self.composition_note = QLabel()
        self.composition_note.setWordWrap(True)
        layout.addWidget(self.composition_note)
        self.target.currentIndexChanged.connect(self.draw_models)
        self.operator_env.currentIndexChanged.connect(self.draw_models)
        self.legacy.currentIndexChanged.connect(self.select_legacy)
        self.model.currentIndexChanged.connect(self.model_summary)
        self.composition.currentIndexChanged.connect(self.composition_summary)
        self.check_set.currentIndexChanged.connect(self.sync_request)

    def _assignment_page(self, layout):
        row = QHBoxLayout()
        layout.addLayout(row)
        self.recipient = QComboBox()
        row.addWidget(self.recipient, 1)
        button(ui('Проверить применимость'), self.preview_assignments, row)
        self.assign_button = button(ui('Закрепить и открыть применение…'), self.assign, row)
        self.assignments = table([ui('Канал'), ui('Выпуск'), ui('Состояние'), ui('Проверка CHECK'), ui('Почему')], 4)
        layout.addWidget(self.assignments, 1)
        self.recipient.currentIndexChanged.connect(lambda: self.assignments.setRowCount(0))

    def work(self, fn, accept):
        if self.task:
            return
        self.tabs.setEnabled(False)
        self.status.setText(ui('Проверка и чтение данных…'))
        task = self.task = Task(fn, self)
        next_action = []

        def complete():
            self.task = None
            task.deleteLater()
            self.tabs.setEnabled(True)
            if next_action:
                try:
                    accept(next_action[0])
                except Exception as error:
                    self.error(error)
            if self.pending_refresh and not self.task:
                self.pending_refresh = False
                self.refresh()

        task.done.connect(next_action.append)
        task.failed.connect(self.error)
        task.finished.connect(complete)
        task.start()

    def error(self, error):
        self.status.setText(diagnostic(error))

    def refresh(self, *_):
        if self.task:
            self.pending_refresh = True
            return

        def read():
            v = E.read(self.root)
            from .learning_route_history import registered_rows,published_research
            return v, L.proposals(self.root, v), registered_rows(self.root,v)+published_research(self.root)

        self.work(read, self.loaded)

    def loaded(self, result):
        self.value, self.members, history = result
        self.verified_roster=None
        self.verified_rosters.clear()
        self.history_panel.loaded(history)
        items = [(r['project']['biological_unit_id']+' · '+r['project']['title'], r['project']['project_id'])
                 for r in self.members['participants']]
        items.sort(key=lambda item:(item[0].casefold(),item[1]))
        combo_values(self.projects, items)
        if self.preferred_project:
            p=E.canonical(self.value,self.preferred_project)
            if self.projects.findData(p)>=0:self.projects.setCurrentIndex(self.projects.findData(p))
            self.preferred_project=None
        combo_values(self.recipient, [(title, pid) for title, pid in items if not self.value['projects'][pid]['archived']])
        self.caption.setText(self.value['title']+ui(' · редакция ')+str(self.value['revision']))
        self.status.setText(self.saved_message or '')
        self.saved_message = None
        writable = not self.value.get('_portable')
        for action in (self.import_sources, self.import_models, self.import_old, self.save_button,
                       self.freeze_button, self.overlap_button, self.train_button, self.check_button,
                       self.publish_button, self.assign_button, self.policy_button, self.compose_button, self.from_project,self.route_button):
            action.setEnabled(writable)
        self.draw_member()
        self.draw_series()
        self.draw_models()
        if self.preferred_model:
            model=self.preferred_model;self.preferred_model=None;self.choose_history_model(model)

    def saved(self, message):
        self.changed.emit()
        self.saved_message = message
        if self.task:
            self.pending_refresh = True
        else:
            self.refresh()
        self.status.setText(message)

    def focus_project(self,pid):
        if self.value is None:
            self.preferred_project=pid
        else:
            p=E.canonical(self.value,pid)
            index=self.projects.findData(p)
            if index>=0:self.projects.setCurrentIndex(index)
            else:self.status.setText(ui('Текущий проект ещё не подключён к эксперименту.'))
        self.tabs.setCurrentIndex(0)

    def current_member(self):
        return next((m for m in self.members['participants'] if m['project']['project_id']==self.projects.currentData()), None)

    def draw_member(self, *_):
        if not self.value:
            return
        member = self.current_member()
        expected = self.members['expected_n']
        if expected is None:
            expected = sum(c['expected'] for c in self.members['coverage'])
        active = [m['project'] for m in self.members['participants'] if not m['project']['archived']]
        n = sum(p['environment']=='REAL' for p in active)
        syn = len(active)-n
        lines = [ui('Биологических n: {0} из {1}', (n), (expected)) + (ui(' · синтетических проектов: {0}', (syn)) if syn else '')]
        lines.extend(join_text(' / ', (map(str, cell['values'].values())))+ui(' · {0}/{1}', (cell['registered']), (cell['expected']))
                     for cell in self.members['coverage'])
        rows = {}
        if member:
            factors = member['member']['values']
            lines.append(label(member['basis']) + ' · ' + (join_text(', ', (f'{k}={v}' for k,v in factors.items())) or ui('Факторы ещё не заданы')))
            pid=member['project']['project_id']
            checked={role:self.verified_rosters[(pid,role)] for role in L.ROLES
                     if (pid,role) in self.verified_rosters}
            role_rows=[r for r in member['rows'] if r['role'] not in checked]
            for roster in checked.values():
                role_rows.extend(roster['rows'])
            # Save the most recently verified role of this selected project.
            self.verified_roster=next((r for (p,_),r in reversed(self.verified_rosters.items()) if p==pid),None)
            for r in role_rows:
                label_text=r['label']
                if r.get('observation_id')!=member['project']['project_id']:
                    label_text+=' · '+r['observation_id'][:8]
                row=rows.setdefault((r['role'],label_text,r['scene_id'],r.get('observation_id')), {})
                row[r['target']]=join_text(' · ',(label(reason) for reason in r['reasons'])) or (
                    label('VALID_EMPTY') if r.get('reference_state')=='VALID_EMPTY' else
                    ui('Файлы проверены') if r.get('closure')=='VERIFIED' else ui('GT в каталоге'))
        self.design.setText(join_text('\n', (lines)))
        populate(self.samples, [(role, scene, *(by_channel.get(t, '—') for t in TARGETS))
                                for (role, scene, _, _), by_channel in sorted(
                                    rows.items(),key=lambda item:(L.ROLES.index(item[0][0]),*item[0][1:]))])
        totals=[]
        if member:
            for role in L.ROLES:
                expected=member['declared'][role]
                declared=[r for r in role_rows if r['role']==role and r.get('declared')]
                part=role+' · '+ui('стеков {0}, поканальных единиц {1}/{2}',
                    '—' if expected is None else expected,
                    sum(not r['reasons'] and bool(r['source_id']) for r in declared),
                    '—' if expected is None else expected*len(TARGETS))
                if role in checked:
                    part+=' · '+ui('Проверено по SHA: {0}',len(checked[role]['verified_source_ids']))
                totals.append(part)
        else:
            self.verified_roster=None
        self.roster_summary.setText(join_text('  ·  ',totals))
        self.verify_train.setEnabled(bool(member))
        self.verify_check.setEnabled(bool(member))
        self.save_roster_button.setText(ui('Сохранить снимок состава')+(
            ' · '+self.verified_roster['role'] if self.verified_roster else ''))
        self.save_roster_button.setEnabled(bool(member and self.verified_roster and
            self.verified_roster['project_ids']==[member['project']['project_id']] and
            not self.value.get('_portable')))

    def verify_roster(self,role):
        member=self.current_member()
        if not member:return
        from .learning_roster import resolve
        v=self.value;pid=member['project']['project_id']
        def done(roster):
            self.verified_rosters.pop((pid,role),None)
            self.verified_rosters[(pid,role)]=roster
            self.draw_member()
            self.status.setText(ui('Проверка файлов завершена. Обучение не запускалось.'))
        self.work(lambda:resolve(self.root,v,role,project_ids=[pid],verify=True),done)

    def save_roster(self):
        if not self.verified_roster:return
        from .learning_roster import save_snapshot
        roster=self.verified_roster
        self.work(lambda:save_snapshot(self.root,roster),lambda path:self.status.setText(ui('Снимок состава сохранён: ')+str(path)))

    def choose_history_model(self,mid):
        if not self.value or mid not in self.value['models']:return
        model=self.value['models'][mid]
        self.operator_env.setCurrentIndex(self.operator_env.findData(model['data_environment']))
        self.target.setCurrentIndex(self.target.findData(model['target']))
        self.legacy.setCurrentIndex(0)
        self.model.setCurrentIndex(self.model.findData(mid))
        self.tabs.setCurrentIndex(2)
        self.status.setText(ui('Исходные веса выбраны. Обучение не запускалось.')+
            (' · '+label('ANCESTRY_UNKNOWN') if not (self.history_panel.current() or {}).get('ancestry_known') else ''))

    def project_draft(self):
        if not self.value or not self.current_member():
            return
        item = self.current_member()
        choices = [role for role in L.ROLES if item['declared'][role] is not None and
                    item['declared'][role]>0 and
                    len({(r.get('observation_id'),r['scene_id']) for r in item['rows'] if r['role']==role and r.get('declared')})==item['declared'][role]]
        if not choices or item['basis'] == 'STALE_SAMPLE':
            self.status.setText(ui('Сначала закрепите в проекте выборку двух TRAIN и четырёх CHECK.'))
            return
        role, ok = QInputDialog.getItem(self, ui('Штатная выборка'), ui('Роль'), choices, editable=False)
        if not ok:
            return
        self.reset_draft()
        self.role.setCurrentIndex(self.role.findData(role))
        self.env.setCurrentIndex(self.env.findData(item['project']['environment']))
        self.name.setText(item['project']['title']+' · '+role)
        self.selected_sources = {r['source_id'] for r in item['rows'] if r['role']==role and r.get('declared') and not r['reasons'] and r['source_id']}
        self.tabs.setCurrentIndex(1)
        self.draw_sources()

    def import_d03(self, kind):
        from .learning_catalog_ui import CatalogDialog
        pid = self.projects.currentData() if kind == 'SOURCES' else None
        if kind == 'SOURCES' and not pid:
            self.status.setText(ui('Выберите участника.'))
            return
        child = keep_dialog(self.dialogs, CatalogDialog(self.root, kind, self, project_id=pid, snapshot=self.value))
        child.imported.connect(lambda _: self.saved(ui('Готовые записи добавлены.')))
        child.show()

    def draw_series(self):
        namespace = L.index(self.value)
        combo_values(self.series, [(ui('Новый набор'), None)] + sorted(
            (s['draft']['name']+' · '+s['draft']['role']+' · '+label(s['draft']['environment']), key)
            for key,s in namespace['series'].items()))
        if self.draft:
            self.series.setCurrentIndex(max(0, self.series.findData(self.draft['series_id'])))
            self.open_series()
        else:
            self.draw_sources()

    def open_series(self, *_):
        if self.value is None:
            return
        namespace = L.index(self.value)
        selection = namespace['series'].get(self.series.currentData())
        if not selection:
            self.reset_draft()
            return
        self.draft = selection['draft']
        draft = self.draft
        combo_values(self.history, [(ui('Редактируемый черновик'), None)] + [
            (r['id'][:12]+(ui(' · текущая') if r['id']==selection['head'] else ''),r['id'])
            for r in namespace['revisions'].values() if r['series_id']==draft['series_id']], keep=False)
        self.name.setText(draft['name'])
        self.role.setCurrentIndex(self.role.findData(draft['role']))
        self.env.setCurrentIndex(self.env.findData(draft['environment']))
        self.selected_sources = set(draft['source_ids'])
        self.first_page()

    def reset_draft(self):
        self.draft = None
        self.selected_sources.clear()
        with QSignalBlocker(self.series):
            self.series.setCurrentIndex(0)
        combo_values(self.history, [(ui('Редактируемый черновик'), None)], keep=False)
        self.name.clear()
        self.first_page()

    def first_page(self, *_):
        self.offset = 0
        self.draw_sources()

    def page(self, direction):
        self.offset = max(0, self.offset+PAGE_SIZE*direction)
        self.draw_sources()

    def source_ids(self):
        rev = L.index(self.value)['revisions'].get(self.history.currentData())
        rows = [self.value['sources'][sid] for sid in rev['source_ids']] if rev else E.latest_sources(self.value)
        query = self.search.text().strip().casefold()
        target = self.filter_target.currentData()
        return sorted((s for s in rows if s['role']==self.role.currentData() and s['environment']==self.env.currentData()
                       and target in (None,s['target']) and query in (join_text(' ', ([s['biological_unit_id'],s['scene_id'],s['id'],
                            self.value['projects'][s['project_id']]['title']]))).casefold()),
                      key=lambda r:(r['biological_unit_id'],r['scene_id'],TARGETS.index(r['target']),r['id']))

    def draw_sources(self, *_):
        if not self.value:
            return
        rows = self.source_ids()
        self.offset = min(self.offset, max(0,(len(rows)-1)//PAGE_SIZE*PAGE_SIZE))
        self.visible_sources = rows[self.offset:self.offset+PAGE_SIZE]
        rev = L.index(self.value)['revisions'].get(self.history.currentData())
        stored = {r['source_id']:r for r in rev['rows']} if rev else {}
        with QSignalBlocker(self.sources):
            populate(self.sources, [('', self.value['projects'][s['project_id']]['title']+' / '+s['biological_unit_id'],
                        s['scene_id'], NAMES[s['target']], join_text(', ', (map(str,s['geometry']['source_z']))),
                        label(L._review_state(s))) for s in self.visible_sources])
            for i,s in enumerate(self.visible_sources):
                item = self.sources.item(i,0)
                item.setData(Qt.UserRole,s['id'])
                if rev:
                    item.setText('✓')
                else:
                    item.setFlags(item.flags()|Qt.ItemIsUserCheckable)
                    item.setCheckState(Qt.Checked if s['id'] in self.selected_sources else Qt.Unchecked)
                if s['id'] in stored:
                    g = stored[s['id']]
                    self.sources.item(i,5).setText(label(g['review'])+ui(' · связей: {0}', (len(g['overlap_source_ids']))))
        self.source_detail.clear()
        self.page_label.setText(f'{self.offset+1 if rows else 0}–{min(len(rows),self.offset+PAGE_SIZE)} / {len(rows)}')
        self.summary.setText(ui('Отмечено источников: {0}', (len(self.selected_sources))) if not rev else
            ui('Редакция ')+rev['id'][:12]+ui(' · добавлено ')+str(len(rev['diff']['added']))+ui(' · исключено ')
            +str(len(rev['diff']['removed']))+ui(' · заменено ')+str(len(rev['diff']['replaced'])))

    def source_changed(self, item):
        if item.column() != 0 or not item.data(Qt.UserRole):
            return
        sid = item.data(Qt.UserRole)
        if item.checkState() == Qt.Checked:
            self.selected_sources.add(sid)
        else:
            self.selected_sources.discard(sid)
        self.summary.setText(ui('Отмечено источников: {0}', (len(self.selected_sources))))

    def show_source(self):
        i = self.sources.currentRow()
        if not 0 <= i < len(self.visible_sources):
            return
        source = self.visible_sources[i]
        rev = L.index(self.value)['revisions'].get(self.history.currentData())
        entry = next((r for r in rev['rows'] if r['source_id']==source['id']), None) if rev else None
        lines = ['ID '+source['id'], 'W/GT '+source['data']['sha256']]
        if entry:
            lines.extend([ui('Исходный Z: {0} · GT Z: {1}', (entry['acquired_z']), (entry['reference_z'])),
                          ui('Предыдущие роли: ')+join_text(', ', (entry['previous_roles'])),
                          'W '+entry['W_array_sha256'], 'GT '+entry['GT_array_sha256'],
                          ui('Опора ')+entry['support_sha256']])
        self.source_detail.setPlainText(join_text('\n', (lines)))

    def add_matches(self):
        if self.history.currentData() is None:
            self.selected_sources.update(s['id'] for s in self.source_ids())
            self.draw_sources()

    def save(self):
        if not self.value or self.history.currentData() or not self.name.text().strip():
            return
        revision = self.value['revision']
        key = (self.name.text(), self.role.currentData(), self.env.currentData())
        found = {s['id'] for s in E.latest_sources(self.value) if s['role']==key[1] and s['environment']==key[2]}
        ids = sorted(self.selected_sources & found)
        if len(ids) != len(self.selected_sources):
            self.status.setText(ui('В выборе есть заменённые или несовместимые источники. Создайте актуальный черновик.'))
            return
        def done(draft):
            self.draft = draft
            self.saved(ui('Черновик сохранён.'))
        self.work(lambda: L.save_draft(self.root, *key, ids, expected_revision=revision), done)

    def freeze(self):
        if not self.draft or self.history.currentData():
            self.status.setText(ui('Сохраните черновик и откройте его.'))
            return
        draft, revision = self.draft, self.value['revision']
        if self.selected_sources != set(draft['source_ids']) or self.name.text().strip() != draft['name']:
            self.status.setText(ui('Сначала сохраните изменения черновика.'))
            return
        self.work(lambda: L.freeze(self.root, draft, expected_revision=revision),
                  lambda result: self.saved(ui('Закреплена редакция ')+result['id'][:12]))

    def open_source(self):
        from .learning_catalog_ui import RecordDialog
        i = self.sources.currentRow()
        if 0 <= i < len(self.visible_sources):
            keep_dialog(self.dialogs, RecordDialog(self.root,self.visible_sources[i],self)).show()

    def overlap(self):
        from .learning_collections import register_overlap
        info, ok = QInputDialog.getText(self, ui('Подтвердить общий физический участок'), ui('Основание связи отмеченных источников'))
        if not ok or not info.strip():
            return
        file = QFileDialog.getOpenFileName(self,ui('Доказательство перекрытия'))[0]
        if file:
            ids, revision = sorted(self.selected_sources), self.value['revision']
            self.work(lambda: register_overlap(self.root,ids,explanation=info,evidence=file,confirmed=True,expected_revision=revision),
                      lambda _: self.saved(ui('Связь физических областей закреплена.')))

    def draw_models(self, *_):
        if self.value is None:
            return
        target, env = self.target.currentData(), self.operator_env.currentData()
        combo_values(self.model, [(ui('Выберите модель'),None)]+sorted(
            (m['route']+' · '+m['weights']['sha256'][:12]+' · '+join_text(', ', (m['trained_biological_units'])),mid)
            for mid,m in self.value['models'].items() if m['target']==target and m['data_environment']==env))
        combo_values(self.legacy, [(ui('Самостоятельный выпуск'), None)]+sorted(
            (r['title']+' · '+key[:12],key) for key,r in self.value['common_sets'].items()
            if target in r['models'] and self.value['models'][r['models'][target]]['data_environment']==env))
        for role, widget in [('TRAIN', self.train_set), ('CHECK',self.check_set)]:
            combo_values(widget, [(ui('Выберите ')+role, None)]+sorted(
                (r['name']+' · '+r['id'][:12],key) for key,r in L.index(self.value)['revisions'].items()
                if r['environment']==env and r['role']==role and any(s['target']==target for s in r['rows'])))
        data = O.index(self.value)
        head = data['policy'].get(env+'/'+target)
        priorities = data['policy_history'][head]['priorities'] if head else {}
        self.release_rows = sorted((row for row in data['releases'].values() if row['target']==target and row['environment']==env),
                                   key=lambda r:(priorities.get(r['id'],1001),r['title'],r['id']))
        populate(self.releases, [(r['title']+' · '+r['id'][:12], r['weights']['sha256'][:12], '') for r in self.release_rows])
        for i,r in enumerate(self.release_rows):
            spin = QSpinBox()
            spin.setRange(0,1000)
            spin.setValue(priorities.get(r['id'],0))
            self.releases.setCellWidget(i,2,spin)
        combo_values(self.composition, [(ui('Составные выпуски'), None)]+sorted(
            (r['title']+' · '+r['id'][:12],key) for key,r in data['compositions'].items() if r['environment']==env))
        self.composition_summary()
        self.select_legacy()

    def composition_summary(self, *_):
        if self.value is not None:
            row = O.index(self.value)['compositions'].get(self.composition.currentData())
            self.composition_note.setText(join_text(' · ', (NAMES[t]+' '+(rid[:12] if rid else ui('ожидается выпуск'))
                        for t,rid in row['channels'].items())) if row else '')

    def select_legacy(self, *_):
        key = self.legacy.currentData()
        if key:
            self.model.setCurrentIndex(self.model.findData(self.value['common_sets'][key]['models'][self.target.currentData()]))
        self.model.setEnabled(not key)
        self.model_summary()

    def model_summary(self, *_):
        if not self.value:
            return
        mid = self.model.currentData()
        if not mid:
            self.lineage.setPlainText(ui('Выберите поканальную модель или старый выпуск.'))
        else:
            m = self.value['models'][mid]
            parents = E.lineage(self.value,mid)
            self.lineage.setPlainText('SHA256 '+m['weights']['sha256']+ui('\nФайл ')+str(self.root/m['weights']['file'])
                +'\n'+(ui('История TRAIN подтверждена') if E.exposures(self.value,mid)['history_known'] else label('ANCESTRY_UNKNOWN'))
                +ui('\nРодители ')+join_text(', ', (r['weights']['sha256'][:12] for r in parents[1:]))
                +ui('\nПроекты TRAIN ')+join_text(', ', (E.exposures(self.value,mid)['biological_units'])))
        self.sync_request()

    def model_details(self):
        from .learning_catalog_history import describe
        mid, v = self.model.currentData(), self.value
        if not mid:
            return
        def show(info):
            lines = [label(info['history_state'])]
            for item in info['ancestry']:
                lines += ['\n'+NAMES[item['target']]+' · '+item['route']+' · '+item['weights']['sha256'],
                          'BASE '+str(item['base_sha256']), ui('Инициализация ')+str(item['initialization_sha256']),
                          ui('Рецепт ')+str(item['training_recipe']), ui('Среда ')+str(item['runtime']),
                          'TRAIN '+join_text(', ', (self.value['sources'][sid]['biological_unit_id']+'/'+self.value['sources'][sid]['scene_id']
                                             for sid in item['TRAIN'])),
                          ui('Дочерние модели ')+join_text(', ', (item['children']))]
                lines.extend('CHECK '+str(r['generation'])+ui(' · источников ')+str(len(r['source_ids'])) for r in item['check_generations'])
            self.lineage.setPlainText(join_text('\n', (lines)))
            self.status.setText(ui('Файлы весов и карточек проверены по SHA256.'))
        self.work(lambda: describe(self.root,v,mid),show)

    def import_legacy(self):
        path = QFileDialog.getOpenFileName(self, ui('Исходная карточка AF488 / D11'), filter='JSON (*.json)')[0]
        if path:
            revision = self.value['revision']
            self.work(lambda: O.import_legacy(self.root,read_json(path),expected_revision=revision),
                      lambda key: self.saved(ui('Исходная карточка добавлена · ')+key[:12]))

    def publish(self):
        mid = self.model.currentData()
        if not mid:
            self.status.setText(ui('Выберите поканальную модель.'))
            return
        v, legacy, target = self.value, self.legacy.currentData(), self.target.currentData()
        model = v['models'][mid]
        path = None
        if not legacy and model['route']=='XY' and model['data_environment']=='REAL':
            path = QFileDialog.getOpenFileName(self,ui('Замороженный профиль сборки Z'),filter='JSON (*.json)')[0]
            if not path:
                return
        title, ok = QInputDialog.getText(self,ui('Новый поканальный выпуск'),ui('Название'),text=NAMES[target]+' · '+model['weights']['sha256'][:8])
        if not ok or not title.strip():
            return
        def publish():
            assembly = None
            if path:
                from .learning_assembly import from_selected_set, SCHEMA
                assembly = read_json(path)
                if assembly.get('schema') != SCHEMA:
                    assembly = from_selected_set(self.root,path,[pid for pid,p in v['projects'].items()
                        if p['environment']==model['data_environment'] and not p['archived']],targets=[target])
            return O.publish(self.root,mid,title=title,assembly=assembly,legacy_id=legacy,target=target,expected_revision=v['revision'])
        self.work(publish, lambda r: self.saved(ui('Закреплён выпуск ')+r['id'][:12]+ui(' · установите приоритет для автоматического назначения.')))

    def save_policy(self):
        priorities = {r['id']: self.releases.cellWidget(i,2).value() for i,r in enumerate(self.release_rows)
                      if self.releases.cellWidget(i,2).value()}
        env,target,revision = self.operator_env.currentData(),self.target.currentData(),self.value['revision']
        self.work(lambda: O.publish_policy(self.root,env,target,priorities,expected_revision=revision),
                  lambda p: self.saved(ui('Политика сохранена · ')+p['id'][:12]))

    def compose(self):
        data = O.index(self.value)
        env, revision = self.operator_env.currentData(), self.value['revision']
        ids = {}
        for t in TARGETS:
            head = data['policy'].get(env+'/'+t)
            ranks = data['policy_history'][head]['priorities'] if head else {}
            winners = [rid for rid,rank in ranks.items() if rank == min(ranks.values())]
            if len(winners)==1:
                ids[t] = winners[0]
        if not ids:
            self.status.setText(ui('Сохраните однозначный приоритет хотя бы для одного канала.'))
            return
        title, ok = QInputDialog.getText(self,ui('Составной выпуск'),ui('Название'))
        if ok and title.strip():
            self.work(lambda: O.compose(self.root,title,env,ids,expected_revision=revision),
                      lambda r: self.saved(ui('Составной выпуск сохранён · ')+r['id'][:12]))

    def open_route(self):
        if not self.value or self.value.get('_portable') or self.task:return
        from .learning_route_ui import TrainingRouteWizard
        mid=self.model.currentData();target=self.target.currentData();env=self.operator_env.currentData()
        model=self.value['models'].get(mid)
        prefill=dict(targets=[target],environment=env)
        if model:prefill.update(parents={target:mid},route=model['route'])
        d=keep_dialog(self.dialogs,TrainingRouteWizard(self.root,self,preset='CUMULATIVE' if model else 'JOINT_BASE',prefill=prefill))
        owner=self.parentWidget()
        while owner is not None and not hasattr(owner,'open_roster_task'):owner=owner.parentWidget()
        if owner is not None:d.annotationRequested.connect(owner.open_roster_task)
        d.frozen.connect(lambda _:self.refresh())
        d.show()

    def continue_training(self):
        from .learning_catalog_history import training_selection
        from .learning_ui import Wizard
        revision = self.train_set.currentData()
        if not revision:
            self.status.setText(ui('Выберите замороженный TRAIN.'))
            return
        targets = [self.target.currentData()]
        target = targets[0]
        mid, v = self.model.currentData(), self.value
        preferred = {target: mid} if mid else {}
        check = self.check_set.currentData()

        def prepare():
            result = training_selection(self.root,v,revision,check_id=check,preferred=preferred,targets=targets)
            result['revisions'] = dict(TRAIN=revision, **({'CHECK': check} if check else {}))
            p = v['projects'][v['sources'][result['TRAIN'][0]]['project_id']]
            ctx = E.project_context(p['directory']) if (Path(p['directory'])/'project.sqlite3').is_file() else {}
            return result, ctx

        def show(prepared):
            selection, ctx = prepared
            dialog = keep_dialog(self.dialogs,Wizard(self.root,selection['TRAIN'],self,preferred=preferred,
                python=ctx.get('python') or None,base=ctx.get('checkpoint'),remote_provider=self.provider,
                snapshot=v,catalog_selection=selection))
            dialog.created.connect(self.created.emit)
            dialog.show()
            self.status.setText(ui('Точный состав TRAIN/CHECK передан в мастер обучения.'))
        self.work(prepare,show)

    def sync_request(self, *_):
        if self.value is None:
            return
        rows = O.index(self.value)['check_requests']
        matches = [r for r in rows.values() if r['model_id']==self.model.currentData()
                   and r['check_revision']==self.check_set.currentData()]
        self.request = matches[-1] if matches else None
        self.run_check_button.setEnabled(bool(self.request and self.request['state']=='READY_D04_CHECK'
                                               and not self.value.get('_portable')))

    def prepare_check(self):
        mid, check = self.model.currentData(), self.check_set.currentData()
        if not mid or not check:
            self.status.setText(ui('Выберите модель и замороженный CHECK.'))
            return
        i = self.releases.currentRow()
        release_id = self.release_rows[i]['id'] if 0 <= i < len(self.release_rows) and self.release_rows[i]['model_id']==mid else None
        revision = self.value['revision']
        def done(row):
            self.saved(label(row['state']))
            self.lineage.setPlainText(join_text('\n', (r['scene_id']+' · '+label(r['state']) for r in row['rows'])))
        self.work(lambda: O.prepare_check(self.root,mid,check,release_id=release_id,expected_revision=revision),done)

    def run_check(self):
        if not self.request:
            return
        request_id = self.request['id']
        def launch():
            from .learning_jobs import launch_check
            path = O.bind_check(self.root,request_id)
            configuration = read_json(path/'remote-launch.json')['configuration_file'] if (path/'remote-launch.json').exists() else None
            launch_check(path,remote_configuration=configuration)
            return path
        self.work(launch, self.created.emit)

    def preview_assignments(self):
        v, pid = self.value, self.recipient.currentData()
        if pid:
            self.work(lambda: {t:O.selection(self.root,v,pid,t) for t in TARGETS}, self.show_assignments)

    def show_assignments(self, proposals):
        populate(self.assignments, [(NAMES[t],p.get('release',{}).get('title','—'),
                  ui('Готово к применению') if p['state']=='TECHNICAL_READY' else label(p['state']),
                  label(p['check']['state']) if p.get('check') else '—',p['reason'])
                  for t,p in proposals.items()])
        self.status.setText(ui('Допуск к применению и научная проверка CHECK учитываются отдельно.'))

    def assign(self):
        v, pid = self.value, self.recipient.currentData()
        if not pid:
            return
        def prepare():
            assigned, proposals = O.assign(self.root,pid,TARGETS,expected_revision=v['revision'])
            return assigned, proposals, E.read(self.root)

        def open_wizard(result):
            from .learning_application_ui import Wizard
            assigned, proposals, fresh = result
            self.show_assignments(proposals)
            if not assigned:
                return
            compatible = {}
            for target in assigned:
                release = proposals[target]['release']
                compatible.setdefault((release['route'],release['model_engine']),[]).append(target)
            groups = list(compatible.values())
            if len(groups)>1:
                names = [join_text(', ', (NAMES[t] for t in group)) for group in groups]
                name, ok = QInputDialog.getItem(self,ui('Применение'), ui('Каналы с общим маршрутом и движком'),names,editable=False)
                if not ok:
                    return
                targets = groups[names.index(name)]
            else:
                targets = groups[0]
            keys = [assigned[t]['key'] for t in targets]
            preferred = {t:proposals[t]['release']['model_id'] for t in targets}
            dialog = keep_dialog(self.dialogs,Wizard(self.root,self,snapshot=fresh,preferred=preferred,project_ids=[pid],
                                                      remote_provider=self.provider,assignment_keys=keys))
            dialog.created.connect(self.created.emit)
            dialog.show()
            self.value = fresh
            self.changed.emit()
        self.work(prepare,open_wizard)

    def busy(self):
        return bool(self.task or any(getattr(d,'busy',lambda:False)() or getattr(d,'task',None) or getattr(d,'preview_task',None)
                                     for d in self.dialogs))

    def reject(self):
        if not self.busy():
            super().reject()

    def closeEvent(self,event):
        if self.busy():
            event.ignore()
        else:
            super().closeEvent(event)
