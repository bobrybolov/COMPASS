"""One explicit raw subblock page, no worker or automatic pagewalk."""
import json
from PySide6.QtWidgets import QComboBox,QFormLayout,QHBoxLayout,QLineEdit,QPlainTextEdit,QPushButton,QSpinBox,QTabWidget,QVBoxLayout,QWidget
from compass_czi63x.contracts import canonical
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .native_scalar_panel import table,fill,VIEWER_LIMITS_V1,LIMIT_BOUNDS
from .platform_panel import label
from .subblock_presentation import SubblockRead,SubblockPresentation

class NativeSubblockPanel(QWidget):
    def __init__(self,client,*,namespace_id,fingerprint,parent=None):
        super().__init__(parent)
        self.client,self.namespace_id,self.fingerprint=client,namespace_id,fingerprint
        self.report=self.key=self.view=self.active=None
        self.current=self.busy=self.closed=False;self.serial=0;self.phase="NOT_BOUND"
        self.calls=AsyncCalls(self);self.calls.done.connect(self._done);self.calls.failed.connect(self._failed)
        layout=QVBoxLayout(self)
        self.state_label=label("Raw subblock page NOT_PROVIDED; это не пустой индекс.")
        self.context_label=label();self.page_label=label();self.original_limits_label=label()
        for w in (self.state_label,self.context_label):layout.addWidget(w)
        layout.addWidget(label("Точные reader ordinal/native coordinates; отсутствующие оси не заполняются. "
            "SceneSelector/C binding NOT_ESTABLISHED; role NOT_RESOLVED; units/origin/inheritance NOT_PERFORMED. "
            "Семь raw полей не являются normalized MetadataObservation, geometry, pixel coverage или biological n."))
        bar=QHBoxLayout();self.profile=QComboBox()
        self.profile.addItem("Выберите инженерную вместимость страницы",None)
        self.profile.addItem("Raw subblock viewer v1 — явно","viewer-v1")
        self.profile.currentIndexChanged.connect(self._profile)
        self.read_button=QPushButton("Прочитать одну страницу");self.read_button.clicked.connect(self.read)
        self.next_button=QPushButton("Следующая страница — явно");self.next_button.clicked.connect(self.next_page)
        for w in (self.profile,self.read_button,self.next_button):bar.addWidget(w)
        layout.addLayout(bar);form=QFormLayout()
        self.start=QLineEdit("0");self.start.setMaxLength(2**31-1);self.start.textChanged.connect(self._controls)
        form.addRow("start_record_index",self.start)
        self.input_error=label();form.addRow(self.input_error)
        self.limit=QSpinBox();self.limit.setRange(0,100);self.limit.setSpecialValueText("NOT_PROVIDED")
        self.occurrences=QSpinBox();self.occurrences.setRange(0,1024);self.occurrences.setSpecialValueText("NOT_PROVIDED")
        form.addRow("limit",self.limit);form.addRow("max_field_occurrences",self.occurrences)
        self.xml_inputs={}
        for key,bound in LIMIT_BOUNDS.items():
            spin=QSpinBox();spin.setRange(0,bound);spin.setSpecialValueText("NOT_PROVIDED")
            spin.valueChanged.connect(self._controls);form.addRow("xml_limits."+key,spin);self.xml_inputs[key]=spin
        for w in (self.limit,self.occurrences):w.valueChanged.connect(self._controls)
        layout.addLayout(form);layout.addWidget(self.page_label);layout.addWidget(self.original_limits_label)
        self.records=table(["Reader ordinal","Exact native coordinates JSON","XML status","Reason","SceneSelector"])
        self.records.itemSelectionChanged.connect(self._selected);layout.addWidget(self.records,2)
        self.tabs=QTabWidget();self.details=QPlainTextEdit();self.details.setReadOnly(True)
        self.fields=table(["Поле P01","Состояние","Все raw-тексты кандидатов (JSON)","Кандидатов","Причина"])
        self.tabs.addTab(self.fields,"Семь raw-полей")
        self.tabs.addTab(self.details,"Полная запись JSON")
        full=QWidget();fl=QVBoxLayout(full);self.full_button=QPushButton("Полный JSON страницы — без запроса")
        self.full_button.clicked.connect(self.show_full);fl.addWidget(self.full_button)
        self.full_json=QPlainTextEdit();self.full_json.setReadOnly(True);fl.addWidget(self.full_json)
        self.tabs.addTab(full,"Полная страница");layout.addWidget(self.tabs,3)
        self.diagnostics=QPlainTextEdit();self.diagnostics.setReadOnly(True);self.diagnostics.setMaximumHeight(110)
        layout.addWidget(self.diagnostics);self._controls()

    def _profile(self,*_):
        if self.profile.currentData()=="viewer-v1":
            self.limit.setValue(10);self.occurrences.setValue(64)
            for k,v in VIEWER_LIMITS_V1.items():self.xml_inputs[k].setValue(v)
        self._controls()

    def _controls(self,*_):
        text=self.start.text()
        valid_start=bool(text and len(text)<=19 and text.isascii() and text.isdecimal() and int(text)<=2**63-1)
        self.input_error.setText("Начало страницы недопустимо [UI_INVALID_SUBBLOCK_START]: 0…9223372036854775807, не более19 ASCII-цифр; ввод не усечён."
            if text and not valid_start else "")
        valid=bool(valid_start
            and self.limit.value()>0 and self.occurrences.value()>0 and all(v.value()>0 for v in self.xml_inputs.values()))
        allowed=bool(self.report and self.current and not self.busy and not self.closed)
        self.read_button.setEnabled(allowed and valid)
        self.next_button.setEnabled(bool(allowed and valid and self.view and self.phase=="RECORDED" and self.view.view.to_dict()["has_more"]))
        for w in (self.profile,self.start,self.limit,self.occurrences,*self.xml_inputs.values()):w.setEnabled(not self.busy and not self.closed)
        self.full_button.setEnabled(self.view is not None)

    def cancel(self):
        self.active=None;self.busy=False;self.calls.discard_pending_reads()

    def bind_report(self,report,*,current):
        key=None
        if report:
            d=report.report.to_dict();key=(d["artifact_id"],d["manifest_sha256"],d["payload_sha256"])
        if key!=self.key:
            self.cancel();self.key=key;self.view=None;self.records.setRowCount(0)
            self.details.clear();self.fields.setRowCount(0);self.full_json.clear();self.page_label.clear();self.original_limits_label.clear();self.diagnostics.clear()
            self.phase="NOT_REQUESTED" if key else "NOT_BOUND"
            self.state_label.setText("Raw subblock page NOT_PROVIDED; это не пустой индекс.")
        if not current:
            self.cancel();self.phase="HISTORICAL_CONTEXT" if self.view else "CONTEXT_UNCONFIRMED"
            self.state_label.setText("Текущий parent/context не подтверждён; сохранённая страница историческая, если имеется.")
        self.report,self.current=report,current
        self.context_label.setText((report.report.to_dict()["environment_kind"]+"; Проект: "+report.source["project_id"]+"; файл: "+report.source["source_record"]["relative_path"]) if report else "")
        self._controls()

    def read(self):
        self._controls()
        if not self.read_button.isEnabled():return
        report,aid=self.report,self.key[0];namespace,fingerprint=self.namespace_id,self.fingerprint
        options=dict(start_record_index=int(self.start.text()),limit=self.limit.value(),max_field_occurrences=self.occurrences.value(),
            xml_limits={k:v.value() for k,v in self.xml_inputs.items()})
        self.serial+=1;token=(self.serial,self.key)
        self.active,self.busy,self.phase=token,True,"LOADING"
        self.state_label.setText("Чтение одной raw subblock страницы…"+
            (" Пока показан предыдущий исторический ответ." if self.view else ""))
        self.diagnostics.clear();self._controls()
        def consume():
            profile=self.client.snapshot("/v1/profiles/source",force=True)
            dictionary=self.client.snapshot("/v1/profiles/metadata-dictionary",force=True)
            attempt=SubblockRead.create(report,dictionary,profile,namespace_id=namespace,fingerprint=fingerprint,options=options)
            return SubblockPresentation.from_snapshot(self.client.read_native_subblock_fields(aid,attempt.request),attempt)
        self.calls.submit_latest(token,consume)

    def next_page(self):
        if not self.next_button.isEnabled():return
        self.start.setText(str(self.view.view.to_dict()["next_start_record_index"]));self.read()

    def _done(self,token,view):
        if token!=self.active or token[1]!=self.key or not self.current or self.closed:return
        self.active,self.busy,self.view,self.phase=None,False,view,"RECORDED"
        d=view.view.to_dict()
        environment={"SYNTHETIC":"SYNTHETIC — тестовые данные","DOCUMENT_ONLY":"DOCUMENT_ONLY — документация","REAL":"REAL — сохранённый отчёт"}[d["environment_kind"]]
        self.state_label.setText(environment+"; source NOT_REVALIDATED, science NOT_RUN.")
        self.page_label.setText("Original start="+str(d["start_record_index"])+"; limit="+str(d["limit"])+"; received="+str(d["returned_record_count"])+
            "; total metadata records="+str(d["total_recorded_subblocks"])+"; has_more="+str(d["has_more"])+". Пустая страница не равна отсутствию записей вне неё.")
        self.original_limits_label.setText("Лимиты показанного ответа: start="+str(d["start_record_index"])+
            "; limit="+str(d["limit"])+"; max_field_occurrences="+str(d["max_field_occurrences"])+
            "; XML="+canonical(d["xml_limits"])+". Они не меняются при редактировании параметров нового запроса.")
        fill(self.records,[(str(r["reader_record_index"]),canonical(r["native_coordinates"]),r["xml_status"],r["xml_reason_code"] or "NOT_PROVIDED","null [NOT_ESTABLISHED]") for r in d["records"]])
        self.records.clearSelection();self.fields.setRowCount(0);self.details.clear();self.full_json.clear();self._controls()

    def _selected(self):
        row=self.records.currentRow()
        if self.view is None or row<0:self.details.clear();self.fields.setRowCount(0);return
        d=self.view.view.to_dict()
        if row>=len(d["records"]):self.fields.setRowCount(0);self.details.clear();return
        fill(self.fields,[(f["field_key"],f["status"],
            json.dumps([c["text"] for c in f["candidates"]],ensure_ascii=True,allow_nan=False),
            str(len(f["candidates"])),f["reason_code"] or "NOT_PROVIDED") for f in d["records"][row]["fields"]])
        self.details.setPlainText(json.dumps(dict(record=d["records"][row],page_context={k:v for k,v in d.items() if k!="records"}),
            ensure_ascii=True,indent=2,allow_nan=False))

    def _failed(self,token,error):
        if token!=self.active or token[1]!=self.key or self.closed:return
        self.active,self.busy=None,False;self.phase="HISTORICAL_ERROR" if self.view else "ERROR"
        self.state_label.setText("Новое чтение не подтверждено; прежняя страница историческая." if self.view else "Страница NOT_PROVIDED; это не ноль.")
        e=ErrorPresentation.from_error(error);self.diagnostics.setPlainText(e.heading+"\n"+e.details);self._controls()

    def show_full(self):
        if self.view:self.full_json.setPlainText(self.view.view.data_json)

    def closeEvent(self,event):
        self.closed=True;self.cancel();self._controls();super().closeEvent(event)
