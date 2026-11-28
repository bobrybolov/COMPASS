"""Experiment → Fluorescence → Acquisition."""

from .ui_text import ui, join_text, diagnostic
from collections import defaultdict
from pathlib import Path
from threading import Event

from PySide6.QtCore import QPointF, Qt, Signal, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QHBoxLayout, QHeaderView, QSplitter, QVBoxLayout
from .qt_text import display, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QLabel, QLineEdit, QPlainTextEdit, QProgressBar, QPushButton, QTabWidget, QTableWidget, QTableWidgetItem, QWidget

from . import experiment_comparison as C, experiment_manager as E
from . import experiment_raw_inventory as R, experiment_raw_metadata as M, experiment_raw_backfill as B
from .experiment_raw_repeats import intersect
from .adaptive_ui import Task
from .analysis_contracts import TARGETS, require

NAMES = dict(zip(TARGETS, ('AF488 · TH','AF647 · NeuN','DAPI')))
PAGE = 100
LABELS = {
    'OBSERVED':ui('Наблюдается'), 'VALID_ZERO':ui('Измеренный ноль'),
    'UNKNOWN':ui('Неизвестно'), 'RECORDED':ui('Подтверждено источником'),
    'RESOLVED_WITH_EVIDENCE':ui('Разрешено с доказательством'),
    'CONFLICT':ui('Расхождение'), 'NOT_APPLICABLE':ui('Неприменимо'),
    'DETECTOR_LIMIT_UNKNOWN':ui('Эффективный предел детектора неизвестен'),
    'THRESHOLD_DISTRIBUTION_UNAVAILABLE':ui('Нужны отсчёты у заданного предела'),
    'SECTION_ID_UNKNOWN':ui('Срез не идентифицирован'),
    'STAGE_FRAME_OR_POSE_UNKNOWN':ui('Требуется общая физическая система отсчёта'),
    'ELIGIBLE_VOLUME_UNKNOWN':ui('Не определена опора'),
    'RAW_VOLUME_UNKNOWN':ui('Нет измеренного объёма RAW'),
    'ZERO_ELIGIBLE_VOLUME':ui('Пустая опора'),
    'ORIGINAL_CZI_UNAVAILABLE':ui('Исходный CZI недоступен'),
    'RAW_SOURCE_SHA':ui('Контрольная сумма CZI отличается'),
    'RAW_BACKFILL_GEOMETRY':ui('Не совпал канал, селектор или сетка CZI'),
    'RAW_NATIVE_LOCATION':ui('Не найдены исходные байты CZI'),
    'WAIT_RECTANGULAR_CORE':ui('Нужна точная прямоугольная опора CORE'),
    'MOSAIC_GEOMETRY_UNVERIFIED':ui('Геометрия мозаики требует доказательства'),
    'CHANNEL_SEMANTICS_UNVERIFIED':ui('Канал требует сверки'),
    'SEARCH_INCOMPLETE':ui('Охват поиска неполный'),
    'NO_CANDIDATES':ui('Кандидатов по проверенным входам нет'),
    'CANDIDATES_FOUND':ui('Есть кандидаты на повторную съёмку'),
    'CZI_POSITION_GRID_UNVERIFIED':ui('Положение по Z не подтверждено'),
    'OPTICAL_SECTION_UNKNOWN':ui('Оптическое сечение неизвестно'),
    'OPTICAL_SECTION_MISMATCH':ui('Оптические сечения различаются'),
    'COMPATIBLE':ui('Согласованные оптические сечения'),
    'REGISTERED':ui('Регистрация проверена'),
    'COMMITTED_ANALYSIS':ui('Сохранённые измерения Analysis'),
    'NATIVE_CZI_READ':ui('Измерено по исходному CZI'),
}
SETTING_NAMES = {
    'instrument':ui('ID прибора'),'detector':ui('Детектор'),'acquisition_mode':ui('Способ съёмки'),'detector_mode':ui('Режим детектора'),
    'gain':ui('Усиление'),'offset':ui('Смещение'),'filter':ui('Фильтр'),'saturation_limit':ui('Предел насыщения'),'objective':ui('Объектив'),
    'section_id':ui('Срез'),'session_id':ui('Сеанс'),'stain_batch':ui('Партия окраски'),'wavelength':ui('Длина волны лазера'),
    'laser_power':ui('Мощность лазера'),'dwell':ui('Время на пиксель'),'exposure':ui('Экспозиция'),'averaging':ui('Усреднение'),
}


def caption(value):
    return LABELS.get(value,value or '—')


def text(value):
    if value is None:
        return '—'
    if isinstance(value,float):
        if abs(value)>=1000 or value.is_integer():
            return f'{value:,.0f}'.replace(',', ' ')
        return f'{value:.4g}'
    return str(value)


def mode_label(row):
    settings=row['settings']
    transmission=M.normal('laser_transmission',settings['laser_transmission']['value'],'fraction')
    offset=settings['offset']['value']
    pieces=[]
    if transmission is not None:
        pieces.append(text(float(transmission)*100)+' %')
    if offset is not None:
        pieces.append(ui('смещ. ')+text(float(offset)))
    return join_text(' · ', (pieces)) if pieces else row['mode_key'][:9]


def button(label,parent,layout,slot,name=None):
    w=QPushButton(label,parent)
    w.setAutoDefault(False)
    if name:
        w.setObjectName(name)
    layout.addWidget(w)
    w.clicked.connect(slot)
    return w


def table(columns,stretch):
    w=QTableWidget(0,len(columns))
    w.setHorizontalHeaderLabels(columns)
    w.setEditTriggers(QTableWidget.NoEditTriggers)
    w.setSelectionBehavior(QTableWidget.SelectRows)
    w.verticalHeader().hide()
    w.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    w.horizontalHeader().setSectionResizeMode(stretch,QHeaderView.Stretch)
    return w


def populate(widget,records):
    blocked=widget.blockSignals(True)
    widget.setSortingEnabled(False)
    widget.setRowCount(len(records))
    for i,(key,values) in enumerate(records):
        for j,value in enumerate(values):
            cell=QTableWidgetItem(text(value))
            cell.setData(Qt.UserRole,key)
            widget.setItem(i,j,cell)
    widget.blockSignals(blocked)


class Setup(QDialog):
    def __init__(self,parent,members):
        super().__init__(parent)
        self.setWindowTitle(ui('Источники паспортов CZI'))
        self.resize(740,300)
        layout=QVBoxLayout(self)
        form=QFormLayout()
        layout.addLayout(form)
        self.projects={}
        for pid,m in members.items():
            if m.get('archived'):
                continue
            label=m.get('label') or pid
            enabled=QCheckBox(label)
            enabled.setChecked(True)
            holder=QHBoxLayout()
            entry=QLineEdit()
            entry.setPlaceholderText(ui('Снимок Analysis, если нужен архивный состав'))
            holder.addWidget(entry,1)
            button(ui('Снимок…'),self,holder,lambda checked=False,w=entry:self.pick(w,'snapshot'))
            form.addRow(enabled,holder)
            self.projects[pid]=(enabled,entry)
        self.directory=QLineEdit()
        self.directory.setPlaceholderText(ui('Можно использовать зарегистрированные пути'))
        row=QHBoxLayout()
        row.addWidget(self.directory,1)
        button(ui('Папка CZI…'),self,row,lambda:self.pick(self.directory,'directory'))
        form.addRow(ui('Исходные файлы'),row)
        self.journal=QLineEdit()
        row=QHBoxLayout()
        row.addWidget(self.journal,1)
        button(ui('Журнал…'),self,row,lambda:self.pick(self.journal,'journal'))
        form.addRow(ui('Записи съёмки и окраски'),row)
        self.measure=QCheckBox(ui('Измерить диапазон и насыщение из CZI для прямоугольной опоры'))
        layout.addWidget(self.measure)
        row=QHBoxLayout()
        layout.addLayout(row)
        button(ui('Собрать паспорта'),self,row,self.accept)
        button(ui('Отмена'),self,row,self.reject)

    def pick(self,edit,kind):
        if kind=='journal':
            path,_=QFileDialog.getOpenFileName(self,ui('Журнал съёмки'),filter='JSON (*.json)')
        else:
            path=QFileDialog.getExistingDirectory(self,ui('Численный снимок Analysis') if kind=='snapshot' else ui('Папка исходных CZI'))
        if path:
            edit.setText(path)

    def options(self):
        projects=[pid for pid,(check,_) in self.projects.items() if check.isChecked()]
        return dict(project_ids=projects,archives={pid:entry.text().strip() for pid,(check,entry) in self.projects.items()
                                                   if check.isChecked() and entry.text().strip()},
                    directories=[self.directory.text().strip()] if self.directory.text().strip() else [],
                    journal=self.journal.text().strip(),measure=self.measure.isChecked())


class Footprints(QWidget):
    """Registration preview in stage coordinates with one physical Z overlap selected."""
    def __init__(self,parent=None):
        super().__init__(parent)
        self.polys=[]
        self.plane=None
        self.exclusions=[]
        self.setMinimumHeight(225)

    def draw(self,left,right,common,plane,registration=None):
        if registration:
            dx,dy,_=registration['right_to_left_translation_um']
            right=[[x+dx,y+dy] for x,y in right]
        self.polys=[left,right,common]
        self.plane=plane
        self.exclusions=[]
        if registration and plane:
            z=sum(plane['Z_um'])/2
            for entry in registration['exclusions']:
                x0,y0,z0,x1,y1,z1=entry['XYZ_edges_um']
                if z0<=z<z1 and common:
                    contour=intersect(common,[[x0,y0],[x1,y0],[x1,y1],[x0,y1]])
                    if contour:
                        self.exclusions.append(contour)
        self.update()

    def paintEvent(self,_):
        painter=QPainter(self)
        painter.fillRect(self.rect(),QColor('#f9fafb'))
        painter.setRenderHint(QPainter.Antialiasing)
        points=[p for contour in self.polys for p in contour]
        if not points or not self.plane:
            painter.setPen(QColor('#526275'))
            painter.drawText(self.rect(),Qt.AlignCenter,display(ui('Выберите пару с общей физической глубиной')))
            return
        xmin,xmax=min(x for x,y in points),max(x for x,y in points)
        ymin,ymax=min(y for x,y in points),max(y for x,y in points)
        scale=min((self.width()-50)/max(xmax-xmin,1e-9),(self.height()-80)/max(ymax-ymin,1e-9))
        xpad=(self.width()-(xmax-xmin)*scale)/2
        painter.setPen(QColor('#323d48'))
        lo,hi=self.plane['Z_um']
        painter.drawText(20,22,display(ui('Z {0:.3f}–{1:.3f} мкм · {2} / {3}', (lo), (hi), (self.plane['left_z']), (self.plane['right_z']))))
        for label,colour,x in ((ui('Первый участок'),'#235eab',25),(ui('Повтор'),'#d27d27',180),
                                (ui('Перекрытие'),'#269779',285),(ui('Исключённые зоны'),'#9b274c',410)):
            painter.setPen(QColor(colour))
            painter.drawText(x,42,display(label))
        for polygon,colour in [*zip(self.polys,('#235eab','#d27d27','#269779')),
                                *((p,'#9b274c') for p in self.exclusions)]:
            if polygon:
                pen=QColor(colour)
                painter.setPen(QPen(pen,2))
                fill=QColor(pen)
                fill.setAlpha(70 if colour=='#9b274c' else 44)
                painter.setBrush(fill)
                painter.drawPolygon(QPolygonF([QPointF(xpad+(x-xmin)*scale,55+(ymax-y)*scale) for x,y in polygon]))


class AcquisitionDialog(QDialog):
    changed=Signal()
    progress=Signal(int,int,str)

    def __init__(self,root,parent=None):
        super().__init__(parent)
        self.root=Path(root).resolve()
        self.value=None
        self.refs={}
        self.base=None
        self.state=None
        self._task=None
        self.cancel=None
        self.page=0
        self.rows={}
        self.experiment_members={}
        self.setWindowTitle(ui('COMPASS · флуоресценция'))
        self.resize(1280,790)
        layout=QVBoxLayout(self)
        toolbar=QHBoxLayout()
        layout.addLayout(toolbar)
        self.setup_button=button(ui('Собрать паспорта…'),self,toolbar,self.setup,'rawSetup')
        self.open_button=button(ui('Открыть паспорт…'),self,toolbar,self.open_file,'rawOpen')
        self.journal_button=button(ui('Дополнить по журналу…'),self,toolbar,self.add_journal,'rawJournal')
        self.compare_button=button(ui('Сопоставимость…'),self,toolbar,self.comparability,'rawComparability')
        self.compare_button.setEnabled(False)
        self.comparison_dialog=None
        self.versions=QComboBox()
        self.versions.setObjectName('rawVersions')
        self.versions.setMinimumWidth(270)
        toolbar.addWidget(self.versions,1)
        self.versions.activated.connect(self.open_saved)
        self.save=button(ui('Закрепить редакцию'),self,toolbar,self.publish,'rawPublish')
        self.stop=button(ui('Остановить чтение'),self,toolbar,self.stop_read)
        self.stop.hide()
        self.tabs=QTabWidget()
        layout.addWidget(self.tabs,1)
        self._matrix()
        self._fields()
        self._pairs()
        self.status=QLabel()
        self.status.setWordWrap(True)
        self.status.setObjectName('rawStatus')
        layout.addWidget(self.status)
        self.bar=QProgressBar()
        self.bar.hide()
        layout.addWidget(self.bar)
        self.progress.connect(self._progress)
        self.refresh()

    def comparability(self):
        if not self.value or self._task:
            return
        from .experiment_fluorometry_ui import ComparabilityDialog
        if self.comparison_dialog is not None:
            current=self.comparison_dialog
            if current.inventory['id']==self.value['id'] or current.task:
                current.raise_()
                current.activateWindow()
                return
            current.close()
        dialog=ComparabilityDialog(self.root,self.value,self)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        self.comparison_dialog=dialog
        dialog.destroyed.connect(lambda *_:self._comparison_closed(dialog))
        dialog.show()

    def _comparison_closed(self,dialog):
        if self.comparison_dialog is dialog:
            self.comparison_dialog=None

    def _page(self,title):
        page=QWidget()
        self.tabs.addTab(page,title)
        return QVBoxLayout(page)

    def _matrix(self):
        layout=self._page(ui('Съёмка'))
        self.matrix=table([ui('Животное и факторы'),*NAMES.values()],0)
        self.matrix.setObjectName('rawMatrix')
        self.matrix.cellDoubleClicked.connect(self.open_cell)
        layout.addWidget(self.matrix)
        self.strata=table([ui('Группа / срок'),ui('Канал'),ui('Настройки'),ui('Партия'),ui('n / поля'),ui('Глубина'),ui('V RAW / опора, мкм³'),
                           'fV',ui('Общий диапазон ADU'),ui('Насыщение')],0)
        self.strata.setObjectName('rawStrata')
        self.strata.setSortingEnabled(True)
        layout.addWidget(self.strata,1)
        self.mix=QLabel()
        self.mix.setWordWrap(True)
        layout.addWidget(self.mix)

    def _fields(self):
        layout=self._page(ui('Поля'))
        row=QHBoxLayout()
        layout.addLayout(row)
        self.project=QComboBox()
        self.target=QComboBox()
        self.order=QComboBox()
        for t,n in NAMES.items():
            self.target.addItem(n,t)
        self.target.insertItem(0,ui('Все каналы'),None)
        self.target.setCurrentIndex(0)
        self.order.addItems([ui('Поле'),ui('Режим'),ui('Партия')])
        self.query=QLineEdit()
        self.query.setPlaceholderText(ui('Имя файла, поле или SHA'))
        for w in (self.project,self.target,self.order,self.query):
            row.addWidget(w)
        for w in (self.project,self.target,self.order):
            w.currentIndexChanged.connect(self.reset_page)
        self.query.textChanged.connect(self.reset_page)
        actions=QHBoxLayout()
        layout.addLayout(actions)
        self.backfill_mode=QComboBox()
        self.backfill_mode.setObjectName('rawBackfillMode')
        self.backfill_mode.addItem(ui('Паспорта CZI'),B.PASSPORT)
        self.backfill_mode.addItem(ui('Исходный RAW в CORE'),B.CORE)
        actions.addWidget(self.backfill_mode)
        self.backfill_request=button(ui('Подготовить дозапрос…'),self,actions,self.plan_backfill,'rawBackfillPlan')
        self.backfill_return=button(ui('Принять часть возврата…'),self,actions,self.receive_backfill,'rawBackfillReceive')
        actions.addWidget(QLabel(ui('Дозапрос использует текущий отбор полей.')),1)
        split=QSplitter(Qt.Vertical)
        layout.addWidget(split,1)
        self.fields=table([ui('Поле'),ui('Канал'),ui('Режим'),ui('Партия'),ui('Z / опора'),ui('Охват RAW'),ui('Насыщение'),'SHA CZI'],0)
        self.fields.setObjectName('rawFields')
        self.fields.itemSelectionChanged.connect(self.field_details)
        split.addWidget(self.fields)
        self.detail=QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setObjectName('rawFieldEvidence')
        split.addWidget(self.detail)
        split.setSizes([410,205])
        al=QHBoxLayout()
        layout.addLayout(al)
        button(ui('Предыдущие 100'),self,al,lambda:self.move(-1))
        self.page_label=QLabel()
        al.addWidget(self.page_label,1)
        button(ui('Следующие 100'),self,al,lambda:self.move(1))

    def _pairs(self):
        layout=self._page(ui('Повторные съёмки'))
        self.repeat_note=QLabel()
        self.repeat_note.setObjectName('rawRepeatSummary')
        self.repeat_note.setWordWrap(True)
        layout.addWidget(self.repeat_note)
        row=QHBoxLayout()
        layout.addLayout(row)
        self.pairs=QComboBox()
        self.pairs.setObjectName('rawPairs')
        row.addWidget(self.pairs,3)
        self.planes=QComboBox()
        row.addWidget(self.planes,1)
        self.pairs.currentIndexChanged.connect(self.pick_pair)
        self.planes.currentIndexChanged.connect(self.draw_pair)
        self.register=button(ui('Прочитать регистрацию…'),self,row,self.read_registration,'rawRegister')
        self.overlay=Footprints()
        layout.addWidget(self.overlay,1)
        self.repeat_detail=QLabel()
        self.repeat_detail.setObjectName('rawRepeatDetails')
        self.repeat_detail.setWordWrap(True)
        self.repeat_detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.repeat_detail)

    def _progress(self,done,total,message):
        self.bar.setRange(0,total)
        self.bar.setValue(done)
        self.status.setText(message)

    def work(self,fn,accept,*,cancellable=False):
        if self._task:
            return
        self.cancel=Event()
        task=Task(lambda:fn(self.cancel),self)
        self._task=task
        self.stop.setVisible(cancellable)
        self.bar.setRange(0,0)
        self.bar.show()
        self.status.setText(ui('Читаю источники…'))
        self._actions()
        self.versions.setEnabled(False)

        def succeeded(result):
            try:
                accept(result)
            except Exception as error:
                self.status.setText(diagnostic(error))

        def done():
            self._task=None
            self.cancel=None
            self.stop.hide()
            self.bar.hide()
            self.versions.setEnabled(True)
            self._actions()
        task.done.connect(succeeded)
        task.failed.connect(lambda error:self.status.setText(diagnostic(error)))
        task.finished.connect(done)
        task.finished.connect(task.deleteLater)
        task.start()

    def stop_read(self):
        if self.cancel:
            self.cancel.set()

    def _state(self):
        base=E.read(self.root)
        return base,C.read_registry(self.root,base)

    def refresh(self):
        def read_state(_):
            base,state=self._state()
            refs=state.get(R.SLOT,{})
            ref=max(refs.values(),key=lambda r:r['revision']) if refs else None
            return base,state,R.load(self.root,ref) if ref else None

        def apply(result):
            self.base,self.state,value=result
            self.experiment_members=C.members(self.base,self.state)
            self.update_refs()
            self.show_value(value)
        self.work(read_state,apply)

    def update_refs(self,selected=None):
        self.refs=self.state.get(R.SLOT,{})
        self.versions.blockSignals(True)
        self.versions.clear()
        self.versions.addItem(ui('Редакции паспортов'),None)
        for ref in sorted(self.refs.values(),key=lambda r:r['revision'],reverse=True):
            self.versions.addItem(ui('Редакция {0} · {1}', (ref['revision']), (ref['id'][:12])),ref['id'])
        self.versions.setCurrentIndex(max(0,self.versions.findData(selected)))
        self.versions.blockSignals(False)

    def setup(self):
        if self._task or not self.base:
            return
        dialog=Setup(self,self.experiment_members)
        if not dialog.exec():
            return
        options=dialog.options()
        if not options['project_ids']:
            self.status.setText(ui('Выберите хотя бы одного участника.'))
            return

        def compute(cancel):
            old=self.value
            req=R.request(self.root,archives=options['archives'],project_ids=options['project_ids'],cancel=cancel)
            journal=[M.read_journal(options['journal'])] if options['journal'] else []
            packet=R.scan(req,directories=options['directories'],journals=journal,measure=options['measure'],
                          cancel=cancel,progress=self.progress.emit)
            return R.collect(req,[packet],previous=old if old and old['id'] in self.refs else None)
        self.work(compute,self.show_value,cancellable=True)

    def add_journal(self):
        if not self.value or self._task:
            return
        path,_=QFileDialog.getOpenFileName(self,ui('Журнал съёмки и окраски'),filter='JSON (*.json)')
        if path:
            self.work(lambda cancel:R.supplement(self.value,M.read_journal(path),
                      saved=self.value['id'] in self.refs,cancel=cancel),self.show_value,cancellable=True)

    def plan_backfill(self):
        if self._task or not self.value or self.value['id'] not in self.refs:
            return
        value=self.value
        kind=self.backfill_mode.currentData()
        selection={r['id'] for r in self.filtered_fields()}
        self.work(lambda cancel:B.plan(value,kind,selected=selection,cancel=cancel),
                  lambda result:QTimer.singleShot(0,lambda:self.review_backfill(result)),cancellable=True)

    def review_backfill(self,result):
        request=result['request']
        counts=result['counts']
        summary=(ui('{0} полей × канал к запросу · уже доступны {1} · ждут адреса CZI {2} · ждут прямоугольной опоры {3}',
                     (len(request['rows'])), (counts.get('ALREADY_AVAILABLE', 0)), (counts.get('WAIT_NATIVE_ADDRESS', 0)), (counts.get('WAIT_RECTANGULAR_CORE', 0))))
        self.status.setText(summary)
        if not request['rows']:
            return
        dialog=QDialog(self)
        dialog.setWindowTitle(ui('COMPASS · Дозапрос источников'))
        dialog.resize(680,440)
        layout=QVBoxLayout(dialog)
        size=result['known_czi_bytes']
        unknown=result['unknown_czi_sizes']
        files=ui('Файлов CZI: {0}', (result['unique_czi']))
        if size:
            files+=ui(' · известный объём {0} МиБ', (text(size / 1024 ** 2)))
        if unknown:
            files+=ui(' · размер неизвестен для {0}', (unknown))
        label=QLabel(summary+'\n'+files
                     +(ui('\nПиксели CORE для чтения: {0} МиБ.', (text(result['native_core_bytes'] / 1024 ** 2)))
                       if request['operation']==B.CORE else '')
                     +ui('\nДля сервера нужна отдельная команда.'))
        label.setWordWrap(True)
        layout.addWidget(label)
        preview=table([ui('Животное'),ui('Поле'),ui('Канал'),ui('Исходный CZI')],0)
        preview.setObjectName('rawBackfillPreview')
        layout.addWidget(preview,1)
        populate(preview,[(r['id'],[self.value['members'][s['project_id']]['label'],
                   s['scene_id'],NAMES[s['target']],s['filename']]) for r in request['rows'][:PAGE]
                   for s in (r['source'],)])
        if len(request['rows'])>PAGE:
            layout.addWidget(QLabel(ui('Первые {0} полей из {1}. Запрос включает весь отбор.', (PAGE), (len(request['rows'])))))
        controls=QHBoxLayout()
        layout.addLayout(controls)
        button(ui('Сохранить запрос…'),dialog,controls,dialog.accept,'rawBackfillSave')
        local=button(ui('Выполнить из папки CZI…'),dialog,controls,lambda:dialog.done(2),'rawBackfillLocal')
        local.setEnabled(not (self.root/'PORTABLE.json').exists())
        button(ui('Закрыть'),dialog,controls,dialog.reject)
        action=dialog.exec()
        if action==QDialog.Accepted:
            path,_=QFileDialog.getSaveFileName(self,ui('Сохранить адресный запрос'),f'raw-{request["id"][:8]}.json',
                                                'JSON (*.json)')
            if path:
                self.work(lambda _:B.save(path,request),lambda _:self.status.setText(ui('Запрос сохранён · ')+path))
        elif action==2:
            directory=QFileDialog.getExistingDirectory(self,ui('Выберите локальную папку с исходными CZI'))
            if directory:
                inventory_id=self.value['id']
                def compute(cancel):
                    part=B.scan(request,directories=[directory],cancel=cancel,progress=self.progress.emit)
                    return B.accept_saved(self.root,inventory_id,request,part,cancel=cancel),self._state()
                self.work(compute,self.show_backfill,cancellable=True)

    def receive_backfill(self):
        if self._task or not self.value or self.value['id'] not in self.refs:
            return
        inventory_id=self.value['id']
        request,_=QFileDialog.getOpenFileName(self,ui('Открыть исходный адресный запрос'),filter='JSON (*.json)')
        if not request:
            return
        packet,_=QFileDialog.getOpenFileName(self,ui('Открыть часть возврата RAW'),filter='JSON (*.json)')
        if not packet:
            return

        def verify(cancel):
            result=B.accept_saved(self.root,inventory_id,B.load(request,B.REQUEST),B.load(packet,B.PACKET),cancel=cancel)
            return result,self._state()

        self.work(verify,self.show_backfill,cancellable=True)

    def show_backfill(self,done):
        result,(self.base,self.state)=done
        self.update_refs(result['ref']['id'])
        self.show_value(result['value'])
        waiting=join_text(', ', (f'{caption(reason)} ({count})' for reason,count in sorted(result['waiting'].items())))
        self.status.setText(ui('Принято {0} · уже учтено {1}', (result['accepted']), (result['reused']))
            +(ui(' · ожидают: ')+waiting if waiting else '')+ui(' · вне этой части {0}', (result['outside_packet'])))
        if result['accepted']:
            self.changed.emit()

    def open_file(self):
        if self._task:
            return
        path,_=QFileDialog.getOpenFileName(self,ui('Паспорт CZI'),filter='JSON (*.json)')
        if path:
            def open_value(_):
                value=R.read_inventory(path)
                require(self.base and value['experiment_id']==self.base['experiment_id'],'RAW_INVENTORY_BINDING',
                        ui('Паспорт относится к другому эксперименту.'))
                return value
            self.work(open_value,self.show_value)

    def open_saved(self):
        ref=self.refs.get(self.versions.currentData())
        if ref:
            self.work(lambda _:R.load(self.root,ref),self.show_value)

    def publish(self):
        if self._task or not self.value or not self.base:
            return
        def save(_):
            ref=R.publish(self.root,self.value,expected=C.revisions(self.base,self.state))
            return ref,self._state()

        def accepted(result):
            ref,(self.base,self.state)=result
            self.update_refs(ref['id'])
            self.status.setText(ui('Редакция {0} закреплена · {1}', (ref['revision']), (ref['id'][:12])))
            self.changed.emit()
        self.work(save,accepted)

    def show_value(self,value):
        selected_project=self.project.currentData()
        self.value=value
        self.rows={r['id']:r for r in value['rows']} if value else {}
        rows=defaultdict(list)
        for r in self.rows.values():
            rows[r['project_id'],r['target']].append(r)
        members=value['members'] if value else self.experiment_members
        matrix=[]
        self.project.blockSignals(True)
        self.project.clear()
        self.project.addItem(ui('Все животные'),None)
        for pid,member in sorted(members.items(),key=lambda p:p[1]['label']):
            name=member['label']
            factors=join_text(' · ', (str(x) for x in member.get('values',{}).values() if x is not None))
            self.project.addItem(name,pid)
            details=[]
            for target in TARGETS:
                selected=rows[pid,target]
                if not selected:
                    missing=(value or {}).get('missing_projects',{}).get(pid)
                    details.append(caption(missing) if missing else ui('Ожидаются паспорта'))
                else:
                    modes=len({r['mode_key'] for r in selected if r['source_receipt']})
                    volumes=[r['raw']['V_RAW_um3'] for r in selected if r['raw']['V_RAW_um3'] is not None]
                    details.append(ui('{0} полей · {1} сочетаний настроек\n{2} с RAW · ', (len(selected)), (modes), (len(volumes)))
                                   +(ui('{0} мкм³', (text(sum(volumes)))) if volumes else ui('Объём RAW неизвестен')))
            matrix.append((pid,[name+(' · '+factors if factors else ''),*details]))
        self.project.blockSignals(False)
        index=self.project.findData(selected_project)
        self.project.setCurrentIndex(max(0,index))
        populate(self.matrix,matrix)
        self.matrix.resizeRowsToContents()
        self.matrix.setMaximumHeight(min(275,max(105,self.matrix.horizontalHeader().height()+
                                     sum(self.matrix.rowHeight(i) for i in range(self.matrix.rowCount()))+10)))
        data=(value or {}).get('analysis',{})
        modes={r['mode_key']:r for r in self.rows.values()}
        strata=[]
        for r in data.get('strata',[]):
            factors=join_text(' / ', (map(str,[*r['group'].values(),*r['time'].values()])))
            example=modes.get(r['mode'])
            depth=r['depth_voxels']*r['z_pitch_um'] if r['depth_voxels'] and r['z_pitch_um'] else None
            animals=text(r['biological_n']) if not r['synthetic_units'] else f'{r["synthetic_units"]} SYN'
            sat=r['saturation_fraction']
            saturation=(text(100*sat)+' %' if sat is not None else ui('Неизвестно'))+f' ({r["saturation_rows"]}/{r["fields"]})'
            strata.append((r['mode'],[factors,NAMES[r['target']],mode_label(example) if example else r['mode'][:9],r['stain_batch'],
                f'{animals} / {r["fields"]}',text(depth)+ui(' мкм') if depth is not None else None,
                text(r['V_RAW_um3'])+' / '+text(r['V_eligible_um3']),r['f_V'],
                join_text(' – ', (map(text,r['range']['range_adu']))) if r['range']['range_adu'] else caption(r['range']['state']),
                saturation]))
        populate(self.strata,strata)
        self.strata.setSortingEnabled(True)
        conf=data.get('confounding',[])
        has_unknown=any(r['stain_batch'] is None for r in data.get('strata',[]))
        lines=[ui('{0} · ', (NAMES[c['target']]))+(ui('группы') if c['dimension']=='GROUP' else ui('сроки'))+ui(' имеют раздельные ')
               +(ui('партии окраски') if c['condition']=='STAIN_BATCH' else ui('известные сочетания настроек')) for c in conf]
        if has_unknown:
            lines.append(ui('Неизвестные партии требуют журналов окраски для проверки смешения факторов.'))
        self.mix.setText(join_text('\n', (dict.fromkeys(lines))))
        self.update_refs(value['id'] if value else None)
        self.reset_page()
        self.show_pairs()
        if value:
            verified=sum(r['geometry_verified'] and r['channel_verified'] for r in self.rows.values())
            self.status.setText(ui('Полей × каналов: {0} · адрес и сетка сверены: {1}', (len(self.rows)), (verified)))
        else:
            self.status.setText(ui('Для просмотра заполните паспорта или откройте готовую редакцию.'))
        self._actions()

    def _actions(self):
        self.compare_button.setEnabled(bool(self.value) and not self._task)
        self.setup_button.setEnabled(not self._task and bool(self.base))
        self.open_button.setEnabled(not self._task and bool(self.base))
        self.journal_button.setEnabled(bool(self.value) and not self._task)
        published=bool(self.value and not self._task and self.value['id'] in self.refs)
        self.backfill_request.setEnabled(published)
        self.backfill_return.setEnabled(published and not (self.root/'PORTABLE.json').exists())
        self.save.setEnabled(bool(self.value and not self._task and self.value['id'] not in self.refs
                and not (self.root/'PORTABLE.json').exists()))
        self.register.setEnabled(bool(self.pairs.count()) and not self._task)

    def open_cell(self,i,j):
        pid=self.matrix.item(i,0).data(Qt.UserRole)
        self.project.setCurrentIndex(max(0,self.project.findData(pid)))
        self.target.setCurrentIndex(j)
        self.tabs.setCurrentIndex(1)

    def reset_page(self,*_):
        self.page=0
        self.render_fields()

    def move(self,direction):
        self.page=max(0,self.page+direction)
        self.render_fields()

    def filtered_fields(self):
        pid,t=self.project.currentData(),self.target.currentData()
        request=self.query.text().casefold().strip()
        return [r for r in self.rows.values() if pid in (None,r['project_id']) and t in (None,r['target'])
                  and request in join_text(' ', (str(x or '') for x in (r['filename'],r['scene_id'],r['source_sha256'],
                         r['field_id'],(r['native_header'] or {}).get('name')))).casefold()]

    def render_fields(self):
        selected=self.filtered_fields()
        kind=self.order.currentIndex()
        selected.sort(key=lambda r:((r['mode_key'] if kind==1 else (r['settings']['stain_batch']['value'] or '') if kind==2 else ''),
                                    r['project_id'],r['filename'] or '',
                                    ((r['native'] or {}).get('selectors') or {}).get('S',0),r['scene_id'],r['target']))
        self.page=min(self.page,max(0,(len(selected)-1)//PAGE))
        first=self.page*PAGE
        values=[]
        for r in selected[first:first+PAGE]:
            raw=r['raw']
            title=(r['native_header'] or {}).get('name') or r['scene_id'][:12]
            values.append((r['id'],[(r['filename'] or '')+' · '+title,NAMES[r['target']],mode_label(r),
                r['settings']['stain_batch']['value'],len(r['core_z']) if r['core_z'] else None,
                text(raw['f_V']) if raw['f_V'] is not None else caption(raw['reason']),
                text(raw['detector_saturation_fraction']) if raw['detector_saturation_fraction'] is not None else caption(raw['saturation_reason']),
                (r['source_sha256'] or '—')[:14]]))
        populate(self.fields,values)
        self.page_label.setText(ui('{0}–{1} из {2}', (first + 1 if selected else 0), (min(len(selected), first + PAGE)), (len(selected))))
        if values:
            self.fields.selectRow(0)
        self.field_details()

    def field_details(self):
        selected=self.fields.item(self.fields.currentRow(),0) if self.fields.currentRow()>=0 else None
        if not selected:
            self.detail.clear()
            return
        r=self.rows.get(selected.data(Qt.UserRole))
        if r is None:
            self.detail.clear()
            return
        raw=r['raw']
        lines=[ui('{0} · {1}', (NAMES[r['target']]), (r['filename'] or '—')),
               ui('Животное ')+r['biological_unit_id']+ui(' · поле ')+r['field_id'],
               'CZI SHA256 '+text(r['source_sha256']),
               ui('Адрес съёмки ')+text(r['native_address']),
               ui('Селекторы ')+str((r['native'] or {}).get('selectors'))+ui(' · исходные Z ')+str((r['native'] or {}).get('source_z')),
               ui('Канал CZI ')+text((r['native'] or {}).get('channel_index'))+ui(' · начало ')+text(r['settings']['time_start']['value']),
               ui('Опора Z ')+str(r['core_z'])+' · '+caption(raw['source']),
               ui('Позиции в CZI ')+str((r['native_header'] or {}).get('raw_positions')),
               ui('V RAW / опора: {0} / {1} мкм³ · fV {2}', (text(raw['V_RAW_um3'])), (text(raw['V_eligible_um3'])), (text(raw['f_V']))),
               ui('Диапазон ADU {0} · предел {1} · насыщение {2}', (text(raw['range_adu'])), (text(raw['detector_limit_adu'])), (text(raw['detector_saturation_fraction']))),
               ui('Цифровой максимум · доля ')+text(raw['digital_endpoint_fraction']),
               caption(r['header_reason']) if r['header_reason'] else (ui('Подтверждённый режим') if r['configuration_key'] else ui('Режим описан частично'))]
        if (integral:=R.returned_core_integral(r)) is not None:
            lines.append(ui('Интеграл CORE RAW · ')+text(integral)+ui(' ADU·мкм³'))
        if r.get('backfill'):
            lines.append(ui('Часть возврата · ')+r['backfill']['packet_id'])
        if r['missing']:
            lines.append(ui('Требуются ')+join_text(', ', (SETTING_NAMES.get(k,k) for k in r['missing'])))
        if r['conflicts']:
            lines.append(ui('Расхождения ')+join_text(', ', (SETTING_NAMES.get(k,k) for k in r['conflicts'])))
        lines.append(ui('Ключ настроек ')+r['mode_key'])
        if raw['saturation_reason']:
            lines.append(caption(raw['saturation_reason']))
        for key,cell in r['settings'].items():
            if not cell['evidence']:
                if cell['state']=='NOT_APPLICABLE':
                    lines.append(ui('{0} · {1}', (SETTING_NAMES.get(key, key)), (caption(cell['state']))))
                continue
            lines.append(ui('{0} · {1} {2} · {3}', (SETTING_NAMES.get(key, key)), (text(cell['value'])), (cell['unit'] or ''), (caption(cell['state']))))
            for source in cell['evidence']:
                lines.append(ui('  {0} · {1} {2} · {3} · {4}', (source['authority']), (text(source['value'])), (source['unit'] or ''), (source['path']), (source['source'])))
        self.detail.setPlainText(join_text('\n', (lines)))

    def show_pairs(self):
        self.pairs.blockSignals(True)
        self.pairs.clear()
        result=(self.value or {}).get('repeat_search',{})
        self.pair_index={p['id']:p for p in result.get('pairs',[])}
        self.registrations={r['pair_id']:r for r in (self.value or {}).get('registrations',[])}
        for key,p in self.pair_index.items():
            a,b=(self.rows[p[k]] for k in ('left','right'))
            label=(a['native_header'] or {}).get('name') or a['scene_id'][:9]
            other=(b['native_header'] or {}).get('name') or b['scene_id'][:9]
            self.pairs.addItem(ui('{0} ↔ {1} · {2} · {3}', (label), (other), (NAMES[a['target']]), (key[:10])),key)
        self.pairs.blockSignals(False)
        excluded=result.get('excluded_rows',{})
        self.repeat_note.setText(caption(result.get('state'))+ui(' · проверено ')+str(result.get('searched_rows',0))
                                 +(' · '+join_text(', ', (f'{caption(k)} ({v})' for k,v in excluded.items())) if excluded else ''))
        self.pick_pair()

    def pick_pair(self,*_):
        pid=self.pairs.currentData()
        p=self.pair_index.get(pid)
        reg=self.registrations.get(pid)
        self.planes.blockSignals(True)
        self.planes.clear()
        for z in reg['common_z'] if reg else p['planes'] if p else []:
            self.planes.addItem(ui('{0:.3f} мкм', (sum(z['Z_um']) / 2)),z)
        self.planes.blockSignals(False)
        self.draw_pair()

    def draw_pair(self,*_):
        pid=self.pairs.currentData()
        p=self.pair_index.get(pid)
        reg=self.registrations.get(pid)
        if not p:
            self.overlay.draw([],[],[],None)
            self.repeat_detail.clear()
            return
        a,b=[self.rows[p[k]]['physical']['footprint'] for k in ('left','right')]
        self.overlay.draw(a,b,reg['common_polygon_um'] if reg else p['footprint'],self.planes.currentData(),reg)
        label=ui('Перекрытие {0} мкм³ · {1} · пара {2}', (text(p['V_overlap_um3'])), (caption(p['optical'])), (pid))
        if reg:
            label+=ui('\nОшибка {0} мкм · допустимый объём {1} мкм³ · {2}', (text(reg['max_error_um'])), (text(reg['V_eligible_um3'])), (caption(reg['reason'] or reg['state'])))
        self.repeat_detail.setText(label)

    def read_registration(self):
        if not self.value or self._task:
            return
        path,_=QFileDialog.getOpenFileName(self,ui('Проверка регистрации повторной съёмки'),filter='JSON (*.json)')
        if path:
            self.work(lambda _:R.register_repeat(self.value,path,saved=self.value['id'] in self.refs),self.show_value)

    def busy(self):
        return self._task is not None

    def reject(self):
        if self._task:
            self.stop_read()
        else:
            super().reject()

    def closeEvent(self,event):
        if self._task:
            self.stop_read()
            event.ignore()
        else:
            super().closeEvent(event)
