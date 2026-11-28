"""Read-only source registration and historical read-at-capture facets."""
from html import escape
import json
from PySide6.QtWidgets import QWidget,QVBoxLayout,QPushButton
from PySide6.QtCore import Signal
from compass_czi63x.contracts import canonical
from .foundation_client import ClientError
from .platform_panel import label
from .source_inventory import SourceInventoryView


class SourceDeclarationCard(QWidget):
    receiptRequested = Signal(str,str)
    def __init__(self,parent=None):
        super().__init__(parent)
        layout=QVBoxLayout(self);layout.setContentsMargins(0,0,0,0)
        self.state_label,self.path_label,self.size_label,self.evidence_label=label(),label(),label(),label()
        for item in (self.state_label,self.path_label,self.size_label,self.evidence_label):layout.addWidget(item)
        self.receipt_button=QPushButton("Проверить квитанцию чтения")
        self.receipt_button.clicked.connect(self.request_receipt)
        layout.addWidget(self.receipt_button)
        self.clear()

    def clear(self):
        self.phase="NOT_SELECTED";self.original_json=None
        self.receipt_button.setEnabled(False)
        self.state_label.setText("Выберите запись источника, чтобы увидеть её описание.")
        self.path_label.clear();self.size_label.clear();self.evidence_label.clear()
        for item in (self.state_label,self.path_label,self.size_label,self.evidence_label):item.setToolTip("")

    def bind(self,view,record,*,project_id,confirmed):
        self.clear()
        if view is None or record is None:return
        try:
            if not isinstance(view,SourceInventoryView):
                raise ClientError("UI_SOURCE_DECLARATION_SCOPE","Нужен подтверждённый inventory.")
            checked=SourceInventoryView.parse(view.snapshot,project_id=project_id,
                environment_kind=view.snapshot.environment_kind)
            raw=record.to_dict()
            if raw not in [item.to_dict() for item in checked.sources]:
                raise ClientError("UI_SOURCE_DECLARATION_SCOPE","Запись не принадлежит этому snapshot.")
        except (ClientError,ValueError,TypeError,AttributeError):
            self.phase="SCOPE_NOT_CONFIRMED"
            self.state_label.setText("Связь выбранной записи с проектом не подтверждена. Обновите список.")
            return
        verified=raw["read_status"]=="VERIFIED"
        self.phase=("VERIFIED_AT_CAPTURE" if verified else "DECLARED") if confirmed else "HISTORICAL"
        self.original_json=canonical(dict(project_id=project_id,
            environment_kind=view.snapshot.environment_kind,registry_revision=view.snapshot.revision,
            source_manifest_revision=view.snapshot.data["source_manifest_revision"],source=raw,
            read_verification=checked.snapshot.data["read_verification"],record_read_status=raw["read_status"],
            raw_freshness="NOT_REVALIDATED",scientific_execution="NOT_RUN",
            read_receipt_integrity="NOT_REAUDITED_BY_UI_ID_DISPLAY",registration_confirmed=bool(confirmed)))
        marker="Тестовая запись (SYNTHETIC). " if raw["environment_kind"]=="SYNTHETIC" else ""
        evidence=("Чтение при capture [VERIFIED]; current freshness NOT_REVALIDATED."
            if verified else "Запись ["+raw["read_status"]+"]; чтение при capture не подтверждено.")
        self.state_label.setText(marker+("Регистрация подтверждена текущим snapshot. " if confirmed else
            "Показана прежняя запись источника; обновление не подтверждено. ")+evidence)
        self.path_label.setText("Путь по регистрации: "+raw["relative_path"])
        amount="не предоставлен" if raw["size_bytes"] is None else str(raw["size_bytes"])+" байт"
        self.size_label.setText(("При capture размер: " if verified else "Заявленный размер: ")+amount
            +"; mtime_ns: "+canonical(raw["mtime_ns"])+". "
            +"Содержимое, каналы и геометрия этой карточкой не проверялись; science NOT_RUN.")
        self.evidence_label.setText(("Записано при capture" if verified else "Заявлено/сообщено без verified proof")
            +": reader "+canonical(raw["reader"])+"\nSHA256: "+canonical(raw["content_sha256"])
            +"; read receipt ID: "+canonical(raw["read_receipt_id"])+"; reason: "+canonical(raw["reason_code"])
            +"\nОтображение ID не повторяет аудит receipt. Переход к квитанции требует полного независимо сохранённого исходного запроса.")
        self.receipt_button.setEnabled(bool(confirmed and verified and raw["read_receipt_id"] is not None))
        tooltip="<pre>"+escape(json.dumps(json.loads(self.original_json),ensure_ascii=False,indent=2))+"</pre>"
        for item in (self.state_label,self.path_label,self.size_label,self.evidence_label):item.setToolTip(tooltip)


    def request_receipt(self):
        if not self.receipt_button.isEnabled() or self.original_json is None:return
        data=json.loads(self.original_json);raw=data["source"]
        if data["registration_confirmed"] is True and raw["read_status"]=="VERIFIED" and raw["read_receipt_id"] is not None:
            self.receiptRequested.emit(raw["id"],raw["read_receipt_id"])
