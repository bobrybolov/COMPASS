"""Explicit saved-processing XML viewer; absent/empty never proves no processing."""
from pathlib import Path
import json
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView,QCheckBox,QComboBox,QGridLayout,QHBoxLayout,QLineEdit,
    QPlainTextEdit,QPushButton,QSpinBox,QTabWidget,QVBoxLayout,QWidget)
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.queue_contract import hash_value
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .foundation_client import ClientError
from .job_attempts_panel import table,fill
from .native_report_presentation import NativeReportPresentation
from .platform_panel import label
from .processing_xml_presentation import ProcessingXmlReader,ProcessingXmlPresentation,endpoint

CAPACITY_BOUNDS=dict(max_xml_bytes=2097152,max_nodes=100000,max_depth=256,
    max_text_bytes=2097152,max_value_bytes=65536,max_output_bytes=2093056,
    max_channels=4096,max_processing_sections=4096)
CAPACITY_LABELS=dict(max_xml_bytes="XML, байт",max_nodes="XML узлов",max_depth="Глубина XML",
    max_text_bytes="XML текст, байт",max_value_bytes="Один XML subtree, байт",
    max_output_bytes="Полный ответ, байт",max_channels="XML Channel элементов",
    max_processing_sections="Processing разделов")
VIEWER_V1=dict(max_xml_bytes=2097152,max_nodes=100000,max_depth=256,max_text_bytes=2097152,
    max_value_bytes=65536,max_output_bytes=65536,max_channels=256,max_processing_sections=1024)


class ProcessingXmlPanel(QWidget):
    def __init__(self,client,*,namespace_id=None,fingerprint=None,profile_root=None,history=None,parent=None):
        super().__init__(parent)
        self.client,self.namespace_id,self.fingerprint=client,namespace_id,fingerprint
        self.history=history
        self.reader=None if profile_root is None else ProcessingXmlReader(client,Path(profile_root))
        self.report=self.parent_status=self.view=self.last_result=self.active=None
        self.binding_id=self.origin_context=None
        self.serial=self.navigation_revision=0
        self.current=self.busy=self.closed=False
        self.revoked=True
        self.explicit_capacities=(0,)*len(CAPACITY_BOUNDS)
        self.visible_records=()
        self.phase="NOT_SELECTED"
        self.calls=AsyncCalls(self);self.calls.done.connect(self._done);self.calls.failed.connect(self._failed)
        layout=QVBoxLayout(self)
        self.state_label=label("Сохранённый metadata-отчёт ещё не выбран.")
        self.report_label=label("Явно прочитайте metadata-отчёт из принятого артефакта.")
        layout.addWidget(self.state_label);layout.addWidget(self.report_label)
        layout.addWidget(label("История XML — provenance. Пустой или отсутствующий Processing не доказывает отсутствие обработки. "
            "Факт обработки UNKNOWN; channel mapping и reconstruction не установлены."))
        self.capacity_profile=QComboBox()
        self.capacity_profile.addItem("Все восемь пределов не предоставлены",None)
        self.capacity_profile.addItem("Выбрать явно: processing-xml-viewer-v1; полный ответ65536 байт",VIEWER_V1)
        self.capacity_profile.currentIndexChanged.connect(self._profile_changed)
        layout.addWidget(self.capacity_profile)
        grid=QGridLayout();self.capacities={}
        for index,(key,bound) in enumerate(CAPACITY_BOUNDS.items()):
            box=QSpinBox();box.setRange(0,bound);box.setSpecialValueText("Не предоставлено")
            self.capacities[key]=box
            grid.addWidget(label(CAPACITY_LABELS[key]),index//2,(index%2)*2)
            grid.addWidget(box,index//2,(index%2)*2+1)
            box.valueChanged.connect(self._capacities_changed)
        layout.addLayout(grid)
        self.read_button=QPushButton("Прочитать записанные Processing XML")
        self.read_button.clicked.connect(self.read);layout.addWidget(self.read_button)
        self.tabs=QTabWidget()
        self.summary=table(["Сведения","Записанное значение"])
        self.tabs.addTab(self.summary,"Статусы и provenance")
        records_page=QWidget();records_layout=QVBoxLayout(records_page)
        search_row=QHBoxLayout()
        search_row.addWidget(label("Поиск в JSON записей — локально"))
        self.search=QLineEdit();search_row.addWidget(self.search,1);records_layout.addLayout(search_row)
        self.match_label=label("Ответ не предоставлен.");records_layout.addWidget(self.match_label)
        self.records=table(["Поле","XML ordinal — не native C","Статус","Occurrences","Причина","Обработка","Native C"])
        self.records.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.records.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.records.itemSelectionChanged.connect(self._selected)
        records_layout.addWidget(self.records,1)
        self.xml_label=label("Выберите запись для просмотра всех ordered occurrences.");records_layout.addWidget(self.xml_label)
        self.escaped=QCheckBox("JSON escapes decoded XML — точные CR/LF/символы, не original bytes")
        self.escaped.toggled.connect(self._selected);records_layout.addWidget(self.escaped)
        self.xml=QPlainTextEdit();self.xml.setReadOnly(True);records_layout.addWidget(self.xml,1)
        self.tabs.addTab(records_page,"Записанные XML sections")
        self.search.textChanged.connect(self._filter)
        full_page=QWidget();fl=QVBoxLayout(full_page)
        self.full_button=QPushButton("Показать полный JSON без нового запроса")
        self.full_button.clicked.connect(self.show_full);fl.addWidget(self.full_button)
        self.full_json=QPlainTextEdit();self.full_json.setReadOnly(True);fl.addWidget(self.full_json)
        self.tabs.addTab(full_page,"Полный JSON")
        layout.addWidget(self.tabs,1)
        self.diagnostics=QPlainTextEdit();self.diagnostics.setReadOnly(True);self.diagnostics.setMaximumHeight(70)
        layout.addWidget(self.diagnostics);self._controls()

    def _context(self):
        return (endpoint(self.client),self.client.snapshot_cache_info()["generation"],
                None if self.history is None else self.history.revision)

    def _report_key(self):
        return None if self.report is None else hash_value(self.report.report.to_dict())

    def _parent_key(self):
        return None if self.parent_status is None else hash_value(self.parent_status.to_dict())

    def _eligible(self):
        return bool(not self.closed and self.current and not self.revoked and self.reader is not None
            and self.report is not None and self.parent_status is not None
            and self.namespace_id is not None and self.fingerprint is not None
            and self.parent_status.to_dict()["state"]=="COMMITTED" and self.origin_context==self._context()
            and (self.history is None or (self.history.current.screen_id=="S15"
                and self.history.current.project_id in (None,self.report.source["project_id"]))))

    def _controls(self):
        if self.current and self.origin_context!=self._context():
            self.current=False;self.revoked=True;self._cancel()
            self.phase="HISTORICAL_CONTEXT" if self.view else "CONTEXT_REVOKED"
            self.state_label.setText("Подключение, кэш или история изменились; отдельно перечитайте исходный metadata-отчёт.")
        self.read_button.setEnabled(self._eligible() and not self.busy and all(v>0 for v in self.explicit_capacities))
        self.full_button.setEnabled(self.view is not None)

    def _cancel(self):
        self.serial+=1;self.active=None;self.busy=False;self.calls.discard_pending_reads()

    def _historical(self,reason):
        self._cancel();self.last_result=None
        self.phase="HISTORICAL_CONTEXT" if self.view else "NOT_REQUESTED"
        self.state_label.setText(reason+(" Показан прежний исторический ответ." if self.view else ""))
        self._controls()

    def _clear_display(self):
        self.view=self.last_result=None;self.summary.setRowCount(0);self.full_json.clear()
        self.visible_records=();self.records.setRowCount(0);self.xml.clear();self.diagnostics.clear()
        self.match_label.setText("Ответ не предоставлен.")

    def bind_report(self,report,parent,*,current,selection_revision):
        old_report=self._report_key()
        self.report=report if isinstance(report,NativeReportPresentation) else None
        self.parent_status=ArtifactStorageStatus.from_dict(parent.to_dict()) if isinstance(parent,ArtifactStorageStatus) else None
        identity=(self._report_key(),self._parent_key(),selection_revision)
        if old_report!=self._report_key():
            self._cancel();self._clear_display()
        if self.report is None:
            self.current=False;self.revoked=True;self.binding_id=self.origin_context=None
            self.phase="NOT_SELECTED";self.state_label.setText("Сохранённый metadata-отчёт не предоставлен.")
        elif (current and self.reader is not None and self.namespace_id is not None and self.fingerprint is not None
                and self.parent_status is not None and type(selection_revision) is int
                and selection_revision>=0 and identity!=self.binding_id and not self.closed):
            # Only a new explicit parent report-read revision grants a new original context.
            self._cancel();self.binding_id=identity;self.origin_context=self._context()
            self.current=True;self.revoked=False;self.last_result=None
            self.phase="HISTORICAL_CONTEXT" if self.view else "NOT_REQUESTED"
            self.state_label.setText("Исходный отчёт подтверждён отдельно. Processing XML ещё не запрошен."
                +(" Показан прежний исторический ответ." if self.view else ""))
        elif not current:
            self.current=False;self.revoked=True;self._historical("Текущий исходный отчёт/parent не подтверждён.")
        elif self.revoked or self.origin_context!=self._context():
            self.current=False;self.revoked=True
            self._historical("Связь профиля/исходного контекста не подтверждена; отдельно перечитайте metadata-отчёт.")
        if self.report is not None:
            data=self.report.report.to_dict()
            self.report_label.setText(data["environment_kind"]+" · "+data["artifact_id"]
                +"\nPayload SHA256: "+data["payload_sha256"])
        else:self.report_label.setText("Явно прочитайте metadata-отчёт из принятого артефакта.")
        self._controls()

    def navigation_changed(self):
        self.navigation_revision+=1;self.current=False;self.revoked=True
        self._historical("Навигация изменилась; исходный metadata-отчёт нужно явно перечитать.")

    def _profile_changed(self,*_):
        values=self.capacity_profile.currentData()
        for key,box in self.capacities.items():box.setValue(0 if values is None else values[key])

    def _capacities_changed(self,*_):
        self.explicit_capacities=tuple(self.capacities[key].value() for key in CAPACITY_BOUNDS)
        self._historical("Явные пределы изменены; новое чтение выбирается отдельно.")

    def _token(self):
        # This token and all reads used by the queued guard are pure Python.
        return (self.serial,self._report_key(),self._parent_key(),self.binding_id,self.origin_context,
            self.navigation_revision,None if self.history is None else self.history.revision,
            self.client.snapshot_cache_info()["generation"],endpoint(self.client),self.explicit_capacities)

    def read(self):
        self._controls()
        if not self.read_button.isEnabled():return
        self.serial+=1;token=self._token()
        report,parent,reader,client,history=self.report,self.parent_status,self.reader,self.client,self.history
        namespace_id,fingerprint=self.namespace_id,self.fingerprint
        values=dict(zip(CAPACITY_BOUNDS,self.explicit_capacities))
        limits={k:v for k,v in values.items() if k not in {"max_channels","max_processing_sections"}}
        project_id=None if history is None else history.current.project_id
        previous=self.last_result
        self.active,self.busy,self.phase=token,True,"READING_PROCESSING_XML"
        self.state_label.setText("Читаются отдельно сохранённые originals и Processing XML; новые задачи не запускаются…")
        self.diagnostics.clear();self._controls()
        def guard():
            if (self.closed or not self.current or self.revoked or self.active!=token or self._token()!=token
                    or self.origin_context!=self._context() or self.reader is not reader or self.client is not client
                    or self.history is not history or self.namespace_id!=namespace_id or self.fingerprint!=fingerprint):
                raise ClientError("UI_PROCESSING_XML_QUEUED_SELECTION_STALE",
                    "Исходный выбор изменился до/во время чтения; нужно отдельное чтение исходного отчёта.")
        def consume():
            guard()
            return reader.read(report=report,parent=parent,namespace_id=namespace_id,fingerprint=fingerprint,
                limits=limits,max_channels=values["max_channels"],max_processing_sections=values["max_processing_sections"],
                project_id=project_id,previous=previous,selection_guard=guard)
        self.calls.submit_latest(token,consume)

    def _accepts(self,token):
        if token!=self.active:return False
        if not self._eligible() or token!=self._token():
            self._historical("Контекст изменился; поздний ответ не принят.");return False
        return True

    def _done(self,token,result):
        if not self._accepts(token):return
        self.active,self.busy=None,False;self.last_result,self.view=result,result.presentation
        self.phase="RECORDED_PROCESSING_XML";data=self.view.view.to_dict()
        self.state_label.setText(data["environment_kind"]+" · "+self.view.status_text(data["global_xml_status"])
            +". Факт обработки UNKNOWN; пустой XML не доказывает отсутствие обработки.")
        fill(self.summary,self.view.summary_rows());self.full_json.clear();self._filter();self._controls()

    def _failed(self,token,error):
        if not self._accepts(token):return
        self.active,self.busy,self.last_result=None,False,None
        too_large=getattr(error,"status",None)==413 or getattr(error,"code",None)=="UI_RESPONSE_TOO_LARGE"
        self.phase="WHOLE_RESPONSE_TOO_LARGE" if too_large else ("HISTORICAL_ERROR" if self.view else "ERROR")
        self.state_label.setText(("Полный ответ не помещается в явный предел; расширения и truncation нет. " if too_large else
            "Чтение не подтверждено; исходные данные не перепривязаны. ")
            +("Показан прежний исторический ответ." if self.view else "Это не пустая история и не отсутствие обработки."))
        e=ErrorPresentation.from_error(error);self.diagnostics.setPlainText(e.heading+"\n"+e.details);self._controls()

    def _filter(self,*_):
        self.visible_records=() if self.view is None else self.view.filtered_records(self.search.text())
        self.records.blockSignals(True);fill(self.records,tuple(ProcessingXmlPresentation.record_cells(r) for r in self.visible_records))
        self.records.blockSignals(False);self.xml.clear()
        self.match_label.setText("Ответ не предоставлен." if self.view is None else
            "Локальных совпадений: "+str(len(self.visible_records))+" из "+str(len(self.view.view.to_dict()["records"]))
            +"; это не статус пустой коллекции.")
        if self.visible_records:
            self.records.selectRow(0);self._selected()
        else:self.xml_label.setText("Запись не выбрана; причины XML/коллекции сохранены в сводке.")

    def _selected(self,*_):
        index=self.records.currentRow()
        if not 0<=index<len(self.visible_records):self.xml.clear();return
        record=self.visible_records[index];lines=[]
        for occurrence in record["occurrences"]:
            xml=occurrence["serialized_xml"]
            shown=("Не предоставлено [null]; "+str(occurrence["reason_code"])) if xml is None else (
                json.dumps(xml,ensure_ascii=True) if self.escaped.isChecked() else xml)
            lines.append("Occurrence "+str(occurrence["xml_occurrence_ordinal"])+" · "
                +ProcessingXmlPresentation.status_text(occurrence["status"])+" · "
                +str(occurrence["serialized_utf8_bytes"])+" UTF-8 bytes\n"+shown)
        self.xml_label.setText(record["field_key"]+" · "+ProcessingXmlPresentation.status_text(record["status"])
            +". ElementTree decoded subtree без parent tail; не original bytes. Qt plain text нормализует переводы строк.")
        self.xml.setPlainText("\n\n".join(lines) if lines else
            "Записанных Processing occurrences нет; это не доказательство отсутствия обработки.")

    def show_full(self):
        if self.view is not None:self.full_json.setPlainText(self.view.view.data_json)

    def closeEvent(self,event):
        self.closed=True;self.current=False;self.revoked=True;self._cancel();self._controls()
        super().closeEvent(event)
