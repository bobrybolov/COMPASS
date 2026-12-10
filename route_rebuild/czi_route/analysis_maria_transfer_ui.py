"""Explicit full/delta handoff and offline package inspection, never auto-import."""
from __future__ import annotations

from pathlib import Path
from threading import Event

from PySide6.QtCore import Qt, Signal, QTimer, QSignalBlocker
from PySide6.QtWidgets import QVBoxLayout,QHBoxLayout,QHeaderView
from .qt_text import (QDialog,QWidget,QLabel,QPushButton,QComboBox,QCheckBox,QLineEdit,QSpinBox,
                     QTableWidget,QTableWidgetItem,QPlainTextEdit,QProgressBar,QFormLayout,display,text_value)
from .ui_text import ui,diagnostic
from .ui_language import application_language,LanguageSelector
from .route_layout import fit_available,guard_form_wheels,compact_combo
from .adaptive_ui import Task
from .core import Cancelled
from .analysis_report_jobs import execute as report_job
from .analysis_anatomical_review_ui import CHANNELS,reason
from . import analysis_file_dialogs as pick
from .analysis_maria_transfer import WAIT_BASE,WAIT_REPORT,FULL_OK,DELTA_OK

STATUS={
 'READY':ui('Готово к локальному экспорту'), WAIT_REPORT:ui('Нужен исходный committed отчёт Analysis'),
 WAIT_BASE:ui('Нужен точный ранее принятый базовый ZIP'),
 'WAIT_QC_REVIEW':ui('Сначала подтвердите технический QC AF488'),
 'QC_REVIEW_CHANGED':ui('Исходный технический QC изменился'),
 'AQ03_MEASUREMENTS':ui('Нужны принятые численные измерения'),
 FULL_OK:ui('Полный комплект проверен'), DELTA_OK:ui('Компактная редакция и базовый ZIP согласованы'),
 'VERIFIED_LEGACY':ui('Прежний комплект /1 проверен'),
}
STAGES={'PREFLIGHT':ui('Проверка исходных данных'), 'COPY':ui('Запись ZIP'), 'VERIFY':ui('Проверка записанных файлов'),
        'VERIFY_BASE':ui('Проверка базового ZIP'), 'FINAL_CHECK':ui('Повторная сверка редакции'),
        'BASELINE_REPORT':ui('Формируется исходный отчёт Analysis')}


def _table(headers):
    t=QTableWidget(0,len(headers));t.setHorizontalHeaderLabels(headers);t.setEditTriggers(QTableWidget.NoEditTriggers)
    t.setSelectionBehavior(QTableWidget.SelectRows);t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    t.horizontalHeader().setStretchLastSection(True);return t


def _fill(t,rows):
    t.setUpdatesEnabled(False)
    try:
        t.setRowCount(len(rows))
        for i,row in enumerate(rows):
            for j,v in enumerate(row):t.setItem(i,j,QTableWidgetItem(text_value(v)))
    finally:t.setUpdatesEnabled(True)


def _mib(n):return f'{n/1024**2:.2f}'


class MariaTransferDialog(QDialog):
    progressPosted=Signal(object)
    def __init__(self,parent=None,*,root=None,report_path=None,selection_id=None,include_raw=False,maximum_MiB=2048,offline=False):
        super().__init__(parent);self.setObjectName('maria-transfer-dialog');self.setProperty('compassLiveTranslation',True)
        self.setWindowTitle(ui('COMPASS · Передача в MARIA'))
        self.root=str(Path(root).resolve()) if root else None;self.report_path=str(report_path) if report_path else None
        self.preferred=selection_id;self.offline=offline;self.catalogue_data=None;self.preview_value=None
        self.task=None;self.cancel_event=None;self.close_pending=False;self.verified_zip=None;self.transfer_mode='FULL'
        v=QVBoxLayout(self)
        note=QLabel(ui('Локальный ZIP; программа ничего не отправляет и не меняет реконструкцию MARIA. Новые форматы /2 и delta требуют reader AQ04. Старый /1 сохранён.'));note.setWordWrap(True);note.setStyleSheet('background:#eaf3f3;padding:8px');v.addWidget(note)
        form=QFormLayout();v.addLayout(form);self.selection=QComboBox();self.selection.setObjectName('aq03Selection');compact_combo(self.selection,48);form.addRow(ui('Подтверждённая редакция'),self.selection)
        self.mode=QComboBox();self.mode.setObjectName('aq03Mode');self.update_mode_options();form.addRow(ui('Вариант передачи'),self.mode)
        self.raw=QCheckBox(ui('Включить оригинальные CZI'));self.raw.setObjectName('aq03Raw');self.raw.setChecked(bool(include_raw));self.raw.setToolTip(ui('В /2 RAW не переносится через доказательства; в delta исходные изображения и маски не копируются. В /1 действуют прежние правила.'));form.addRow(self.raw)
        self.base=QLineEdit();self.base.setObjectName('aq03BasePath');self.base.setReadOnly(True);self.base_choose=QPushButton(ui('Открыть базовый ZIP…'));self.base_choose.setObjectName('aq03ChooseBase')
        row=QHBoxLayout();row.addWidget(self.base,1);row.addWidget(self.base_choose);form.addRow(ui('Точный исходный комплект'),row)
        self.base_accepted=QCheckBox(ui('Этот базовый комплект уже принят в MARIA (заявление пользователя)'));self.base_accepted.setObjectName('aq03BaseAccepted');form.addRow(self.base_accepted)
        self.destination=QLineEdit();self.destination.setReadOnly(True);self.destination.setObjectName('aq03Destination');self.dest_choose=QPushButton(ui('Выбрать новый ZIP…'));self.dest_choose.setObjectName('aq03ChooseDestination')
        row=QHBoxLayout();row.addWidget(self.destination,1);row.addWidget(self.dest_choose);form.addRow(ui('Сохранить в'),row)
        self.budget=QSpinBox();self.budget.setRange(32,65536);self.budget.setValue(int(maximum_MiB));self.budget.setObjectName('aq03Budget');form.addRow(ui('Лимит ZIP, МиБ'),self.budget)
        self.source_info=QLabel();self.source_info.setWordWrap(True);v.addWidget(self.source_info)
        self.summary=QLabel();self.summary.setWordWrap(True);v.addWidget(self.summary)
        self.table=_table([ui('Сцена'),ui('Исходный состав'),ui('Решение QC'),ui('Выбранный состав'),ui('Причина'),ui('Запрос геометрии'),ui('Комментарий')]);self.table.setObjectName('aq03DifferenceTable');v.addWidget(self.table,1)
        self.receipt=QPlainTextEdit();self.receipt.setReadOnly(True);self.receipt.setObjectName('aq03Receipt');self.receipt.setMinimumHeight(115);self.receipt.setMaximumHeight(165);v.addWidget(self.receipt)
        self.status=QLabel();self.status.setWordWrap(True);self.status.setObjectName('aq03Status');v.addWidget(self.status)
        self.progress=QProgressBar();self.progress.hide();v.addWidget(self.progress)
        actions=QHBoxLayout();self.preview=QPushButton(ui('Проверить основание и объём'));self.preview.setObjectName('aq03Preview');self.create_report=QPushButton(ui('Сформировать исходный отчёт'));self.create_report.setObjectName('aq03CreateReport');self.export=QPushButton(ui('Сохранить проверенный ZIP'));self.export.setObjectName('aq03Export');self.cancel=QPushButton(ui('Отменить операцию'));self.cancel.setObjectName('aq03Cancel')
        for w in (self.preview,self.create_report,self.export,self.cancel):actions.addWidget(w)
        v.addLayout(actions)
        tools=QHBoxLayout();self.open_zip=QPushButton(ui('Открыть сохранённый комплект…'));self.open_zip.setObjectName('aq03Open');self.recheck=QPushButton(ui('Проверить с базовым ZIP'));self.recheck.setObjectName('aq03Recheck');tools.addWidget(self.open_zip);tools.addWidget(self.recheck);tools.addStretch()
        tools.addWidget(LanguageSelector(application_language()));self.close_button=QPushButton(ui('Закрыть'));tools.addWidget(self.close_button);v.addLayout(tools)
        self.selection.currentIndexChanged.connect(self.edit_selection);self.mode.currentIndexChanged.connect(self.edit_export)
        self.raw.toggled.connect(self.edit_export);self.base_accepted.toggled.connect(self.invalidate)
        self.budget.valueChanged.connect(self.invalidate);self.destination.textChanged.connect(self.edit_export)
        self.base.textChanged.connect(self.edit_base)
        self.base_choose.clicked.connect(self.choose_base);self.dest_choose.clicked.connect(self.choose_destination)
        self.preview.clicked.connect(self.preview_package);self.create_report.clicked.connect(self.build_report)
        self.export.clicked.connect(self.export_package);self.cancel.clicked.connect(self.cancel_task)
        self.open_zip.clicked.connect(self.open_package);self.recheck.clicked.connect(self.verify_again)
        self.close_button.clicked.connect(self.close);self.progressPosted.connect(self.on_progress)
        application_language().language_changed.connect(self.refresh_summary_language)
        fit_available(self,1240,865);guard_form_wheels(self);self.update_actions()
        if offline:self.status.setText(ui('Откройте полный комплект или компактную редакцию для проверки без сервера.'))
        else:QTimer.singleShot(0,lambda:self.start('maria_transfer_catalogue',dict(root=self.root,report_path=self.report_path),self.load_catalogue))

    def busy(self):return self.task is not None

    def start(self,op,args,done):
        if self.busy():return
        cancel=Event();self.cancel_event=cancel;state={}
        def boundary():
            if cancel.is_set():raise Cancelled()
        task=Task(lambda:report_job(op,**args,return_details=True,boundary=boundary,
                                   progress=lambda **kw:self.progressPosted.emit(kw)),self);self.task=task
        task.done.connect(lambda result:state.update(result=result))
        task.failed.connect(lambda error:state.update(error=error))
        def finished():
            self.task=None;self.cancel_event=None;self.progress.hide();task.deleteLater()
            if 'error' in state:
                self.status.setText(ui('Операция отменена; неполный ZIP не опубликован.') if isinstance(state['error'],Cancelled) else diagnostic(state['error']))
                self.status.setStyleSheet('color:#a33227')
            elif 'result' in state:
                try:done(state['result'])
                except Exception as error:self.status.setText(diagnostic(error));self.status.setStyleSheet('color:#a33227')
            self.update_actions()
            if self.close_pending:QTimer.singleShot(0,self.close)
        task.finished.connect(finished);self.progress.setRange(0,0);self.progress.show()
        self.status.setStyleSheet('color:#275b54');self.status.setText(ui('Проверяются сохранённые данные…'))
        self.update_actions();task.start()

    def cancel_task(self):
        if self.cancel_event:self.cancel_event.set();self.status.setText(ui('Ожидается безопасная точка…'))

    def on_progress(self,v):
        total=v.get('total');self.progress.setRange(0,max(1,total)) if total else self.progress.setRange(0,0)
        if total:self.progress.setValue(v.get('completed',0))
        text=STAGES.get(v.get('stage'),ui('Проверяются сохранённые данные…'))
        if total:text+=' · '+str(v.get('completed',0))+' / '+str(total)
        if 'bytes_done' in v:text+=' · '+_mib(v['bytes_done'])+' / '+_mib(v['bytes_total'])+' MiB'
        self.status.setText(text)

    def load_catalogue(self,data):
        self.catalogue_data=data;self.root=data['root']
        with QSignalBlocker(self.selection):
            self.selection.clear()
            if self.report_path:self.selection.addItem(ui('Обычный комплект /1 · без анатомической редакции'),'LEGACY')
            for r in data['selections']:
                self.selection.addItem(CHANNELS.get(r['target'],r['target'])+' · '+r['id'][:14]+' · '+r['confirmed_at'][:16],r['id'])
            if self.preferred and self.selection.findData(self.preferred)>=0:self.selection.setCurrentIndex(self.selection.findData(self.preferred))
        self.edit_selection()
        self.status.setText(ui('Выберите редакцию и проверьте основание перед сохранением.'))
        if data['damaged']:self.status.setText(ui('Некоторые сохранённые редакции повреждены; они не включены в список.'))

    def selected_id(self):
        value=self.selection.currentData();return value if value not in (None,'LEGACY') else None

    def current_mode(self):return 'LEGACY' if self.selection.currentData()=='LEGACY' else self.mode.currentData()

    def update_mode_options(self):
        previous=self.mode.currentData()
        if previous in ('FULL','DELTA'):self.transfer_mode=previous
        with QSignalBlocker(self.mode):
            self.mode.clear()
            if self.selection.currentData()=='LEGACY':
                self.mode.addItem(ui('Обычный комплект /1 · без анатомической редакции'),'LEGACY')
            else:
                self.mode.addItem(ui('Полный комплект /2 · Analysis и маски'),'FULL')
                self.mode.addItem(ui('Только новая редакция сцен · delta'),'DELTA')
                self.mode.setCurrentIndex(self.mode.findData(self.transfer_mode))

    def edit_selection(self,*_):
        self.update_mode_options();self.edit_export()


    def clear_display(self):
        self.summary.clear();self.table.setRowCount(0);self.receipt.clear();self.last_display=None

    def edit_export(self,*_):
        self.verified_zip=None;self.invalidate()

    def edit_base(self,*_):
        # A different ZIP invalidates the claimed match, not the selected
        # compact archive's path. It must remain possible to verify it again.
        with QSignalBlocker(self.base_accepted):self.base_accepted.setChecked(False)
        if self.verified_zip and getattr(self,'last_display',None) and self.last_display.get('schema')=='compass.maria-scene-selection/1':
            self.clear_display()
            self.status.setText(STATUS[WAIT_BASE]);self.status.setStyleSheet('color:#9d641d')
        self.invalidate()

    def invalidate(self,*_):
        self.preview_value=None;self.update_actions()
        if self.catalogue_data:
            s=next((r for r in self.catalogue_data['selections'] if r['id']==self.selected_id()),None)
            if s:self.source_info.setText(ui('Проект {0} · выпуск {1} · исходная выборка {2}.',self.catalogue_data.get('project_id','—'),s['generation'][:14],s['baseline_cohort_id'][:14]))
            elif self.report_path:self.source_info.setText(ui('Проверенный исходный отчёт: ')+self.report_path)
        if not self.busy() and not self.verified_zip:
            self.clear_display()
            if not self.offline:
                self.status.setText(ui('Выберите редакцию и проверьте основание перед сохранением.'))
                self.status.setStyleSheet('color:#275b54')

    def choose_base(self):
        path,_=pick.open_file(self,ui('Выберите точный базовый комплект MARIA'),self.base.text() or None,ui('Комплект MARIA (*.zip)'))
        if path:
            if self.base.text()!=path:self.base.setText(path)
            else:self.edit_base()

    def choose_destination(self):
        suffix='selection-delta' if self.current_mode()=='DELTA' else 'package'
        path,_=pick.save_file(self,ui('Новый проверенный ZIP для MARIA'),str(Path(pick.initial_path())/('COMPASS-MARIA-'+suffix+'.zip')),ui('Комплект MARIA (*.zip)'))
        if path:self.destination.setText(path)

    def args(self,*,destination=True):
        mode=self.current_mode()
        values=dict(include_raw=self.raw.isChecked() and mode!='DELTA',maximum_MiB=self.budget.value())
        if destination:values['destination']=self.destination.text() or None
        if mode=='LEGACY':return dict(values,report_path=self.report_path)
        return dict(values,root=self.root,selection_id=self.selected_id(),mode=mode,report_path=self.report_path,
                    base_path=(self.base.text() or None) if mode=='DELTA' else None,
                    base_accepted=self.base_accepted.isChecked() if mode=='DELTA' else False)

    def preview_package(self):
        self.verified_zip=None;self.invalidate()
        self.start('maria_legacy_preflight' if self.current_mode()=='LEGACY' else 'maria_transfer_preflight',self.args(),self.show_preview)

    def show_preview(self,value):
        self.preview_value=value;self.last_display=value;self.display_value(value)
        self.status.setText(STATUS.get(value['state'],value['state'])+(' · '+diagnostic(value['reason']) if value.get('reason') else ''))
        self.status.setStyleSheet('color:#275b54' if value['state']=='READY' else 'color:#9d641d')

    def build_report(self):
        if not self.preview_value or not self.preview_value.get('can_create_report'):return
        def done(r):
            self.report_path=r['path'];self.preview_value=None;self.status.setText(ui('Исходный отчёт сохранён. Повторно проверьте основание передачи.'));self.source_info.setText(self.report_path)
        self.start('maria_transfer_report',dict(root=self.root,selection_id=self.selected_id()),done)

    def export_package(self):
        if not self.preview_value or self.preview_value['state']!='READY' or not self.destination.text():return
        values=self.args()
        if self.current_mode()!='LEGACY':values['expected_manifest_id']=self.preview_value['manifest_id']
        self.preview_value=None
        self.start('maria_legacy_export' if self.current_mode()=='LEGACY' else 'maria_transfer_export',values,self.show_receipt)

    def open_package(self):
        path,_=pick.open_file(self,ui('Открыть проверяемый комплект MARIA'),self.verified_zip or self.destination.text() or None,ui('Комплект MARIA (*.zip)'))
        if path:self.verify_zip(path)

    def verify_zip(self,path,*,use_base=False):
        self.preview_value=None;self.verified_zip=path;self.clear_display()
        self.start('maria_transfer_verify',dict(path=path,maximum_MiB=self.budget.value(),
                    base_path=(self.base.text() or None) if use_base else None),self.show_receipt)

    def verify_again(self):
        if self.verified_zip and self.base.text():self.verify_zip(self.verified_zip,use_base=True)

    def show_receipt(self,value):
        self.verified_zip=value['path'];self.preview_value=None;self.last_display=value;self.display_value(value)
        self.status.setText(STATUS.get(value['state'],value['state']))
        self.status.setStyleSheet('color:#9d641d' if value['state']==WAIT_BASE else 'color:#275b54')

    def refresh_summary_language(self,*_):
        if getattr(self,'last_display',None):self.display_value(self.last_display)

    def display_value(self,v):
        s=v.get('selection');lines=[]
        if s:
            self.summary.setText(ui('Канал: {0}. Исходно {1}; выбранных {2}; исключённых {3}; запросов геометрии {4}. {5}.',
                CHANNELS.get(s['target'],s['target']),s['baseline_included'],s['included'],s['excluded'],s['geometry_requested'],s['anatomy']))
            _fill(self.table,[[r['scene_id'],reason(r['baseline']),reason(r['decision']),reason(r['effective']),reason(r['reason']),
                              ui('Да') if r['geometry_requested'] else ui('Нет'),r['comment']] for r in s['rows']])
            lines.append(ui('Редакция: ')+(v.get('source_selection_id') or s['selection_id']))
            lines.append(ui('Подтверждение: ')+str(s['approval_state']))
        else:self.summary.setText(ui('Прежняя техническая выборка Analysis; анатомических исключений нет.'));self.table.setRowCount(0)
        if 'baseline_report' in v:lines.append(ui('Исходный отчёт: ')+v['baseline_report']['report_id'])
        if v.get('path'):lines.append(ui('Путь: ')+v['path'])
        if v.get('schema'):lines.append(v['schema'])
        if v.get('manifest_id'):lines.append('ID '+v['manifest_id'])
        if v.get('sha256'):lines.append('SHA-256 '+v['sha256'])
        if v.get('bytes') is not None:lines.append(ui('ZIP: {0} МиБ.',_mib(v['bytes'])))
        if v.get('budget'):
            b=v['budget'];lines.append(ui('Файлов: {0}; без сжатия: {1} МиБ.',b['files'],_mib(b['uncompressed_bytes'])))
            if 'free_bytes' in b:lines.append(ui('Свободно: {0} МиБ; нужно с резервом: {1} МиБ.',_mib(b['free_bytes']),_mib(b['required_free_bytes'])))
        if v.get('accepted_base'):
            b=v['accepted_base'];lines.append(ui('SHA-256 базового ZIP: ')+b['archive_sha256']);lines.append(ui('ID численного отчёта: ')+b['report_id'])
        if 'external_references' in v:lines.append(ui('Внешних оснований: {0}; повторная проверка этих файлов недоступна.',v['external_references']))
        if v.get('compatibility')=='WAIT_CONSUMER_AQ04':lines.append(ui('Локальная проверка COMPASS. Для приёма в MARIA требуется AQ04; геометрия не изменена.'))
        self.receipt.setPlainText('\n'.join(display(x) for x in lines))

    def update_actions(self):
        busy=self.busy();chosen=self.selection.currentData() is not None;mode=self.current_mode()
        legacy=mode=='LEGACY';delta=mode=='DELTA' and chosen;exportable=not self.offline and chosen
        self.selection.setEnabled(not busy and not self.offline);self.mode.setEnabled(not busy and exportable and not legacy)
        self.raw.setEnabled(not busy and exportable and not delta)
        self.base_choose.setEnabled(not busy);self.base_accepted.setEnabled(not busy and delta and bool(self.base.text()))
        self.dest_choose.setEnabled(not busy and exportable);self.budget.setEnabled(not busy)
        ready=bool(self.preview_value and self.preview_value['state']=='READY')
        self.preview.setEnabled(not busy and exportable);self.export.setEnabled(not busy and exportable and ready and bool(self.destination.text()))
        self.create_report.setEnabled(not busy and exportable and bool(self.preview_value and self.preview_value.get('can_create_report')))
        self.cancel.setEnabled(busy);self.open_zip.setEnabled(not busy);self.recheck.setEnabled(not busy and bool(self.verified_zip and self.base.text()))

    def closeEvent(self,event):
        if self.busy():self.close_pending=True;self.cancel_task();event.ignore();return
        self.close_pending=False;event.accept();super().reject()

    def reject(self):self.close()
