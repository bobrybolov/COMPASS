"""S15 explicit bounded full-member fetch and manual handoff; no automatic fetch or assembly."""
from dataclasses import dataclass
from hashlib import sha256
import math
import re
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget)
from compass_czi63x.contracts import canonical
from compass_czi63x.native_stored_window import NativeStoredWindowRequest
from .native_collection_client import CollectionHeaderReadResult, endpoint
from .native_member_byte_reader import originals
from .native_stored_window_panel import NativeStoredWindowPanel
from .foundation_client import ClientError
from .native_member_full_reader import NativeMemberFullReadResult
from .native_stored_window_supplier import NativeStoredWindowSupplier, FullMemberSupplyTicket
from .native_stored_window_presentation import (
    NativeStoredWindowPresentation, NativeStoredWindowFence, capacity)

FIELDS = (
    ("stored_x","Начало X, локальный индекс"),
    ("stored_y","Начало Y, локальный индекс"),
    ("width","Ширина по X"),
    ("height","Высота по Y"),
    ("max_member_bytes","Предел полного массива, байт"),
    ("max_window_bytes","Предел окна, байт"),
    ("max_visible_cells","Предел ячеек, не более 4096"),
    ("max_elapsed_seconds","Предел передачи и показа, секунд"),
)


def label(text):
    value = QLabel(text)
    value.setTextFormat(Qt.TextFormat.PlainText)
    value.setWordWrap(True)
    return value


@dataclass(frozen=True)
class WindowMemberHandoff:
    serial: int
    original: CollectionHeaderReadResult
    request: NativeStoredWindowRequest
    max_visible_cells: int
    max_elapsed_seconds: float


class NativeStoredWindowHandoff(QWidget):
    def __init__(self, client, *, current_original, current_receipt, selection_guard,
                 current_tab, monotonic, parent=None):
        super().__init__(parent)
        self.client = client
        self.read_original, self.read_receipt = current_original, current_receipt
        self.selection_guard, self.current_tab = selection_guard, current_tab
        self.clock = monotonic
        self.profile_getter = None
        self.serial = 0
        self.original = self.receipt = self.pending = self.frame = self.fence = None
        self.pending_fence = None
        self.supplier = self.supplier_ticket = None
        self.previous_full = self.previous_context = None
        self.last_error_code = None
        self.current = self.closed = False
        self.phase = "NO_PROOF"
        layout = QVBoxLayout(self)
        self.state_label = label("Нет явно переданного проверенного полного массива.")
        layout.addWidget(self.state_label)
        layout.addWidget(label("Сохранённые metadata не являются массивом. "
            "Получение запускается только кнопкой. Сборка и обработка не выполняются."))
        self.member = QComboBox()
        self.member.addItem("Участник не выбран", None)
        layout.addWidget(self.member)
        form = QFormLayout()
        self.fields = {}
        for name,title in FIELDS:
            edit = QLineEdit()
            edit.setPlaceholderText("Не задано")
            edit.setMaxLength(32)
            self.fields[name] = edit
            form.addRow(title,edit)
            edit.textChanged.connect(self._changed)
        layout.addLayout(form)
        self.member.currentIndexChanged.connect(self._changed)
        transport = QFormLayout()
        self.transport_fields = {}
        for name,title in (
                ("max_output_bytes","Предел полного ответа, байт (не более 4194304)"),
                ("max_transport_calls","Предел всех запросов чтения"),
                ("per_call_seconds","Предел одного запроса, секунд")):
            edit = QLineEdit()
            edit.setPlaceholderText("Не задано")
            edit.setMaxLength(32)
            self.transport_fields[name] = edit
            transport.addRow(title,edit)
            edit.textChanged.connect(self._changed)
        layout.addLayout(transport)
        self.fetch_button = QPushButton("Получить полный сохранённый массив")
        self.fetch_button.setEnabled(False)
        self.fetch_button.clicked.connect(self.fetch)
        layout.addWidget(self.fetch_button)
        self.cancel_button = QPushButton("Отменить получение массива")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_fetch)
        layout.addWidget(self.cancel_button)
        self.show_button = QPushButton("Показать выбранное сохранённое окно")
        self.show_button.setEnabled(False)
        self.show_button.clicked.connect(self.render)
        layout.addWidget(self.show_button)
        self.clear_button = QPushButton("Очистить массив и значения")
        self.clear_button.clicked.connect(self.clear)
        layout.addWidget(self.clear_button)
        self.values = NativeStoredWindowPanel()
        layout.addWidget(self.values)

    def _eligible(self):
        return (not self.closed and self.current and self.original is not None
            and self.read_original() is self.original and self.read_receipt() == self.receipt
            and self.selection_guard() is True and callable(self.profile_getter))

    def _profile(self):
        if not callable(self.profile_getter):
            raise ValueError("Current accepted profile is not supplied")
        return self.profile_getter()

    def _context_facts(self):
        if not self._eligible():
            raise ValueError("Current independent metadata receipt is unavailable")
        return dict(receipt=self.receipt,original=originals(self.read_original()),
            profile=self._profile().to_dict(),endpoint=endpoint(self.client),
            generation=self.client.snapshot_cache_info()["generation"],
            member=self.member.currentData(),
            fields={k:v.text() for k,v in self.fields.items()},
            transport_fields={k:v.text() for k,v in self.transport_fields.items()})

    def _key(self):
        return sha256(canonical(dict(serial=self.serial,**self._context_facts())).encode()).hexdigest()

    def _controls(self):
        try:
            enabled = self.frame is not None and self._eligible()
        except Exception:
            enabled = False
        self.show_button.setEnabled(enabled)
        try:
            provided = all(edit.text().strip() for edit in
                (*self.fields.values(),*self.transport_fields.values()))
            fetch = self.supplier is not None and self._eligible() and provided
        except Exception:
            fetch = False
        self.fetch_button.setEnabled(fetch is True)
        self.cancel_button.setEnabled(self.supplier_ticket is not None and not self.closed)

    def _retire(self, phase, message, *, keep_previous=False):
        self.serial += 1
        token = self.serial
        ticket,self.supplier_ticket = self.supplier_ticket,None
        if ticket is not None:
            ticket.cancel()
        if self.supplier is not None:
            self.supplier.discard_pending()
        if not keep_previous:
            self.previous_full = self.previous_context = None
        self.last_error_code = None
        self.pending = self.frame = self.fence = None
        self.pending_fence = None
        self.values.invalidate_context()
        if token == self.serial:
            self.phase = phase
            self.state_label.setText(message)
            self._controls()
        return token

    def _changed(self, *_):
        self._retire("NO_PROOF", "Выбор или параметры изменены. Получите или передайте полный массив заново.")

    def clear(self):
        self._retire("NO_PROOF", "Полный массив и значения очищены. Новое чтение не запущено.")

    def invalidate_original(self):
        self.original = self.receipt = None
        token = self._retire("NO_PROOF", "Текущие независимые metadata не подтверждены.")
        if token != self.serial:
            return token
        blocked = self.member.blockSignals(True)
        try:
            self.member.clear()
            self.member.addItem("Участник не выбран",None)
        finally:
            self.member.blockSignals(blocked)
        if token != self.serial:
            return token
        for field in (*self.fields.values(),*self.transport_fields.values()):
            blocked = field.blockSignals(True)
            try:
                field.clear()
            finally:
                field.blockSignals(blocked)
            if token != self.serial:
                return token
        return token

    def set_original(self, original, receipt):
        # Late metadata callbacks cannot erase or replace a newer selection.
        if (type(original) is not CollectionHeaderReadResult
                or self.read_original() is not original or self.read_receipt() != receipt):
            return False
        try:
            facts = originals(original)
        except Exception:
            self.invalidate_original()
            return False
        token = self.invalidate_original()
        if token != self.serial or self.closed or self.read_original() is not original or self.read_receipt() != receipt:
            return False
        self.original, self.receipt = original, receipt
        blocked = self.member.blockSignals(True)
        try:
            for i,member in enumerate(facts["stored_view"]["report"]["members"]):
                self.member.addItem("Участник "+str(i)+" · native "+
                    canonical(member["plane_metadata"]["selector"]),i)
                if token != self.serial:
                    return False
        finally:
            self.member.blockSignals(blocked)
        if token != self.serial:
            return False
        self.state_label.setText("Сведения выбраны. Полный независимый массив ещё не передан.")
        self.phase = "NO_PROOF"
        self._controls()
        return True

    def set_profile_getter(self, getter):
        if not callable(getter):
            raise TypeError("Pure current full SourceProfile getter required")
        self.profile_getter = getter
        self.clear()

    def set_current(self, current):
        was_current = self.current
        self.current = current is True
        if not self.current and (was_current or self.original is not None
                or self.pending is not None or self.frame is not None):
            self._retire("STALE", "Вкладка или контекст изменились. Полный массив и значения очищены.")
        self._controls()

    def _options(self):
        raw = {k:v.text().strip() for k,v in self.fields.items()}
        for key in raw:
            if key == "max_elapsed_seconds":
                if re.fullmatch(r"(0|[1-9][0-9]*)(\.[0-9]+)?",raw[key]) is None:
                    raise ValueError("Укажите явный конечный предел секунд.")
                raw[key] = float(raw[key])
                if not math.isfinite(raw[key]) or raw[key] <= 0:
                    raise ValueError("Предел секунд должен быть положительным.")
            else:
                if re.fullmatch(r"0|[1-9][0-9]*",raw[key]) is None:
                    raise ValueError("Все индексы и пределы задаются явно целыми числами.")
                raw[key] = int(raw[key])
        index = self.member.currentData()
        if type(index) is not int:
            raise ValueError("Явно выберите участника; отсутствие выбора не означает ноль.")
        request = NativeStoredWindowRequest.from_dict(dict(
            schema_version="native-stored-window-request/1",
            header_request=self.original.presentation.request.to_dict(),member_index=index,
            **{k:raw[k] for k in ("stored_x","stored_y","width","height",
                "max_member_bytes","max_window_bytes")}))
        capacity(raw["max_visible_cells"])
        return request,raw["max_visible_cells"],raw["max_elapsed_seconds"]

    def prepare_member_handoff(self):
        return self._prepare_member_handoff(keep_previous=False)

    def _prepare_member_handoff(self, *, keep_previous):
        """Reserve before external queued work. Starts no supplier or read operation."""
        token = self._retire("NO_PROOF", "Полный массив ещё не передан. Новое чтение не запущено.",
            keep_previous=keep_previous)
        try:
            if token != self.serial or not self._eligible():
                return None
            request,cells,elapsed = self._options()
            fence = NativeStoredWindowFence(client=self.client,original=self.original,
                request=request,max_visible_cells=cells,context_key_sha256=self._key(),
                current_context_key=self._key,current_original=self.read_original,
                current_profile=self._profile,selection_guard=self._eligible,
                monotonic=self.clock,max_elapsed_seconds=elapsed)
            if token != self.serial:
                return None
            result = WindowMemberHandoff(token,self.original,request,cells,elapsed)
            self.pending,self.pending_fence = result,fence
            return result
        except Exception as exc:
            if token == self.serial:
                self.phase = "ERROR"
                self.state_label.setText(getattr(exc,"message_ru",str(exc)))
                self._controls()
            return None

    def receive_full_member(self, token, member_view):
        if token is not self.pending or type(token) is not WindowMemberHandoff:
            return False
        try:
            if token.serial != self.serial:
                return False
            fence = self.pending_fence
            if type(fence) is not NativeStoredWindowFence:
                return False
            fence.guard()
            if token is not self.pending or token.serial != self.serial:
                return False
            frame = NativeStoredWindowPresentation.capture(original=token.original,
                request=token.request,member_view=member_view,max_visible_cells=token.max_visible_cells)
            fence.guard(frame)
            if token is not self.pending or token.serial != self.serial:
                return False
            self.pending = self.pending_fence = None
            self.frame,self.fence = frame,fence
            self.phase = "FULL_PROOF_READY"
            self.state_label.setText("Полный массив проверен. Для таблицы нажмите «Показать». "
                "Текущий CZI не перепроверен.")
            self._controls()
            return True
        except Exception as exc:
            if token.serial == self.serial:
                self._retire("STALE",getattr(exc,"message_ru","Полный массив или контекст не подтверждены."))
            return False

    def render(self):
        token = self.serial
        if self.frame is None or self.fence is None:
            return False
        ok = self.values.show_presentation(self.frame,fence=self.fence)
        if token != self.serial:
            return False
        if ok:
            self.phase = "READY"
            self.state_label.setText("Показано локальное сохранённое окно. Калибровка не определена.")
        else:
            self._retire("STALE","Контекст изменился или время истекло. Значения очищены.")
        self._controls()
        return ok


    def set_supplier(self, supplier):
        if type(supplier) is not NativeStoredWindowSupplier:
            raise TypeError("A bounded native complete-member supplier is required")
        if self.supplier is not None:
            raise ValueError("Supplier replacement requires an explicit new panel")
        self.supplier = supplier
        supplier.done.connect(self._supplier_done)
        supplier.failed.connect(self._supplier_failed)
        self._controls()

    def _transport_options(self):
        raw = {key:edit.text().strip() for key,edit in self.transport_fields.items()}
        values = {}
        for key in ("max_output_bytes","max_transport_calls"):
            if re.fullmatch(r"0|[1-9][0-9]*",raw[key]) is None:
                raise ValueError("Заполните все пределы полного чтения явно целыми числами.")
            values[key] = int(raw[key])
        seconds = raw["per_call_seconds"]
        if re.fullmatch(r"(0|[1-9][0-9]*)(\.[0-9]+)?",seconds) is None:
            raise ValueError("Задайте явное конечное время одного запроса.")
        values["per_call_seconds"] = float(seconds)
        return values

    def _cache_key(self):
        facts = self._context_facts()
        return sha256(canonical(facts).encode()).hexdigest()

    def _supplier_is_current(self, ticket):
        if (self.closed or ticket is not self.supplier_ticket or not ticket.current()
                or ticket.handoff is not self.pending or ticket.handoff.serial != self.serial):
            return False
        key = self._key()
        return (ticket is self.supplier_ticket and ticket.current()
            and ticket.handoff is self.pending and ticket.handoff.serial == self.serial
            and key == ticket.context_key)

    def fetch(self):
        if self.supplier is None or self.closed:
            return False
        handoff = self._prepare_member_handoff(keep_previous=True)
        if handoff is None:
            return False
        try:
            ticket = FullMemberSupplyTicket.capture(handoff=handoff,
                context_key=self._key(),**self._transport_options())
            if handoff is not self.pending or handoff.serial != self.serial:
                ticket.cancel()
                return False
            cache_key = self._cache_key()
            previous = self.previous_full
            if previous is not None:
                previous = previous.validated()
                if (self.previous_context != cache_key
                        or previous.presentation.attempt.original is not handoff.original
                        or previous.presentation.attempt.key != ticket.attempt.key):
                    previous = None
            if handoff is not self.pending or handoff.serial != self.serial:
                ticket.cancel()
                return False
            if previous is None:
                self.previous_full = self.previous_context = None
            self.supplier_ticket = ticket
            self.phase = "READING"
            self.state_label.setText("Получается один полный сохранённый массив. Значения пока не показаны.")
            self._controls()
            if not self._supplier_is_current(ticket):
                if ticket is self.supplier_ticket:
                    self._supplier_failed(ticket,ClientError("UI_FULL_WINDOW_STALE","Контекст изменился.",status=409))
                ticket.cancel()
                return False
            self.supplier.submit(ticket,monotonic=self.clock,previous=previous)
            return True
        except Exception as error:
            if handoff.serial == self.serial and handoff is self.pending:
                self._fetch_failure(error)
            return False

    def cancel_fetch(self):
        if self.supplier_ticket is not None:
            self._retire("NO_PROOF","Отмена получения запрошена. Поздние данные показаны не будут.")

    def _fetch_failure(self, error):
        code,status = getattr(error,"code","UI_FULL_WINDOW_INPUT"),getattr(error,"status",None)
        stale = ("CHANGED" in code or "STALE" in code or "CANCEL" in code
            or code in {"UI_BYTE_ELAPSED_LIMIT","UI_BYTE_HARD_DEADLINE","UI_BYTE_PER_CALL_LIMIT"})
        if status == 413:
            message = "Полный ответ или массив не поместился в заданный предел. Предел не увеличен."
        elif status in {401,403}:
            message = "Доступ к локальному сервису не подтверждён. Значения не показаны."
        elif status in {404,410}:
            message = "Сохранённый массив недоступен. Это не пустой результат и не ноль."
        elif status == 415 or "UNSUPPORTED" in code:
            message = "Этот формат или режим чтения не поддерживается. Значения не показаны."
        elif stale:
            message = "Выбор, источник, контекст или время изменились. Поздние данные не приняты."
        elif code == "UI_BYTE_CALL_BUDGET":
            message = "Заданный предел запросов исчерпан. Повторное получение не запущено."
        elif isinstance(error,ValueError):
            message = str(error)
        else:
            message = "Полный массив не подтверждён. Проверьте явные параметры и доступность сервиса."
        token = self._retire("STALE" if stale else "ERROR",message)
        if token == self.serial:
            self.last_error_code = code

    def _supplier_done(self, ticket, result):
        if ticket is not self.supplier_ticket or self.closed:
            return
        try:
            if not self._supplier_is_current(ticket):
                raise ClientError("UI_FULL_WINDOW_STALE","Контекст изменился.",status=409)
            if type(result) is not NativeMemberFullReadResult:
                raise TypeError("Independent typed full result required")
            result = result.validated()
            if (result.presentation.attempt.original is not ticket.attempt.original
                    or result.presentation.attempt.key != ticket.attempt.key
                    or not self._supplier_is_current(ticket)):
                raise ClientError("UI_FULL_WINDOW_STALE","Независимый полный ответ изменился.",status=409)
            # The worker has actually returned; release only this ticket before GUI handoff.
            self.supplier_ticket = None
            accepted = self.receive_full_member(ticket.handoff,result.presentation.member_view)
            if ticket.handoff.serial != self.serial or self.supplier_ticket is not None:
                return
            if not accepted:
                self._retire("STALE","Полный массив или текущий контекст не подтверждены.")
                return
            key = self._cache_key()
            if ticket.handoff.serial == self.serial and self.frame is not None:
                self.previous_full,self.previous_context = result,key
            self._controls()
        except Exception as error:
            if (ticket is self.supplier_ticket
                    or ticket.handoff.serial == self.serial and self.supplier_ticket is None):
                self._fetch_failure(error)

    def _supplier_failed(self, ticket, error):
        if ticket is self.supplier_ticket and not self.closed:
            self._fetch_failure(error)

    def recheck_context(self):
        if self.frame is None or self.fence is None:
            return False
        try:
            self.fence.guard(self.frame)
            return True
        except Exception:
            self._retire("STALE","Контекст изменился. Полный массив и значения очищены.")
            return False

    def hideEvent(self,event):
        self.set_current(False)
        super().hideEvent(event)

    def showEvent(self,event):
        self.set_current(self.current_tab() is True)
        super().showEvent(event)

    def closeEvent(self,event):
        self.closed = True
        self.invalidate_original()
        self.profile_getter = None
        super().closeEvent(event)
