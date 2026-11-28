"""Explicit raw objective/scene/file context; no semantic or physical binding."""
from dataclasses import dataclass
import json
from PySide6.QtWidgets import QComboBox,QFormLayout,QHBoxLayout,QLineEdit,QPlainTextEdit,QPushButton,QSpinBox,QTabWidget,QVBoxLayout,QWidget
from compass_czi63x.contracts import canonical
from .async_calls import AsyncCalls
from .context_presentation import ContextReadAttempt,ContextPresentation
from .error_presentation import ErrorPresentation
from .native_scalar_panel import table,fill,VIEWER_LIMITS_V1,LIMIT_BOUNDS
from .platform_panel import label
from .record_pages import RecordPages

CONTEXT_VIEWER_V1=dict(xml_limits=VIEWER_LIMITS_V1,max_objective_records=128,max_scene_records=1024,max_field_occurrences=64)

@dataclass(frozen=True)
class ContextRow:
    body:str
    def to_dict(self):return json.loads(self.body)

class ContextRawFields(QWidget):
    def __init__(self,parent=None):
        super().__init__(parent);self.entries=();self.definitions={};self.context={}
        layout=QVBoxLayout(self)
        self.fields=table(["P01 raw field","Состояние","Все raw text / parsed XML (JSON)","Виды кандидатов","Причина"])
        self.fields.itemSelectionChanged.connect(self._selected);layout.addWidget(self.fields,2)
        self.details=QPlainTextEdit();self.details.setReadOnly(True);layout.addWidget(self.details,2)

    def bind(self,entries,definitions,context):
        self.entries=tuple(entries);self.definitions=definitions;self.context=context
        self.fields.clearSelection();self.details.clear()
        fill(self.fields,[(f["field_key"],f["status"],
            json.dumps([v["element_xml"] if v["kind"]=="PARSED_ELEMENT_XML" else v["text"] for v in f["candidates"]],ensure_ascii=True),
            canonical([v["kind"] for v in f["candidates"]]),f["reason_code"] or "NOT_PROVIDED") for f in self.entries])
        self.fields.clearSelection();self.details.clear()

    def _selected(self):
        row=self.fields.currentRow()
        if row<0 or row>=len(self.entries):self.details.clear();return
        field=self.entries[row]
        self.details.setPlainText(json.dumps(dict(raw_field=field,definition=self.definitions[field["field_key"]],
            context=self.context),ensure_ascii=True,indent=2,allow_nan=False))

class ContextRecordsPane(QWidget):
    def __init__(self,kind,parent=None):
        super().__init__(parent);self.kind=kind;self.definitions={};self.context={}
        layout=QVBoxLayout(self);self.all_records=()
        self.search=QLineEdit();self.search.setMaxLength(256)
        self.search.setPlaceholderText("Локальный поиск по raw XML Id/Index/полям — без запроса")
        self.search.textChanged.connect(self._filter_records)
        self.filter_label=label()
        layout.addWidget(self.search);layout.addWidget(self.filter_label)
        self.records=table(["XML ordinal — не binary S","XML Id/Index JSON","Identity status","Identity reason","Смысловая привязка"])
        self.pages=RecordPages(self.records,render=self.cells,
            inventory_note="XML ordinal/Id/Index/name/order/count не задают native S или image-objective. Дубликаты сохранены.",
            empty_note="XML record rows нет; PARSED0 и UNREADABLE/null различаются в сводке. Это не пустое изображение.")
        self.records.itemSelectionChanged.connect(self._selected);self.pages.pageChanged.connect(self._selected)
        layout.addWidget(self.pages,2);self.raw=ContextRawFields();layout.addWidget(self.raw,3)

    @staticmethod
    def cells(record):
        identity=record["xml_identity"]
        return (record["xml_record_index"],json.dumps(identity["text"],ensure_ascii=True),
            identity["status"],identity["reason_code"] or "NOT_PROVIDED","NOT_ESTABLISHED")

    def bind(self,records,definitions,context):
        self.definitions,self.context=definitions,context
        self.all_records=tuple(ContextRow(canonical(r|dict(id=self.kind+"-"+str(r["xml_record_index"]))))
            for r in records)
        self.search.blockSignals(True);self.search.clear();self.search.blockSignals(False)
        self._filter_records()
        self.raw.bind((),definitions,context)

    def _filter_records(self,*_):
        text=self.search.text().casefold()
        matches=tuple(r for r in self.all_records if not text or text in r.body.casefold())
        self.pages.set_records(matches,reset=True)
        self.raw.bind((),self.definitions,self.context)
        self.filter_label.setText("Локальный фильтр: "+str(len(matches))+" из "+str(len(self.all_records))+
            " строк ответа. Полный DTO сохранён; это не число изображений или biological n.")

    def _selected(self):
        record=self.pages.selected_record()
        if record is None:self.raw.bind((),self.definitions,self.context);return
        d=record.to_dict()
        self.raw.bind(d["fields"],self.definitions,self.context|dict(
            xml_record_index=d["xml_record_index"],xml_identity=d["xml_identity"]))

class NativeContextPanel(QWidget):
    def __init__(self,client,*,namespace_id,fingerprint,parent=None):
        super().__init__(parent);self.client,self.namespace_id,self.fingerprint=client,namespace_id,fingerprint
        self.report=self.key=self.view=self.active=None
        self.current=self.busy=self.closed=False;self.serial=0;self.phase="NOT_BOUND"
        self.calls=AsyncCalls(self);self.calls.done.connect(self._done);self.calls.failed.connect(self._failed)
        layout=QVBoxLayout(self)
        self.state_label=label("Raw context NOT_PROVIDED; XML counts неизвестны.")
        self.source_label=label();self.count_label=label();self.original_limits_label=label()
        for w in (self.state_label,self.source_label):layout.addWidget(w)
        layout.addWidget(label("GLOBAL_FILE_XML_CONTEXT_DEFINITIONS: capture selector не фильтрует global XML. "
            "Id/Index/order/name/count/stage не связывают binary S, SceneSelector или image objective. "
            "Units/role/normalized observations не выводятся. Global offset не корректирует каналы; пустой Processing не доказывает отсутствие обработки."))
        bar=QHBoxLayout();self.profile=QComboBox()
        self.profile.addItem("Выберите инженерные capacities context viewer",None)
        self.profile.addItem("Raw context capacity v1 — явно","viewer-v1")
        self.profile.currentIndexChanged.connect(self._profile)
        self.read_button=QPushButton("Прочитать raw context");self.read_button.clicked.connect(self.read)
        bar.addWidget(self.profile);bar.addWidget(self.read_button);layout.addLayout(bar)
        form=QFormLayout();self.xml_inputs={};self.record_inputs={}
        for k,bound in LIMIT_BOUNDS.items():
            spin=QSpinBox();spin.setRange(0,bound);spin.setSpecialValueText("NOT_PROVIDED")
            spin.valueChanged.connect(self._controls);self.xml_inputs[k]=spin;form.addRow("xml_limits."+k,spin)
        for k,bound in (("max_objective_records",4096),("max_scene_records",100000),("max_field_occurrences",1024)):
            spin=QSpinBox();spin.setRange(0,bound);spin.setSpecialValueText("NOT_PROVIDED")
            spin.valueChanged.connect(self._controls);self.record_inputs[k]=spin;form.addRow(k,spin)
        layout.addLayout(form);layout.addWidget(self.count_label);layout.addWidget(self.original_limits_label)
        self.tabs=QTabWidget();layout.addWidget(self.tabs,1)
        self.summary=table(["Поле / scope","Сохранённое значение / граница интерпретации"])
        self.tabs.addTab(self.summary,"Сводка и исходные лимиты")
        self.objectives=ContextRecordsPane("objective");self.tabs.addTab(self.objectives,"XML objectives — без image binding")
        self.scenes=ContextRecordsPane("scene");self.tabs.addTab(self.scenes,"XML scenes — без binary S")
        self.file_fields=ContextRawFields();self.tabs.addTab(self.file_fields,"Instrument / Processing — raw")
        self.binary=QPlainTextEdit();self.binary.setReadOnly(True);self.tabs.addTab(self.binary,"Binary ranges — исходная ссылка")
        full=QWidget();fl=QVBoxLayout(full);self.full_button=QPushButton("Полный context JSON — без нового запроса")
        self.full_button.clicked.connect(self.show_full);fl.addWidget(self.full_button)
        self.full_json=QPlainTextEdit();self.full_json.setReadOnly(True);fl.addWidget(self.full_json)
        self.tabs.addTab(full,"Полный JSON")
        self.diagnostics=QPlainTextEdit();self.diagnostics.setReadOnly(True);self.diagnostics.setMaximumHeight(110)
        layout.addWidget(self.diagnostics);self._controls()

    def limits(self):
        return dict(xml_limits={k:v.value() for k,v in self.xml_inputs.items()},
            **{k:v.value() for k,v in self.record_inputs.items()})

    def _profile(self,*_):
        if self.profile.currentData()=="viewer-v1":
            for k,v in VIEWER_LIMITS_V1.items():self.xml_inputs[k].setValue(v)
            for k,v in self.record_inputs.items():v.setValue(CONTEXT_VIEWER_V1[k])
        self._controls()

    def _controls(self,*_):
        inputs=list(self.xml_inputs.values())+list(self.record_inputs.values())
        valid=bool(inputs) and all(w.value()>0 for w in inputs)
        self.read_button.setEnabled(bool(self.report and self.current and valid and not self.busy and not self.closed))
        self.profile.setEnabled(not self.busy and not self.closed)
        for w in inputs:w.setEnabled(not self.busy and not self.closed)
        self.objectives.pages.set_busy(self.busy);self.scenes.pages.set_busy(self.busy)
        self.full_button.setEnabled(self.view is not None)

    def cancel(self):
        self.active=None;self.busy=False;self.calls.discard_pending_reads()

    def bind_report(self,report,*,current):
        key=None
        if report:
            d=report.report.to_dict();key=(d["artifact_id"],d["manifest_sha256"],d["payload_sha256"])
        if key!=self.key:
            self.cancel();self.key=key;self.view=None;self.summary.setRowCount(0)
            self.objectives.bind((),{},{});self.scenes.bind((),{},{});self.file_fields.bind((),{},{})
            self.binary.clear();self.full_json.clear();self.count_label.clear();self.original_limits_label.clear();self.diagnostics.clear()
            self.phase="NOT_REQUESTED" if key else "NOT_BOUND"
            self.state_label.setText("Raw context NOT_PROVIDED; XML counts неизвестны.")
        if not current:
            self.cancel();self.phase="HISTORICAL_CONTEXT" if self.view else "CONTEXT_UNCONFIRMED"
            self.state_label.setText("Текущий parent/context не подтверждён; прежний ответ исторический, если имеется.")
        self.report,self.current=report,current
        self.source_label.setText((report.report.to_dict()["environment_kind"]+"; Проект: "+report.source["project_id"]+"; файл: "+report.source["source_record"]["relative_path"]) if report else "")
        self.source_label.setToolTip(("Artifact: "+key[0]+"\nManifest: "+key[1]+"\nPayload: "+key[2]) if key else "")
        self._controls()

    def read(self):
        self._controls()
        if not self.read_button.isEnabled():return
        report,aid=self.report,self.key[0];namespace,fingerprint=self.namespace_id,self.fingerprint;limits=self.limits()
        self.serial+=1;token=(self.serial,self.key)
        self.active,self.busy,self.phase=token,True,"LOADING"
        self.state_label.setText("Чтение raw context…"+(" Показан прежний исторический ответ." if self.view else ""))
        self.diagnostics.clear();self._controls()
        def consume():
            profile=self.client.snapshot("/v1/profiles/source",force=True)
            dictionary=self.client.snapshot("/v1/profiles/metadata-dictionary",force=True)
            attempt=ContextReadAttempt.create(report,dictionary,profile,namespace_id=namespace,fingerprint=fingerprint,limits=limits)
            return ContextPresentation.from_snapshot(self.client.read_native_metadata_context(aid,attempt.request),attempt)
        self.calls.submit_latest(token,consume)

    def _done(self,token,view):
        if token!=self.active or token[1]!=self.key or not self.current or self.closed:return
        self.active,self.busy,self.view,self.phase=None,False,view,"RECORDED"
        d=view.view.to_dict();definitions={v["key"]:v for v in d["field_definitions"]}
        context={k:d[k] for k in ("input_artifact_id","input_manifest_sha256","input_payload_sha256","native_capture_sha256",
            "dictionary_sha256","source_fingerprint","environment_kind","xml_scope","input_capture_selector","limits",
            "binary_s_to_xml_scene_binding","app_scene_selector_binding","image_objective_binding","native_c_to_xml_channel_binding",
            "target_role_mapping","unit_interpretation","normalized_metadata_observations","text_representation")}
        environment={"SYNTHETIC":"SYNTHETIC — тестовые данные","DOCUMENT_ONLY":"DOCUMENT_ONLY — документация","REAL":"REAL — сохранённый отчёт"}[d["environment_kind"]]
        self.state_label.setText(environment+"; raw context, все смысловые/физические привязки не установлены.")
        count=lambda k:"UNKNOWN — null" if d[k] is None else str(d[k])
        self.count_label.setText("Global XML: "+d["global_xml_status"]+"; reason="+(d["global_xml_reason_code"] or "NOT_PROVIDED")+
            "; XML objectives="+count("xml_objective_record_count")+"; XML scenes="+count("xml_scene_record_count")+
            "; raw definitions=12. Это не normalized observations и не biological n.")
        self.original_limits_label.setText("Исходные лимиты показанного ответа: "+canonical(d["limits"])+". Новые параметры выше не заменяют эти сохранённые capacities.")
        fill(self.summary,view.summary_rows())
        self.objectives.bind(d["xml_objective_records"],definitions,context)
        self.scenes.bind(d["xml_scene_records"],definitions,context)
        self.file_fields.bind(d["file_fields"],definitions,context|dict(global_detector_offset_correction=d["global_detector_offset_correction"],
            processing_history_conclusion=d["processing_history_conclusion"]))
        self.binary.setPlainText(json.dumps(dict(binary_dimension_ranges_reference=d["binary_dimension_ranges_reference"],
            native_s_ranges_by_dimension_set=d["native_s_ranges_by_dimension_set"],input_capture_selector=d["input_capture_selector"],
            binary_s_to_xml_scene_binding=d["binary_s_to_xml_scene_binding"]),ensure_ascii=True,indent=2,allow_nan=False))
        self.full_json.clear();self._controls()

    def _failed(self,token,error):
        if token!=self.active or token[1]!=self.key or self.closed:return
        self.active,self.busy=None,False;self.phase="HISTORICAL_ERROR" if self.view else "ERROR"
        self.state_label.setText("Новое чтение не подтверждено; прежний raw context исторический." if self.view else "Context NOT_PROVIDED; XML counts не нули.")
        e=ErrorPresentation.from_error(error);self.diagnostics.setPlainText(e.heading+"\n"+e.details);self._controls()

    def show_full(self):
        if self.view:self.full_json.setPlainText(self.view.view.data_json)

    def closeEvent(self,event):
        self.closed=True;self.cancel();self._controls();super().closeEvent(event)
