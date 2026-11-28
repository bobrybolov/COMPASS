"""Explicit bounded saved metadata-index audit. No raw, array, job or auto RPC."""
from dataclasses import dataclass
import json
from PySide6.QtWidgets import (QComboBox,QFormLayout,QHBoxLayout,QPlainTextEdit,QPushButton,
                              QSpinBox,QTabWidget,QVBoxLayout,QWidget)
from compass_czi63x.contracts import canonical
from .async_calls import AsyncCalls
from .census_presentation import CensusReadAttempt,CensusPresentation
from .error_presentation import ErrorPresentation
from .native_scalar_panel import table,fill
from .platform_panel import label
from .record_pages import RecordPages

CENSUS_VIEWER_V1=dict(max_expected_coordinates=100000,max_range_sets=10000,max_output_bytes=1048576)
CENSUS_BOUNDS=dict(max_expected_coordinates=1000000,max_range_sets=100000,max_output_bytes=8388608)


@dataclass(frozen=True)
class CensusRow:
    body:str
    def to_dict(self):return json.loads(self.body)


class NativeCensusPanel(QWidget):
    def __init__(self,client,*,namespace_id,fingerprint,parent=None):
        super().__init__(parent)
        self.client,self.namespace_id,self.fingerprint=client,namespace_id,fingerprint
        self.report=self.key=self.view=self.active=None
        self.current=self.busy=self.closed=False
        self.serial=0;self.phase="NOT_BOUND"
        self.calls=AsyncCalls(self);self.calls.done.connect(self._done);self.calls.failed.connect(self._failed)
        layout=QVBoxLayout(self)
        self.state_label=label("Metadata index audit ещё не запрошен; это не пустой индекс.")
        self.source_label=label()
        layout.addWidget(self.state_label);layout.addWidget(self.source_label)
        layout.addWidget(label("Сохранённые metadata-координаты сопоставляются с контрольными Cartesian ranges. "
            "Это не intended dense acquisition, pixel coverage, physical geometry, biological n или scientific QC. "
            "Отсутствующие оси/координаты не заполняются; raw CZI не открывается."))
        bar=QHBoxLayout()
        self.limits_profile=QComboBox()
        self.limits_profile.addItem("Выберите инженерные лимиты index viewer",None)
        self.limits_profile.addItem("Index viewer capacity v1 — явные лимиты","viewer-v1")
        self.limits_profile.currentIndexChanged.connect(self._profile_changed);bar.addWidget(self.limits_profile)
        self.read_button=QPushButton("Прочитать аудит сохранённого metadata-index")
        self.read_button.clicked.connect(self.read);bar.addWidget(self.read_button)
        layout.addLayout(bar);form=QFormLayout();self.limit_inputs={}
        for key,bound in CENSUS_BOUNDS.items():
            spin=QSpinBox();spin.setRange(0,bound);spin.setSpecialValueText("NOT_PROVIDED")
            spin.valueChanged.connect(self._controls);self.limit_inputs[key]=spin;form.addRow(key,spin)
        layout.addLayout(form)
        self.tabs=QTabWidget();layout.addWidget(self.tabs,1)
        self.summary=table(["Поле metadata audit","Значение / предел интерпретации"])
        self.tabs.addTab(self.summary,"Сводка")
        self.ranges=table(["Range set index","Исходные dimension ranges","Selected index ranges","Cartesian count"])
        self.range_pages=RecordPages(self.ranges,render=lambda d:(d["range_set_index"],canonical(d["dimension_ranges"]),
            canonical(d["selected_index_ranges"]),str(d["cartesian_coordinate_count"])),
            inventory_note="Сохранённые half-open metadata ranges и исходный selector; не physical/pixel support.",
            empty_note="Range sets отсутствуют; acquired domain не установлен.")
        self.tabs.addTab(self.range_pages,"Диапазоны metadata")
        self.issues=table(["Тип diagnostic","Индекс diagnostic","Исходные координаты / refs JSON"])
        self.issue_pages=RecordPages(self.issues,render=lambda d:(d["kind"],d["ordinal"],canonical(d["value"])),
            inventory_note="Диагностические metadata-строки; порядок/повторы/нулевые индексы сохранены.",
            empty_note="Диагностических строк нет; null и [] различаются в сводке, это не pixel completeness.")
        self.tabs.addTab(self.issue_pages,"Повторы, пропуски и ограничения")
        raw_page=QWidget();raw_layout=QVBoxLayout(raw_page)
        self.full_button=QPushButton("Показать полный audit JSON без нового запроса")
        self.full_button.clicked.connect(self.show_full);raw_layout.addWidget(self.full_button)
        self.full_json=QPlainTextEdit();self.full_json.setReadOnly(True);raw_layout.addWidget(self.full_json)
        self.tabs.addTab(raw_page,"Полный audit JSON")
        self.diagnostics=QPlainTextEdit();self.diagnostics.setReadOnly(True);self.diagnostics.setMaximumHeight(120)
        layout.addWidget(self.diagnostics)
        self._controls()

    def _profile_changed(self,*_):
        if self.limits_profile.currentData()=="viewer-v1":
            for k,v in CENSUS_VIEWER_V1.items():self.limit_inputs[k].setValue(v)
        self._controls()

    def _controls(self,*_):
        valid=bool(self.limit_inputs) and all(v.value()>0 for v in self.limit_inputs.values())
        self.read_button.setEnabled(bool(self.current and self.report and valid and not self.busy and not self.closed))
        self.full_button.setEnabled(self.view is not None)
        self.limits_profile.setEnabled(not self.busy and not self.closed)
        for widget in self.limit_inputs.values():widget.setEnabled(not self.busy and not self.closed)
        self.range_pages.set_busy(self.busy);self.issue_pages.set_busy(self.busy)

    def cancel(self):
        self.active=None;self.busy=False;self.calls.discard_pending_reads()

    def bind_report(self,report,*,current):
        key=None
        if report is not None:
            data=report.report.to_dict();key=(data["artifact_id"],data["manifest_sha256"],data["payload_sha256"])
        if key!=self.key:
            self.cancel();self.key=key;self.view=None
            self.summary.setRowCount(0);self.range_pages.set_records((),reset=True);self.issue_pages.set_records((),reset=True)
            self.full_json.clear();self.diagnostics.clear()
            self.phase="NOT_REQUESTED" if key else "NOT_BOUND"
            self.state_label.setText("Metadata index audit ещё не запрошен; это не пустой индекс.")
        if not current:
            self.cancel()
            if self.view is not None:
                self.phase="HISTORICAL_CONTEXT"
                self.state_label.setText("Исторический metadata audit: текущий отчёт/контекст не подтверждён.")
            elif report is not None:
                self.phase="CONTEXT_UNCONFIRMED"
                self.state_label.setText("Контекст audit не подтверждён; чтение закрыто, значения NOT_PROVIDED.")
        self.report,self.current=report,current
        if report is None:self.source_label.clear();self.source_label.setToolTip("")
        else:
            source=report.source
            self.source_label.setText("Проект: "+source["project_id"]+"; файл: "+source["source_record"]["relative_path"]
                +"; source revision: "+source["source_record"]["id"])
            self.source_label.setToolTip("Artifact: "+key[0]+"\nManifest: "+key[1]+"\nPayload: "+key[2])
        self._controls()

    def read(self):
        self._controls()
        if not self.read_button.isEnabled():return
        report,artifact_id=self.report,self.key[0]
        namespace_id,fingerprint=self.namespace_id,self.fingerprint
        limits={k:v.value() for k,v in self.limit_inputs.items()}
        self.serial+=1;token=(self.serial,self.key)
        self.active,self.busy,self.phase=token,True,"LOADING"
        self.state_label.setText("Чтение metadata index audit из сохранённого отчёта…")
        self.diagnostics.clear();self._controls()
        def consume():
            attempt=CensusReadAttempt.create(report,namespace_id=namespace_id,fingerprint=fingerprint,limits=limits)
            return CensusPresentation.from_snapshot(
                self.client.read_native_index_census(artifact_id,attempt.request),attempt)
        self.calls.submit_latest(token,consume)

    def _done(self,token,view):
        if token!=self.active or token[1]!=self.key or not self.current or self.closed:return
        self.active,self.busy,self.view,self.phase=None,False,view,"RECORDED"
        data=view.view.to_dict()
        self.state_label.setText(data["environment_kind"]+" — сохранённый metadata index audit. "
            "Pixel coverage NOT_ESTABLISHED; geometry NOT_QUALIFIED; n NOT_INFERRED; source NOT_REVALIDATED.")
        fill(self.summary,view.summary_rows())
        self.summary.resizeRowsToContents()
        self.range_pages.set_records(tuple(CensusRow(canonical(row|dict(id="range-"+str(i))))
            for i,row in enumerate(data["range_sets"])),reset=True)
        self.issue_pages.set_records(tuple(CensusRow(canonical(row|dict(id="issue-"+str(i))))
            for i,row in enumerate(view.diagnostics())),reset=True)
        self.full_json.clear();self._controls()

    def _failed(self,token,error):
        if token!=self.active or token[1]!=self.key or self.closed:return
        self.active,self.busy=None,False;self.phase="HISTORICAL_ERROR" if self.view else "ERROR"
        self.state_label.setText("Новое чтение audit не подтверждено. "+
            ("Показан прежний исторический audit." if self.view else "Audit NOT_PROVIDED; не нулевой и не пустой."))
        error=ErrorPresentation.from_error(error)
        self.diagnostics.setPlainText(error.heading+"\n"+error.details);self._controls()

    def show_full(self):
        if self.view:self.full_json.setPlainText(self.view.view.data_json)

    def closeEvent(self,event):
        self.closed=True;self.cancel();self._controls();super().closeEvent(event)
