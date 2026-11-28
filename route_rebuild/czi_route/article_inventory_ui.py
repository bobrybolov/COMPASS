"""Field roster, verified intake and receipt history in the comparison workbench."""
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from .article_inventory import read_catalog
from .core import TARGETS
from .experiment_qt import button, table
from .qt_text import QComboBox, QFileDialog, QLabel, QPlainTextEdit, QTableWidgetItem, QWidget
from .ui_text import join_text, ui


class InventoryPane(QWidget):
    def __init__(self, owner, channel_labels):
        super().__init__(owner)
        self.owner = owner
        self.channel_labels = channel_labels
        self.data = None
        self.bindings = None
        self.catalog = None
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.open_button = button(ui('Открыть опись полей…'), self.choose, bar, 'openArticleRoster')
        self.open_button.setEnabled(False)
        self.accept_button = button(ui('Проверить и привязать'), self.accept_return, bar, 'bindArticleReturn',write=True)
        self.accept_button.setEnabled(False)
        bar.addStretch()
        self.history = QComboBox()
        self.history.setAccessibleName(ui('Редакция результатов'))
        bar.addWidget(self.history)
        self.show_button = button(ui('Открыть результат'),self.open_receipt,bar,'openArticleReceipt')
        self.show_button.setEnabled(False)
        measurements = QHBoxLayout()
        layout.addLayout(measurements)
        self.domains_button = button(ui('Измерения поля и проекта'), self.open_domains,
                                     measurements,'openArticleDomains')
        self.domains_button.setEnabled(False)
        self.photometry_button = button(ui('QC и фотометрия'),self.open_photometry,measurements,'openArticlePhotometry')
        self.photometry_button.setEnabled(False)
        self.profiles_button = button(ui('Сравнить профили'),self.open_profiles,measurements,'openArticleProfiles')
        self.profiles_button.setEnabled(False)
        self.technical_button=button(ui('Технические панели CHECK'),self.open_technical,measurements,'openArticleTechnical')
        self.technical_button.setEnabled(False)
        self.cumulative_button=button(ui('Кумулятивное обучение'),self.open_cumulative,measurements,'openArticleCumulative')
        self.cumulative_button.setEnabled(False)
        self.release_button=button(ui('Выпуск отчётов…'),self.open_release,bar,'openArticleRelease')
        self.history.currentIndexChanged.connect(self.photometry_ready)
        measurements.addStretch()
        note = QLabel(ui('Сверка метаданных. Доступность исходных файлов и допуск измерений проверяются отдельно.'))
        note.setWordWrap(True)
        layout.addWidget(note)
        self.summary = QLabel()
        self.summary.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.grid = table((ui('Образец в описи'), ui('Неделя в описи'), 'CZI', ui('Поля'),
                           'AF488', 'AF647', 'DAPI', ui('Все три канала'), ui('Редакция сводки')))
        self.grid.setObjectName('articleRosterProjects')
        self.grid.verticalHeader().hide()
        layout.addWidget(self.grid)
        self.detail = QPlainTextEdit(readOnly=True)
        self.detail.setObjectName('articleRosterDetails')
        layout.addWidget(self.detail)
        self.grid.currentCellChanged.connect(lambda row, *_:self.details(row))

    def set_bindings(self, bindings):
        if bindings != self.bindings:
            self.clear()
            self.bindings = bindings
        self.open_button.setEnabled(True)
        self.accept_button.setEnabled(self.available())
        self.update_history()

    def clear(self):
        self.catalog = None
        self.accept_button.setEnabled(False)
        self.data = None
        self.grid.setRowCount(0)
        self.summary.clear()
        self.detail.setPlainText('')

    def choose(self):
        if self.owner.task or self.bindings is None:
            return
        filename, _ = QFileDialog.getOpenFileName(self, ui('Открыть опись полей'), '', 'JSON (*.json)')
        if filename:
            self.clear()
            bindings = self.bindings
            def ready(data):
                if self.bindings == bindings:
                    self.catalog = Path(filename)
                    self.present(data)
            self.owner.run(lambda:read_catalog(filename, bindings), ready)

    def present(self, data):
        self.data = data
        self.accept_button.setEnabled(self.available())
        self.summary.setText(ui('Полей: {0} · CZI: {1} · Поканальных записей: {2}\nSHA-256: {3}',
                                data['fields'],data['czi'],data['rows'],data['sha256']))
        rows = []
        for p in data['projects']:
            b = p['binding']
            if b is None:
                state = ui('Снимок не выбран в эксперименте')
            elif b['scenes'] != p['fields']:
                state = ui('Ожидалось полей: {0}', b['scenes'])
            else:
                state = ui('Совпадают ID и число полей')
            coverage = [str(n) if n == p['fields'] else f"{n}/{p['fields']}"
                        for n in (p['coverage'][t] for t in TARGETS)]
            rows.append((p['animal'],p['week'],p['czi'],p['fields'],*coverage,p['complete'],state))
        for b in data['missing']:
            state = ui('Выбранный снимок отсутствует в описи') if b.get('numeric_id') else ui('Сводка не привязана')
            rows.append((b['label'],'—','—','—','—','—','—','—',state))
        self.grid.setRowCount(len(rows))
        for i, values in enumerate(rows):
            for j, value in enumerate(values):
                self.grid.setItem(i,j,QTableWidgetItem(value if isinstance(value,str) else str(value)))
        self.grid.resizeColumnsToContents()
        self.grid.setCurrentCell(0,0)
        self.details(0)
        self.owner.status.setText(ui('Сверка описи завершена.'))

    def details(self, row):
        if self.data is None or row < 0:
            self.detail.setPlainText('')
            return
        projects = self.data['projects']
        if row >= len(projects):
            binding = self.data['missing'][row-len(projects)]
            lines = [ui('UUID проекта: {0}', binding['project_id']), ui('Снимок: {0}', binding.get('numeric_id') or '—')]
        else:
            p = projects[row]
            lines = [ui('Снимок: {0}',p['snapshot'])]
            if p['binding']:
                lines.append(ui('Проект эксперимента: {0} · UUID {1}',
                                p['binding']['label'],p['binding']['project_id']))
            for scene, absent in p['gaps']:
                lines.append(ui('Поле {0}: отсутствуют {1}',scene,
                                ', '.join(self.channel_labels[t] for t in absent)))
            for target, mode, method, model, n in p['variants']:
                lines.append(ui('{0} · {1} · {2} · {3} полей · SHA {4}',self.channel_labels[target],mode,method,n,model))
            for authority, has_file, n in p['supports']:
                source = ui('файл опоры') if has_file else ui('без файла опоры')
                lines.append(ui('{0} · {1} · {2} записей',authority,source,n))
            for registration, n in p['registrations']:
                lines.append(ui('Регистрация: {0} · {1} записей',registration,n))
        self.detail.setPlainText(join_text('\n',lines))

    def available(self):
        return (self.data is not None and self.catalog is not None and not self.data['missing']
                and all(p['binding'] and p['complete'] == p['fields'] == p['binding']['scenes']
                        for p in self.data['projects']) and not (self.owner.root/'PORTABLE.json').exists())

    def update_history(self, selected=None):
        saved = self.owner.state.get('article_supplements', {})
        current = selected or self.history.currentData() or self.owner.state.get('article_supplement_head')
        self.history.clear()
        for key in saved:
            ref = saved[key]
            caption = ui('{0} полей · {1}',ref['fields'],key[:16]) if 'fields' in ref else key[:16]
            self.history.addItem(caption,key)
        index = self.history.findData(current)
        if index >= 0:
            self.history.setCurrentIndex(index)
        self.show_button.setEnabled(bool(saved))
        self.domains_button.setEnabled(bool(saved))
        self.photometry_ready()
        self.history.setEnabled(bool(saved))

    def accept_return(self):
        if self.owner.task or not self.available():
            return
        from . import article_intake as A
        from .experiment_qt import Work
        from PySide6.QtWidgets import QProgressDialog
        from .ui_text import diagnostic
        suggestion = self.catalog.parent
        if suggestion.name == 'catalog':
            suggestion = suggestion.parent
        incoming = QFileDialog.getExistingDirectory(self,ui('Папка полученных результатов'),str(suggestion))
        if not incoming:
            return
        root, preview, cat = self.owner.root, self.data, self.catalog
        selected = {b['project_id']:b['binding_id'] for b in self.bindings}
        expected = self.owner.revisions()
        dialog = QProgressDialog(self)
        dialog.setObjectName('articleReceiveProgress')
        dialog.setWindowTitle(ui('Приём результатов'))
        dialog.setLabelText(ui('Проверяются файлы и редакции проектов…'))
        dialog.setCancelButtonText(ui('Приостановить'))
        dialog.setRange(0,0)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.setMinimumDuration(0)
        def receive(stop, notify):
            ref, value = A.register(root,cat,incoming,preview,selected,expected=expected,boundary=stop,progress=notify)
            return ref,self.receipt_data(ref,value)
        task = Work(receive,self)
        self.owner.task = task
        self.owner.tabs.setEnabled(False)
        self.owner.busy_bar.show()
        self.owner.status.setText(ui('Идёт приём результатов.'))
        dialog.canceled.connect(task.cancel.set)
        def advancing(n,total,text):
            stages = dict(VERIFY=ui('Проверка редакций проектов'),VERIFY_TABLES=ui('Сверка полевых таблиц'),
                          VERIFY_MASKS=ui('Проверка объёмных масок'),VERIFY_CHECK=ui('Сверка материалов CHECK'),
                          ACCEPTED=ui('Результаты закреплены'),INTERRUPTED=ui('Приём приостановлен'))
            dialog.setLabelText(join_text('\n',[ui('Текущий этап: {0}',stages.get(text,text)),
                                               ui('Проверено адресов: {0}/{1}',n,total)]))
        def accepted(value):
            self.owner.state.setdefault('article_supplements',{})[value[0]['id']] = value[0]
            self.update_history(value[0]['id'])
            self.owner.refresh()
            self.display(*value[1])
        result = {}
        task.progress.connect(advancing,Qt.QueuedConnection)
        task.result.connect(lambda v:result.update(value=v),Qt.QueuedConnection)
        task.failed.connect(lambda error:result.update(error=error),Qt.QueuedConnection)
        def finish():
            dialog.close()
            dialog.deleteLater()
            self.owner.done(task)
            if 'value' in result:
                accepted(result['value'])
            else:
                message = diagnostic(result['error']) if 'error' in result else ui('Приём прерван.')
                self.owner.status.setText(message)
                cp = A.status(root)
                if cp.get('last_field'):
                    self.detail.setPlainText(ui('Последнее проверенное поле: {0}', ' / '.join(cp['last_field'])))
        task.finished.connect(finish,Qt.QueuedConnection)
        dialog.show()
        task.start()

    def receipt_data(self, ref, value):
        from .experiment_analysis_binding import article_contribution
        from .article_intake_io import document
        return (value, document(article_contribution(self.owner.root,ref,'derived/extra-fields.json')),
                document(article_contribution(self.owner.root,ref,value['ledger'])))

    def display(self, value, extras, units):
        from .article_intake_ui import ResultDialog
        self.receipt_dialog = ResultDialog(value,extras,units,self)
        self.receipt_dialog.setAttribute(Qt.WA_DeleteOnClose)
        self.receipt_dialog.open()

    def open_receipt(self):
        from . import article_intake as A
        key = self.history.currentData()
        if not key or self.owner.task:
            return
        ref = self.owner.state['article_supplements'][key]
        root = self.owner.root
        def load():
            value = A.open_result(root,ref)
            return self.receipt_data(ref,value)
        self.owner.run(load,lambda both:self.display(*both))

    def open_domains(self):
        from .article_domain_ui import DomainDialog
        key = self.history.currentData()
        if not key or self.owner.task:
            return
        dlg = DomainDialog(self.owner.root,self.owner.state['article_supplements'][key],self.owner)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        self.domains_dialog = dlg
        dlg.open()

    def photometry_ready(self,*_):
        geometry=self.owner.state.get('article_domain_heads',{}).get(self.history.currentData())
        self.photometry_button.setEnabled(bool(geometry))
        self.technical_button.setEnabled(bool(geometry))
        self.cumulative_button.setEnabled(bool(self.owner.state.get('article_technical_heads',{}).get(geometry)))
        self.profiles_button.setEnabled(bool(self.owner.state.get('article_photometry_heads',{}).get(geometry)))

    def open_release(self):
        from .article_release_ui import ReleaseDialog
        if not self.owner.task:
            dialog=ReleaseDialog(self.owner.root,self.history.currentData(),self.owner)
            dialog.setAttribute(Qt.WA_DeleteOnClose)
            self.release_dialog=dialog
            dialog.open()

    def open_cumulative(self):
        from .article_cumulative_ui import CumulativeDialog
        geometry=self.owner.state.get('article_domain_heads',{}).get(self.history.currentData())
        key=self.owner.state.get('article_technical_heads',{}).get(geometry)
        if key and not self.owner.task:
            dialog=CumulativeDialog(self.owner.root,self.owner.state['article_technical_results'][key],self.owner)
            dialog.setAttribute(Qt.WA_DeleteOnClose)
            self.cumulative_dialog=dialog
            dialog.open()

    def open_technical(self):
        from .article_technical_ui import TechnicalDialog
        geometry=self.owner.state.get('article_domain_heads',{}).get(self.history.currentData())
        if geometry and not self.owner.task:
            dialog=TechnicalDialog(self.owner.root,self.owner.state['article_domain_results'][geometry],self.owner)
            dialog.setAttribute(Qt.WA_DeleteOnClose)
            self.technical_dialog=dialog
            dialog.open()

    def open_profiles(self):
        from .article_profile_ui import ProfilesDialog
        geometry=self.owner.state.get('article_domain_heads',{}).get(self.history.currentData())
        ph=self.owner.state.get('article_photometry_heads',{}).get(geometry)
        if ph and not self.owner.task:
            dlg=ProfilesDialog(self.owner.root,self.owner.state['article_photometry_results'][ph],self.owner,self.owner)
            dlg.setAttribute(Qt.WA_DeleteOnClose)
            self.profiles_dialog=dlg
            dlg.open()

    def open_photometry(self):
        from .article_photometry_ui import PhotometryDialog
        geometry=self.owner.state.get('article_domain_heads',{}).get(self.history.currentData())
        if geometry and not self.owner.task:
            dlg=PhotometryDialog(self.owner.root,self.owner.state['article_domain_results'][geometry],self.owner,self.owner)
            dlg.setAttribute(Qt.WA_DeleteOnClose)
            self.photometry_dialog=dlg
            dlg.open()
