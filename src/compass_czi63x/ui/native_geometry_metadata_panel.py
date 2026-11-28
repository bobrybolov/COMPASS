"""Explicit unqualified saved geometry metadata evidence; no automatic HTTP or geometry."""
from pathlib import Path
from PySide6.QtWidgets import (QComboBox,QFormLayout,QHBoxLayout,QLineEdit,QPlainTextEdit,
    QPushButton,QSpinBox,QTabWidget,QVBoxLayout,QWidget)
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.contracts import canonical
from compass_czi63x.native_geometry_metadata import MAX_OUTPUT_BYTES
from compass_czi63x.queue_contract import hash_value
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .job_attempts_panel import table, fill
from .native_report_presentation import NativeReportPresentation
from .native_geometry_metadata_presentation import GeometryMetadataReader,endpoint,capacities,failure
from .platform_panel import label
from .preparation_handoff_evidence import HandoffReadResult
from .preparation_handoff_evidence_panel import PreparationHandoffEvidencePanel
from .native_source_z_index_panel import NativeSourceZIndexPanel

XML_BOUNDS=dict(max_xml_bytes=2097152,max_nodes=100000,max_depth=256,
    max_text_bytes=2097152,max_value_bytes=65536,max_output_bytes=4194304)
VIEWER_PROFILE=dict(max_xml_bytes=1048576,max_nodes=20000,max_depth=128,
    max_text_bytes=1048576,max_value_bytes=65536,max_output_bytes=1048576)


class NativeGeometryMetadataPanel(QWidget):
    def __init__(self,client,*,namespace_id=None,fingerprint=None,profile_root=None,history=None,parent=None):
        super().__init__(parent)
        self.client,self.namespace_id,self.fingerprint,self.history=client,namespace_id,fingerprint,history
        self.reader=None if profile_root is None else GeometryMetadataReader(client,Path(profile_root))
        self.metadata_report=self.metadata_parent=self.view=self.last_result=self.active=None
        self.selection_revision=self.navigation_revision=self.serial=0
        self.current=self.busy=self.closed=False
        self.bind_context=None
        self.handoff_token=None
        self.capacity_value=0
        self.limit_values={key:0 for key in XML_BOUNDS}
        self.phase="NOT_PROVIDED"
        self.calls=AsyncCalls(self);self.calls.done.connect(self._done);self.calls.failed.connect(self._failed)
        layout=QVBoxLayout(self)
        self.state_label=label("Текущий полный native metadata report и независимый COMMITTED parent не выбраны.")
        layout.addWidget(self.state_label)
        layout.addWidget(label("Только сохранённые metadata: шаг осей и file-Z. Положительный pitch "
            "не создаёт origin/grid/source-Z/support и не подтверждает калибровку, channel mapping, "
            "историю обработки, допуск подготовки или science. CZI и массивы не читаются."))
        self.binding_label=label("Независимые report/parent/producer/profile/dictionary/workspace: NOT_PROVIDED.")
        layout.addWidget(self.binding_label)
        self.profile=QComboBox()
        self.profile.addItem("Пределы чтения не предоставлены",None)
        self.profile.addItem("Выбрать явно geometry-metadata-viewer-v1: XML 1MiB / wire 65536",True)
        self.profile.currentIndexChanged.connect(self._profile_changed);layout.addWidget(self.profile)
        form=QFormLayout();self.limits={}
        for key,bound in XML_BOUNDS.items():
            spin=QSpinBox();spin.setRange(0,bound);spin.setSpecialValueText("NOT_PROVIDED")
            spin.valueChanged.connect(lambda value,k=key:self._limit_changed(k,value))
            self.limits[key]=spin;form.addRow("XML "+key,spin)
        self.limits_toggle=QPushButton("Показать точные XML reader limits")
        self.limits_toggle.setCheckable(True);layout.addWidget(self.limits_toggle)
        self.limits_details=QWidget();self.limits_details.setLayout(form);self.limits_details.hide()
        self.limits_toggle.toggled.connect(self.limits_details.setVisible);layout.addWidget(self.limits_details)
        self.profile.setToolTip(canonical(dict(xml=VIEWER_PROFILE,full_wire_bytes=65536)))
        bar=QHBoxLayout();bar.addWidget(label("Полный wire snapshot, байт — отдельный предел"))
        self.capacity=QSpinBox();self.capacity.setRange(0,MAX_OUTPUT_BYTES);self.capacity.setSpecialValueText("NOT_PROVIDED")
        self.capacity.valueChanged.connect(self._capacity_changed);bar.addWidget(self.capacity);layout.addLayout(bar)
        self.read_button=QPushButton("Прочитать pitch/file-Z из сохранённых metadata")
        self.read_button.clicked.connect(self.read);layout.addWidget(self.read_button)
        self.tabs=QTabWidget()
        self.evidence=table(["Поле/ось","Native value","Unit / unit status","Native status / reason",
            "Derived value / unit","Usable pitch µm","State / reason","Observation ID — полный JSON отдельно"])
        self.evidence.setWordWrap(False)
        self.tabs.addTab(self.evidence,"9 полей — metadata evidence")
        self.field_details=QPlainTextEdit();self.field_details.setReadOnly(True)
        self.tabs.addTab(self.field_details,"Выбранное поле / полная lineage")
        self.evidence.itemSelectionChanged.connect(self._field_selected)
        self.provenance=table(["Сведения","Сохранённое значение / предел qualification"])
        self.tabs.addTab(self.provenance,"Provenance / native header / ограничения")
        self.coverage=table(["Field key","Полная запись coverage"])
        self.tabs.addTab(self.coverage,"23-scalar ledger / 76 definitions")
        full=QWidget();fl=QVBoxLayout(full)
        self.full_button=QPushButton("Показать полный bounded JSON без нового запроса")
        self.full_button.clicked.connect(self.show_full);fl.addWidget(self.full_button)
        self.search=QLineEdit();self.search.setPlaceholderText("Буквальный поиск по полному JSON")
        self.search.returnPressed.connect(self.find_next);fl.addWidget(self.search)
        self.find_button=QPushButton("Найти следующее");self.find_button.clicked.connect(self.find_next);fl.addWidget(self.find_button)
        self.full_json=QPlainTextEdit();self.full_json.setReadOnly(True);fl.addWidget(self.full_json)
        self.tabs.addTab(full,"Полный ответ / локальный поиск")
        self.handoff=PreparationHandoffEvidencePanel(self)
        self.handoff.reference_requested.connect(self._show_handoff_reference)
        self.tabs.addTab(self.handoff,"Передача в подготовку — неполная")
        self.source_z=NativeSourceZIndexPanel(client,namespace_id=namespace_id,fingerprint=fingerprint,
            profile_root=profile_root,history=history,parent=self)
        self.tabs.addTab(self.source_z,"Индексы Z из отчёта")
        self.tabs.setCurrentWidget(self.handoff)
        layout.addWidget(self.tabs,1)
        self.diagnostics=QPlainTextEdit();self.diagnostics.setReadOnly(True);self.diagnostics.setMaximumHeight(90)
        layout.addWidget(self.diagnostics);self._controls()

    def _context(self):
        return (endpoint(self.client),self.client.snapshot_cache_info()["generation"],
            None if self.history is None else self.history.revision,self.navigation_revision)

    def _report_key(self):
        if not isinstance(self.metadata_report,NativeReportPresentation) or not isinstance(self.metadata_parent,ArtifactStorageStatus):
            return None
        return hash_value(dict(report=self.metadata_report.report.to_dict(),parent=self.metadata_parent.to_dict(),
            selection_revision=self.selection_revision))

    def _eligible(self):
        if (self.closed or not self.current or self.reader is None or self._report_key() is None
                or self.bind_context!=self._context() or self.namespace_id is None or self.fingerprint is None):
            return False
        source=self.metadata_report.source
        parent=self.metadata_parent.to_dict()
        return (parent["state"]=="COMMITTED" and parent["reason_code"] is None
            and parent["descriptor"] is not None
            and (self.history is None or self.history.current.screen_id=="S15"
                and self.history.current.project_id==source["project_id"]))

    def _controls(self):
        self.source_z._controls()
        eligible=self._eligible()
        if self.handoff.current:
            try:
                limits,cap=self._actual_options()
                current=(eligible and not self.busy and self.handoff_token==self._token()
                    and limits==self.limit_values and cap==self.capacity_value)
            except Exception:current=False
            if not current:
                self.handoff_token=None
                self.handoff.retire("Контекст или фактические limits изменились; это прежние сведения.")
                self.phase="HISTORICAL_METADATA" if self.view else "NOT_REQUESTED"
                self.state_label.setText("Контекст отозван; показаны исторические metadata. "
                    "Это не текущая калибровка и не допуск подготовки.")
        self.read_button.setEnabled(eligible and not self.busy and self.capacity_value>0
            and all(v>0 for v in self.limit_values.values()))
        for button in (self.full_button,self.find_button,self.search):button.setEnabled(self.view is not None)

    def _cancel(self):
        self.serial+=1;self.active=None;self.busy=False;self.last_result=None;self.handoff_token=None
        self.calls.discard_pending_reads()

    def _historical(self,reason):
        self._cancel()
        self.handoff.retire(reason,phase="HISTORICAL_METADATA" if self.handoff.evidence else "NOT_PROVIDED")
        self.phase="HISTORICAL_METADATA" if self.view is not None else "NOT_REQUESTED"
        self.state_label.setText(reason+(" Показан прежний исторический ответ." if self.view else ""))
        self._controls()

    def bind_report(self,report,parent,*,current,selection_revision=0):
        old=self._report_key();old_context=self.bind_context
        self.metadata_report=report if isinstance(report,NativeReportPresentation) else None
        self.metadata_parent=parent if isinstance(parent,ArtifactStorageStatus) else None
        self.selection_revision=selection_revision
        self.current=bool(current and self._report_key() is not None)
        self.bind_context=self._context() if self.current else None
        if old!=self._report_key() or not self.current or old_context!=self.bind_context:
            self._historical("Выбор report/parent/context изменён; automatic read отсутствует.")
        if self.metadata_report is not None:
            d=self.metadata_report.report.to_dict()
            self.binding_label.setText(d["environment_kind"]+" · report "+d["artifact_id"]
                +"\nPayload SHA256: "+d["payload_sha256"]
                +"\nProducer будет получен отдельно; metadata не определяет biological n/роль/geometry.")
        else:self.binding_label.setText("Independent originals: NOT_PROVIDED. Это не empty result.")
        self.source_z.bind_report(self.metadata_report,self.metadata_parent,
            current=self.current,selection_revision=self.selection_revision)
        self._controls()

    def navigation_changed(self):
        self.navigation_revision+=1;self.current=False;self.bind_context=None
        self._historical("Навигация изменилась; current context отозван.")
        self.source_z.navigation_changed()

    def _profile_changed(self,*_):
        values=VIEWER_PROFILE if self.profile.currentData() is True else {k:0 for k in XML_BOUNDS}
        for key,value in values.items():self.limits[key].setValue(value)
        self.capacity.setValue(65536 if self.profile.currentData() is True else 0)

    def _limit_changed(self,key,value):
        self.limit_values[key]=value;self._historical("Явные XML limits изменены; нового запроса нет.")

    def _capacity_changed(self,value):
        self.capacity_value=value;self._historical("Полный wire limit изменён; автоматического расширения нет.")

    def _actual_options(self):
        limits={key:spin.value() for key,spin in self.limits.items()}
        cap=self.capacity.value()
        capacities(limits,cap)
        return limits,cap

    def _token(self):
        return (self.serial,self._context(),self._report_key(),canonical(self.limit_values),self.capacity_value)

    def read(self):
        if self.closed or self.busy:return
        try:limits,cap=self._actual_options()
        except Exception as error:
            self._historical("Все XML и wire limits должны быть заданы явно.")
            self.diagnostics.setPlainText(str(error));return
        if limits!=self.limit_values or cap!=self.capacity_value:
            self.limit_values,self.capacity_value=limits,cap
            self._historical("Фактические поля изменились без signals; прежний ответ отозван.")
        self._controls()
        if not self.read_button.isEnabled():return
        self.serial+=1;token=self._token()
        previous=self.last_result
        self.active,self.busy,self.phase=token,True,"READING_METADATA"
        self.handoff_token=None
        self.handoff.retire("Идёт явное чтение; прежний ответ не является текущим.",phase="READING_METADATA")
        self.state_label.setText("Читаются сохранённые pitch/file-Z metadata; CZI/arrays/jobs не запускаются."
            +(" Прежний ответ исторический до подтверждения." if self.view else ""))
        self.diagnostics.clear();self._controls()
        reader,report,parent=self.reader,self.metadata_report,self.metadata_parent
        namespace,fingerprint=self.namespace_id,self.fingerprint
        project=report.source["project_id"]
        def current():
            return not self.closed and self.active==token and self._eligible() and self._token()==token
        def read_with_handoff():
            result=reader.read(report=report,parent=parent,namespace_id=namespace,
                fingerprint=fingerprint,limits=limits,max_output_bytes=cap,project_id=project,
                previous=previous,selection_guard=current)
            return HandoffReadResult.capture(result)
        self.calls.submit_latest(token,read_with_handoff)

    def _accepts(self,token):
        if self.closed or self.active!=token:return False
        try:limits,cap=self._actual_options()
        except Exception:
            self._historical("Поздний ответ отозван: фактические reader limits не подтверждены.");return False
        if (not self._eligible() or self._token()!=token or limits!=self.limit_values or cap!=self.capacity_value):
            self._historical("Поздний ответ не принят: context/originals/фактические limits изменились.")
            return False
        return True

    def _done(self,token,result):
        if not self._accepts(token):return
        if (not isinstance(result,HandoffReadResult)
                or result.evidence.original!=result.result.presentation):
            self._failed(token,ValueError("Unbound handoff worker packet"));return
        handoff,result=result.evidence,result.result
        self.active,self.busy,self.last_result=None,False,result
        self.view=result.presentation;self.phase="RECORDED_METADATA"
        e=self.view.view.to_dict()["evidence"]
        self.state_label.setText(e["environment_kind"]+" · Сохранённые metadata проверены; "
            "geometry NOT_PERFORMED, calibration NOT_QUALIFIED, source freshness NOT_REVALIDATED, science NOT_RUN.")
        fill(self.evidence,self.view.evidence_rows());fill(self.provenance,self.view.provenance_rows())
        fill(self.coverage,self.view.coverage_rows());self.full_json.clear()
        self.handoff_token=self._token();self.handoff.set_evidence(handoff);self._controls()

    def _failed(self,token,error):
        if not self._accepts(token):return
        self.active,self.busy,self.last_result=None,False,None
        self.handoff_token=None
        error=failure(error)
        self.phase="WHOLE_RESPONSE_TOO_LARGE" if error.status==413 else "HISTORICAL_ERROR" if self.view else "ERROR"
        self.state_label.setText(("Полный ответ не поместился; предел не расширен."
            if error.status==413 else "Metadata не подтверждены; это не empty/zero/qualified geometry.")
            +(" Прежний ответ исторический." if self.view else ""))
        p=ErrorPresentation.from_error(error);self.diagnostics.setPlainText(p.heading+"\n"+p.details)
        self.handoff.retire(p.heading,phase=self.phase)
        self._controls()

    def _show_handoff_reference(self,reference):
        self._controls()
        if self.closed or self.view is None:return
        if reference in {"scale_x","file_z"}:
            self.evidence.selectRow(0 if reference=="scale_x" else 3)
            self._field_selected();self.tabs.setCurrentWidget(self.field_details)
            return
        self.tabs.setCurrentWidget(self.provenance)
        for i in range(self.provenance.rowCount()):
            key=self.provenance.item(i,0).text()
            if key==reference or reference=="native_header" and key.startswith("Native header"):
                self.provenance.selectRow(i);self.provenance.scrollToItem(self.provenance.item(i,0));break

    def _field_selected(self):
        if self.view is None:
            self.field_details.clear();return
        e=self.view.view.to_dict()["evidence"]
        rows=e["axis_pitch"]+e["file_z_specification"]["observations"]
        index=self.evidence.currentRow()
        self.field_details.setPlainText(canonical(rows[index]) if 0<=index<len(rows) else "")

    def show_full(self):
        if self.view is not None:self.full_json.setPlainText(self.view.view.data_json)

    def find_next(self):
        if self.view is not None and self.search.text():
            if not self.full_json.toPlainText():self.show_full()
            self.full_json.find(self.search.text())

    def closeEvent(self,event):
        self.closed=True;self.current=False;self._cancel()
        self.source_z.close()
        self.handoff.retire("Панель закрыта.",closed=True);self._controls()
        self.calls.pool.waitForDone(31000)
        super().closeEvent(event)
