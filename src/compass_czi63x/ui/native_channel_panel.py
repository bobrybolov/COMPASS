"""Explicit global-file raw XML channels, unbound to native C and target roles."""
from dataclasses import dataclass
import json
from PySide6.QtWidgets import (QComboBox,QFormLayout,QHBoxLayout,QPlainTextEdit,QPushButton,
    QSpinBox,QTabWidget,QVBoxLayout,QWidget)
from compass_czi63x.contracts import canonical
from .async_calls import AsyncCalls
from .channel_presentation import ChannelReadAttempt,ChannelPresentation
from .error_presentation import ErrorPresentation
from .native_scalar_panel import table,fill,VIEWER_LIMITS_V1,LIMIT_BOUNDS
from .platform_panel import label
from .record_pages import RecordPages

CHANNEL_VIEWER_V1=dict(xml_limits=VIEWER_LIMITS_V1,max_channels=256,max_field_occurrences=64)


@dataclass(frozen=True)
class ChannelRow:
    body:str
    def to_dict(self):return json.loads(self.body)


class NativeChannelPanel(QWidget):
    def __init__(self,client,*,namespace_id,fingerprint,parent=None):
        super().__init__(parent)
        self.client,self.namespace_id,self.fingerprint=client,namespace_id,fingerprint
        self.report=self.key=self.view=self.active=None
        self.current=self.busy=self.closed=False;self.serial=0;self.phase="NOT_BOUND"
        self.calls=AsyncCalls(self);self.calls.done.connect(self._done);self.calls.failed.connect(self._failed)
        layout=QVBoxLayout(self)
        self.state_label=label("Raw XML channel inventory ещё не запрошен; число записей неизвестно.")
        self.source_label=label();self.count_label=label()
        layout.addWidget(self.state_label);layout.addWidget(self.source_label)
        layout.addWidget(label("GLOBAL_FILE_XML_CHANNEL_DEFINITIONS: ordinal/Id/имя XML-записи не являются native C. "
            "Порядок, суффикс Id и совпадение числа записей не устанавливают C/роль. "
            "34 raw определения не являются нормализованными MetadataObservation; единицы не преобразуются."))
        bar=QHBoxLayout()
        self.limits_profile=QComboBox()
        self.limits_profile.addItem("Выберите инженерные лимиты XML channel viewer",None)
        self.limits_profile.addItem("Raw channel viewer capacity v1 — явные лимиты","viewer-v1")
        self.limits_profile.currentIndexChanged.connect(self._profile_changed);bar.addWidget(self.limits_profile)
        self.read_button=QPushButton("Прочитать raw XML-записи каналов")
        self.read_button.clicked.connect(self.read);bar.addWidget(self.read_button);layout.addLayout(bar)
        form=QFormLayout();self.xml_inputs={};self.extra_inputs={}
        for key,bound in LIMIT_BOUNDS.items():
            spin=QSpinBox();spin.setRange(0,bound);spin.setSpecialValueText("NOT_PROVIDED")
            spin.valueChanged.connect(self._controls);self.xml_inputs[key]=spin;form.addRow("xml_limits."+key,spin)
        for key,bound in (("max_channels",4096),("max_field_occurrences",1024)):
            spin=QSpinBox();spin.setRange(0,bound);spin.setSpecialValueText("NOT_PROVIDED")
            spin.valueChanged.connect(self._controls);self.extra_inputs[key]=spin;form.addRow(key,spin)
        layout.addLayout(form);layout.addWidget(self.count_label)
        self.tabs=QTabWidget();layout.addWidget(self.tabs,1)
        records_page=QWidget();rl=QVBoxLayout(records_page)
        self.records=table(["XML ordinal — не C","XML Id JSON","Id status","@Name — raw JSON","Native C","C binding"])
        self.record_pages=RecordPages(self.records,render=ChannelPresentation.record_cells,
            inventory_note="Raw XML records по ordinal; duplicate Id не схлопывается и не назначает C.",
            empty_note="В ответе нет XML-record rows; null и записанный0 различаются в сводке, это не valid-empty изображения.")
        self.records.itemSelectionChanged.connect(self._selected_record)
        self.record_pages.pageChanged.connect(self._selected_record);rl.addWidget(self.record_pages,2)
        self.fields=table(["P01 raw field","Статус","Кандидатов","Причина","Unit interpretation"])
        self.fields.itemSelectionChanged.connect(self._selected_field);rl.addWidget(self.fields,3)
        self.details=QPlainTextEdit();self.details.setReadOnly(True);rl.addWidget(self.details,2)
        self.tabs.addTab(records_page,"XML-записи — C не установлено")
        self.summary=table(["Поле / scope","Записанное значение / предел интерпретации"])
        self.tabs.addTab(self.summary,"Сводка и ограничения")
        raw_page=QWidget();raw_layout=QVBoxLayout(raw_page)
        self.full_button=QPushButton("Показать полный raw inventory JSON без нового запроса")
        self.full_button.clicked.connect(self.show_full);raw_layout.addWidget(self.full_button)
        self.full_json=QPlainTextEdit();self.full_json.setReadOnly(True);raw_layout.addWidget(self.full_json)
        self.tabs.addTab(raw_page,"Полный raw JSON")
        self.diagnostics=QPlainTextEdit();self.diagnostics.setReadOnly(True);self.diagnostics.setMaximumHeight(120)
        layout.addWidget(self.diagnostics);self._controls()

    def limits(self):
        return dict(xml_limits={k:v.value() for k,v in self.xml_inputs.items()},
                    **{k:v.value() for k,v in self.extra_inputs.items()})

    def _profile_changed(self,*_):
        if self.limits_profile.currentData()=="viewer-v1":
            for key,value in VIEWER_LIMITS_V1.items():self.xml_inputs[key].setValue(value)
            for key in self.extra_inputs:self.extra_inputs[key].setValue(CHANNEL_VIEWER_V1[key])
        self._controls()

    def _controls(self,*_):
        inputs=list(self.xml_inputs.values())+list(self.extra_inputs.values())
        valid=bool(inputs) and all(v.value()>0 for v in inputs)
        self.read_button.setEnabled(bool(self.current and self.report and valid and not self.busy and not self.closed))
        self.limits_profile.setEnabled(not self.busy and not self.closed)
        for widget in inputs:widget.setEnabled(not self.busy and not self.closed)
        self.record_pages.set_busy(self.busy);self.full_button.setEnabled(self.view is not None)

    def cancel(self):
        self.active=None;self.busy=False;self.calls.discard_pending_reads()

    def bind_report(self,report,*,current):
        key=None
        if report is not None:
            data=report.report.to_dict();key=(data["artifact_id"],data["manifest_sha256"],data["payload_sha256"])
        if key!=self.key:
            self.cancel();self.key=key;self.view=None
            self.record_pages.set_records((),reset=True);self.fields.setRowCount(0);self.summary.setRowCount(0)
            self.details.clear();self.full_json.clear();self.count_label.clear();self.diagnostics.clear()
            self.phase="NOT_REQUESTED" if key else "NOT_BOUND"
            self.state_label.setText("Raw XML inventory ещё не запрошен; число записей неизвестно.")
        if not current:
            self.cancel()
            if self.view is not None:
                self.phase="HISTORICAL_CONTEXT";self.state_label.setText("Исторический raw inventory; текущий parent/context не подтверждён.")
            elif report is not None:
                self.phase="CONTEXT_UNCONFIRMED";self.state_label.setText("Контекст не подтверждён; raw XML records NOT_PROVIDED.")
        self.report,self.current=report,current
        if report is None:self.source_label.clear();self.source_label.setToolTip("")
        else:
            source=report.source;self.source_label.setText("Проект: "+source["project_id"]+"; файл: "+source["source_record"]["relative_path"])
            self.source_label.setToolTip("Artifact: "+key[0]+"\nManifest: "+key[1]+"\nPayload: "+key[2])
        self._controls()

    def read(self):
        self._controls()
        if not self.read_button.isEnabled():return
        report,aid=self.report,self.key[0];limits=self.limits()
        namespace,fingerprint=self.namespace_id,self.fingerprint
        self.serial+=1;token=(self.serial,self.key)
        self.active,self.busy,self.phase=token,True,"LOADING"
        self.state_label.setText("Чтение raw XML channel inventory из сохранённого отчёта…")
        self.diagnostics.clear();self._controls()
        def consume():
            profile=self.client.snapshot("/v1/profiles/source",force=True)
            dictionary=self.client.snapshot("/v1/profiles/metadata-dictionary",force=True)
            attempt=ChannelReadAttempt.create(report,dictionary,profile,namespace_id=namespace,fingerprint=fingerprint,limits=limits)
            return ChannelPresentation.from_snapshot(self.client.read_native_channel_xml(aid,attempt.request),attempt)
        self.calls.submit_latest(token,consume)

    def _done(self,token,view):
        if token!=self.active or token[1]!=self.key or not self.current or self.closed:return
        self.active,self.busy,self.view,self.phase=None,False,view,"RECORDED"
        data=view.view.to_dict();count=data["xml_channel_record_count"]
        self.state_label.setText(data["environment_kind"]+" — raw XML inventory. Native C NOT_ESTABLISHED; role NOT_RESOLVED; units NOT_PERFORMED.")
        self.count_label.setText("Global XML: "+data["global_xml_status"]+"; причина: "+(data["global_xml_reason_code"] or "NOT_PROVIDED")
            +"; XML records: "+("UNKNOWN — null" if count is None else str(count))
            +"; raw definitions:34. Input capture selector "+canonical(data["input_capture_selector"])+" не фильтрует global XML.")
        self.record_pages.set_records(tuple(ChannelRow(canonical(row|dict(id="xml-record-"+str(row["xml_record_index"]))))
            for row in data["xml_channel_records"]),reset=True)
        fill(self.summary,view.summary_rows());self.summary.resizeRowsToContents()
        self.fields.setRowCount(0);self.details.clear();self.full_json.clear();self._controls()

    def _selected_record(self):
        record=self.record_pages.selected_record()
        self.fields.clearSelection();self.fields.setRowCount(0);self.details.clear()
        if self.view is None or record is None:return
        fill(self.fields,tuple((f["field_key"],f["status"],str(len(f["candidates"])),f["reason_code"] or "NOT_PROVIDED",
                               f["unit_interpretation"]) for f in record.to_dict()["fields"]))

    def _selected_field(self):
        record=self.record_pages.selected_record();row=self.fields.currentRow()
        item=self.fields.item(row,0) if row>=0 else None
        if self.view is None or record is None or item is None:self.details.clear();return
        xml=record.to_dict();field=next(f for f in xml["fields"] if f["field_key"]==item.text())
        data=self.view.view.to_dict()
        self.details.setPlainText(json.dumps(dict(xml_record_index=xml["xml_record_index"],xml_channel_id=xml["xml_channel_id"],
            native_channel_index=xml["native_channel_index"],native_channel_binding=xml["native_channel_binding"],
            definition=self.view.attempt.dictionary_view.dictionary.definition(field["field_key"]),raw_field=field,
            text_representation=data["text_representation"],target_role_mapping=data["target_role_mapping"],
            normalized_metadata_observations=data["normalized_metadata_observations"],original_view_limits=data["limits"]),
            ensure_ascii=True,indent=2,allow_nan=False))

    def _failed(self,token,error):
        if token!=self.active or token[1]!=self.key or self.closed:return
        self.active,self.busy=None,False;self.phase="HISTORICAL_ERROR" if self.view else "ERROR"
        self.state_label.setText("Новое чтение raw inventory не подтверждено. "+
            ("Показан прежний исторический ответ." if self.view else "XML records NOT_PROVIDED; это не ноль."))
        error=ErrorPresentation.from_error(error);self.diagnostics.setPlainText(error.heading+"\n"+error.details);self._controls()

    def show_full(self):
        if self.view:self.full_json.setPlainText(self.view.view.data_json)

    def closeEvent(self,event):
        self.closed=True;self.cancel();self._controls();super().closeEvent(event)
