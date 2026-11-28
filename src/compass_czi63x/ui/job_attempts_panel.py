"""Explicit S10 recorded attempts and start-time caps; no control or OS operations."""
import json
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLineEdit, QPlainTextEdit,
    QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from .async_calls import AsyncCalls
from .attempt_presentation import AttemptRead, AttemptPagePresentation
from .error_presentation import ErrorPresentation
from .foundation_client import ClientError
from .platform_panel import label


def table(headers):
    value = QTableWidget(0, len(headers))
    value.setHorizontalHeaderLabels(headers)
    value.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    value.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    value.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    value.horizontalHeader().setStretchLastSection(True)
    return value


def fill(widget, rows):
    widget.setRowCount(len(rows))
    for r, values in enumerate(rows):
        for c, text in enumerate(values):
            item = QTableWidgetItem(str(text))
            item.setToolTip(str(text))
            widget.setItem(r, c, item)
    widget.resizeColumnsToContents()
    for c in range(widget.columnCount()):
        widget.setColumnWidth(c, min(widget.columnWidth(c), 600))
    widget.resizeRowsToContents()


class JobAttemptsPanel(QWidget):
    def __init__(self, client, parent=None):
        super().__init__(parent)
        self.client = client
        self.detail = self.key = self.view = self.active = None
        self.current = self.busy = self.closed = False
        self.serial = 0
        self.phase = "NOT_BOUND"
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        self.state_label = label("Попытки ещё не прочитаны; это не пустая история.")
        self.context_label = label()
        self.page_label = label()
        for widget in (self.state_label, self.context_label, self.page_label):
            layout.addWidget(widget)
        layout.addWidget(label(
            "Записи попыток и caps при START_CONFIRMATION. Текущее присутствие/ограничения/свежесть источника "
            "NOT_REVALIDATED. LOST без terminal receipt — UNKNOWN. Записанный outcome не доказывает артефакт или науку."))
        bar = QHBoxLayout()
        bar.addWidget(label("После fencing token"))
        self.cursor_input = QLineEdit("0")
        self.cursor_input.setMaxLength(2**31-1)
        bar.addWidget(self.cursor_input)
        bar.addWidget(label("Записей на странице (1–100)"))
        self.limit_input = QSpinBox()
        self.limit_input.setRange(1,100)
        self.limit_input.setValue(10)
        bar.addWidget(self.limit_input)
        self.read_button = QPushButton("Прочитать страницу попыток")
        self.read_button.clicked.connect(self.read)
        bar.addWidget(self.read_button)
        self.next_button = QPushButton("Следующая страница — явно")
        self.next_button.clicked.connect(self.next_page)
        bar.addWidget(self.next_button)
        layout.addLayout(bar)
        self.cursor_error=label();layout.addWidget(self.cursor_error)
        self.records = table(["Fence","Attempt","Записанное состояние","Старт подтверждён",
            "Admission mode","Caps status","Exit code","Reported outcome","Причина"])
        self.records.itemSelectionChanged.connect(self._selected)
        layout.addWidget(self.records,2)
        self.tabs = QTabWidget()
        self.details_table = table(["Поле","Записанное значение / предел интерпретации"])
        self.tabs.addTab(self.details_table,"Сведения попытки")
        self.raw = QPlainTextEdit()
        self.raw.setReadOnly(True)
        self.tabs.addTab(self.raw,"Полная записанная попытка")
        layout.addWidget(self.tabs,3)
        self.diagnostics = QPlainTextEdit()
        self.diagnostics.setReadOnly(True)
        self.diagnostics.setMaximumHeight(120)
        layout.addWidget(self.diagnostics)
        self.cursor_input.textChanged.connect(self._controls)
        self._controls()

    def _valid_cursor(self):
        text = self.cursor_input.text()
        return bool(text and len(text)<=19 and text.isascii() and text.isdecimal() and int(text)<=2**63-1)

    def _controls(self, *_):
        self.cursor_error.setText("Курсор недопустим [UI_INVALID_ATTEMPT_CURSOR]: 0…9223372036854775807, не более19 ASCII-цифр; ввод сохранён целиком."
            if self.cursor_input.text() and not self._valid_cursor() else "")
        allowed = bool(self.detail is not None and self.current and not self.busy and not self.closed)
        self.read_button.setEnabled(allowed and self._valid_cursor())
        self.next_button.setEnabled(bool(allowed and self._valid_cursor() and self.view is not None
            and self.phase=="RECORDED" and self.view.page.to_dict()["has_more"]))
        self.cursor_input.setEnabled(not self.busy and not self.closed)
        self.limit_input.setEnabled(not self.busy and not self.closed)

    def cancel(self):
        self.active = None
        self.busy = False
        self.calls.discard_pending_reads()

    def _clear_values(self):
        self.view = None
        self.records.clearSelection()
        self.records.setRowCount(0)
        self.details_table.setRowCount(0)
        self.raw.clear()
        self.page_label.clear()
        self.diagnostics.clear()

    def begin_job(self, job_id):
        self.cancel()
        if self.key is None or self.key[0] != job_id:
            self._clear_values()
            self.key = None
        self.detail, self.current = None, False
        if self.view is not None:
            self.phase = "HISTORICAL_PARENT"
            self.state_label.setText("Историческая страница попыток; текущий job/spec перечитывается.")
        else:
            self.phase = "NOT_BOUND"
            self.state_label.setText("Попытки ещё не прочитаны; это не пустая история.")
            self.context_label.clear()
        self._controls()

    def bind_detail(self, detail, *, current):
        if detail is None:
            self.current = False
            self.cancel()
            self._controls()
            return
        spec = detail.spec.to_dict()
        key = (spec["id"], detail.record.to_dict()["task_spec_sha256"],
               spec["namespace_id"],spec["source_fingerprint"],spec["environment_kind"])
        if key != self.key:
            self.cancel()
            self._clear_values()
            self.key = key
            self.cursor_input.setText("0")
            self.phase = "NOT_REQUESTED"
            self.state_label.setText("Попытки текущего job/spec ещё не запрошены [NOT_PROVIDED].")
        if not current:
            self.cancel()
            if self.view is not None:
                self.phase = "HISTORICAL_PARENT"
                self.state_label.setText("Историческая страница; текущий родитель не подтверждён. Новое чтение закрыто.")
        self.detail, self.current = detail, current
        self.context_label.setText("Job: " + key[0] + "; namespace: " + key[2] + "; среда: " + key[4])
        self.context_label.setToolTip("Task SHA256: " + key[1] + "\nSource fingerprint: " + key[3])
        self._controls()

    def read(self):
        self._controls()
        if not self.read_button.isEnabled():
            return
        request = AttemptRead.create(self.detail,after_fence=int(self.cursor_input.text()),
                                     limit=self.limit_input.value())
        self.serial += 1
        token = (self.serial,self.key,request.after_fence,request.limit)
        self.active,self.busy,self.phase = token,True,"LOADING"
        self.state_label.setText("Чтение одной ограниченной страницы записанных попыток…")
        self.diagnostics.clear()
        self._controls()
        self.calls.submit_latest(token,lambda:AttemptPagePresentation.from_snapshot(
            self.client.snapshot(request.path,force=True),request))

    def next_page(self):
        self._controls()
        if not self.next_button.isEnabled():
            return
        cursor = self.view.page.to_dict()["next_after_fence"]
        self.cursor_input.setText(str(cursor))
        self.read()

    def _done(self, token, view):
        if token!=self.active or token[1]!=self.key or not self.current or self.closed:
            return
        old_id = self.selected_id()
        self.active,self.busy,self.view,self.phase = None,False,view,"RECORDED"
        data = view.page.to_dict()
        fill(self.records,view.rows())
        for i,row in enumerate(data["attempts"]):
            self.records.item(i,0).setData(Qt.ItemDataRole.UserRole,row["attempt_id"])
        self.records.clearSelection()
        self.details_table.setRowCount(0);self.raw.clear()
        if old_id is not None:
            ids = [r["attempt_id"] for r in data["attempts"]]
            if old_id in ids:self.records.selectRow(ids.index(old_id))
        pointer = data["current_attempt_id"] if data["current_attempt_id"] is not None else "NOT_PROVIDED"
        self.page_label.setText(f"Namespace: {data['environment_kind']}; после fence {data['after_fence']}; "
            f"получено {len(data['attempts'])}, лимит {data['limit']}; has_more={data['has_more']}. "
            f"Записанный указатель current attempt: {pointer}. Это не вся история или текущее присутствие.")
        environment_label = {
            "SYNTHETIC": "SYNTHETIC — тестовые записи потребителя; ",
            "DOCUMENT_ONLY": "DOCUMENT_ONLY — документальные административные записи; ",
            "REAL": "REAL — записанная страница попыток; ",
        }[data["environment_kind"]]
        self.state_label.setText(environment_label +
            ("на странице нет записей; это не отсутствие попыток вне страницы." if not data["attempts"]
             else "caps только при подтверждении старта; текущая проверка не выполнялась."))
        self._controls()

    def selected_id(self):
        row = self.records.currentRow()
        item = self.records.item(row,0) if row>=0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _selected(self):
        aid = self.selected_id()
        value = self.view.selected(aid) if self.view is not None and aid is not None else None
        if value is None:
            self.details_table.setRowCount(0);self.raw.clear()
            return
        fill(self.details_table,self.view.details(aid))
        self.raw.setPlainText(json.dumps(value,ensure_ascii=True,indent=2,allow_nan=False))

    def _failed(self, token, error):
        if token!=self.active or token[1]!=self.key or self.closed:
            return
        self.active,self.busy = None,False
        self.phase = "HISTORICAL_ERROR" if self.view else "ERROR"
        self.state_label.setText("Чтение попыток не подтверждено. " +
            ("Показана прежняя историческая страница." if self.view else "История NOT_PROVIDED; это не ноль попыток."))
        error = ErrorPresentation.from_error(error)
        self.diagnostics.setPlainText(error.heading+"\n"+error.details)
        self._controls()

    def closeEvent(self,event):
        self.closed=True
        self.cancel()
        self._controls()
        super().closeEvent(event)
