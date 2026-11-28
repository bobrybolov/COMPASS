"""Embeddable T01/S15 PySide6 source/decision panel.

Uses the accepted local compass.source-profile/1 reader. HTTP/router/events are
not implemented here. The widget performs no scientific work or file mutation.
"""
from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget,
    QVBoxLayout, QWidget,
)

from .source_profile import (
    NOTICE_RU, ProfilePhase, ProfileRequests, SourceProfileView,
    read_source_profile,
)

_PHASE_RU = {
    ProfilePhase.IDLE: "Профиль ещё не загружен",
    ProfilePhase.LOADING: "Загрузка и проверка источников…",
    ProfilePhase.LOADED: "Профиль документов загружен",
    ProfilePhase.BLOCKED: "Загрузка заблокирована",
    ProfilePhase.ERROR: "Ошибка загрузки",
}
_ERROR_RU = {
    "SOURCE_FINGERPRINT_MISMATCH": "Источник не соответствует явно выбранной версии проекта.",
    "PROJECT_ID_MISMATCH": "Профиль относится к другому проекту.",
    "SOURCE_HASH_MISMATCH": "Содержимое источника не совпадает с закреплённым SHA-256.",
    "STALE_PROTOCOL_REFERENCE": "Запрошена историческая редакция. Нужен явный выбор текущей версии.",
    "UNSUPPORTED_SOURCE_SCHEMA": "Версия контракта профиля не поддерживается.",
    "UNSAFE_SOURCE_LINK": "Ссылка выходит за разрешённый каталог проекта.",
    "SOURCE_LINK_UNAVAILABLE": "Файл источника недоступен.",
    "SOURCE_UNAVAILABLE": "Не удалось прочитать зарегистрированный источник.",
    "INVALID_SOURCE_PROFILE": "В профиле отсутствует обязательное поле или нарушен контракт.",
    "INVALID_SOURCE_EVIDENCE": "Профиль документов не может подтверждать научное выполнение.",
}


class _ReadSignals(QObject):
    completed = Signal(int, object)
    failed = Signal(int, str, str)


class _ReadProfile(QRunnable):
    def __init__(self, request_id: int, reader: Callable[[], SourceProfileView]):
        super().__init__()
        self.request_id, self.reader = request_id, reader
        self.signals = _ReadSignals()

    @Slot()
    def run(self):
        try:
            view = self.reader()
            if not isinstance(view, SourceProfileView):
                raise TypeError("Reader must return SourceProfileView")
        except Exception as exc:
            code = getattr(exc, "code", "SOURCE_PROFILE_READ_ERROR")
            message = _ERROR_RU.get(code, "Не удалось загрузить профиль. Подробности доступны ниже.")
            detail = getattr(exc, "detail", str(exc))
            self.signals.failed.emit(self.request_id, code, f"{message}\n{detail}")
        else:
            self.signals.completed.emit(self.request_id, view)


def _label(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


class SourceProfilePanel(QWidget):
    """Read-only provenance component; does not introduce a second app shell.

    The containing shell passes explicit project/source pins. It can preserve its
    navigation context because this widget neither owns nor changes that context.
    A supplied reader is for contract tests or an accepted future client adapter.
    """
    profileLoaded = Signal(object)
    sourceOpened = Signal(str)
    readFailed = Signal(str)

    def __init__(self, root: Path, *, expected_fingerprint: str,
                 expected_project_id: str, parent: QWidget | None = None,
                 reader: Callable[[], SourceProfileView] | None = None,
                 opener: Callable[[Path], bool] | None = None,
                 synthetic: bool = False, autoload: bool = True):
        super().__init__(parent)
        self.setObjectName("sourceProfilePanel")
        self._root = Path(root)
        self._fingerprint, self._project_id = expected_fingerprint, expected_project_id
        self._reader = reader or partial(
            read_source_profile, self._root, expected_fingerprint=expected_fingerprint,
            expected_project_id=expected_project_id)
        self._opener = opener or (
            lambda path: QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))))
        self._requests = ProfileRequests()
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._workers: dict[int, _ReadProfile] = {}

        layout = QVBoxLayout(self)
        layout.addWidget(_label("Источники и научные решения"))
        self.notice = _label(
            "Тестовые данные интерфейса — научный расчёт не выполнялся (SYNTHETIC)."
            if synthetic else NOTICE_RU)
        self.notice.setObjectName("sourceEvidenceNotice")
        layout.addWidget(self.notice)
        self.identity_label = _label(
            f"Проект: {expected_project_id}\nВыбранный source fingerprint: {expected_fingerprint}")
        self.identity_label.setObjectName("sourceIdentity")
        layout.addWidget(self.identity_label)
        self.state_label = _label()
        self.state_label.setObjectName("sourceLoadState")
        layout.addWidget(self.state_label)
        self.last_confirmed_label = _label()
        layout.addWidget(self.last_confirmed_label)

        toolbar = QHBoxLayout()
        self.filter_edit = QLineEdit()
        self.filter_edit.setObjectName("sourceFilter")
        self.filter_edit.setPlaceholderText("Фильтр источников по ID, названию, версии или статусу")
        self.filter_edit.setAccessibleName("Фильтр источников")
        self.filter_edit.textChanged.connect(self._filter_sources)
        toolbar.addWidget(self.filter_edit, 1)
        self.refresh_button = QPushButton("Обновить профиль")
        self.refresh_button.setObjectName("refreshSourceProfile")
        self.refresh_button.clicked.connect(self.refresh)
        toolbar.addWidget(self.refresh_button)
        self.open_json_button = QPushButton("Открыть JSON")
        self.open_json_button.setObjectName("openSourceJson")
        self.open_json_button.clicked.connect(lambda: self.open_selected_source(html=False))
        toolbar.addWidget(self.open_json_button)
        self.open_html_button = QPushButton("Открыть HTML")
        self.open_html_button.setObjectName("openSourceHtml")
        self.open_html_button.clicked.connect(lambda: self.open_selected_source(html=True))
        toolbar.addWidget(self.open_html_button)
        layout.addLayout(toolbar)

        splitter = QSplitter(Qt.Orientation.Vertical)
        self.tabs = QTabWidget()
        self.protocol_table = self._table(
            ["ID", "Протокол", "Редакция", "Статус документа", "Научный статус", "Выполнение", "Требования"])
        self.decisions_table = self._table(
            ["ID", "Раздел", "Статус / полномочие", "Решение", "Протоколы", "Задачи / требования"])
        self.questions_table = self._table(
            ["ID", "Статус", "Разрешён", "Недостающий вход", "Задачи"])
        self.rules_table = self._table(["ID", "Уточнение области действия"])
        self.inputs_table = self._table(["Путь", "SHA-256"])
        self.protocol_table.setObjectName("protocolSources")
        self.decisions_table.setObjectName("sourceDecisions")
        self.questions_table.setObjectName("sourceOpenQuestions")
        for table, title in [
            (self.protocol_table, "Источники"), (self.decisions_table, "Решения и уточнения"),
            (self.questions_table, "Научные вопросы"), (self.rules_table, "Правила интеграции"),
            (self.inputs_table, "Входы профиля"),
        ]:
            self.tabs.addTab(table, title)
            table.itemSelectionChanged.connect(lambda selected=table: self._show_details(selected))
        self.tabs.currentChanged.connect(self._tab_changed)
        splitter.addWidget(self.tabs)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setObjectName("sourceDetails")
        self.details.setPlaceholderText("Выберите источник, решение или вопрос.")
        splitter.addWidget(self.details)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)
        self._render_state()
        if autoload:
            QTimer.singleShot(0, self.refresh)

    @staticmethod
    def _table(headers: list[str]) -> QTableWidget:
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.horizontalHeader().setStretchLastSection(True)
        table.verticalHeader().setVisible(False)
        return table

    @property
    def state(self):
        return self._requests.state

    @Slot()
    def refresh(self):
        request_id = self._requests.begin()
        self._render_state()
        worker = _ReadProfile(request_id, self._reader)
        worker.signals.completed.connect(self._completed)
        worker.signals.failed.connect(self._failed)
        self._workers[request_id] = worker
        self._pool.start(worker)

    @Slot(int, object)
    def _completed(self, request_id: int, profile: SourceProfileView):
        self._workers.pop(request_id, None)
        # An injected/future client must obey the same explicit context as the local loader.
        if (profile.project_id != self._project_id or
                profile.source_fingerprint != self._fingerprint or
                profile.root != self._root.resolve()):
            self._failed(request_id, "PROJECT_ID_MISMATCH", "Ответ относится к другому контексту.")
            return
        if not self._requests.complete(request_id, profile):
            return
        self._render_profile(profile)
        self._render_state()
        self.profileLoaded.emit(profile)

    @Slot(int, str, str)
    def _failed(self, request_id: int, code: str, reason: str):
        self._workers.pop(request_id, None)
        if self._requests.fail(request_id, code=code, reason_ru=reason):
            self._render_state()
            self.readFailed.emit(code)

    def _render_state(self):
        state = self.state
        reason = f"\n{state.reason_code}: {state.reason_ru}" if state.reason_code else ""
        self.state_label.setText(_PHASE_RU[state.phase] + reason)
        historical = state.profile is not None and state.phase != ProfilePhase.LOADED
        self.last_confirmed_label.setText(
            "Показан последний подтверждённый профиль; текущая загрузка не подтверждена."
            if historical else "")
        self.refresh_button.setEnabled(state.phase != ProfilePhase.LOADING)
        self._update_source_buttons()

    @staticmethod
    def _fill(table, rows):
        table.blockSignals(True)
        table.setRowCount(len(rows))
        for index, (values, identity, details) in enumerate(rows):
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, identity)
                    item.setData(Qt.ItemDataRole.UserRole + 1, details)
                table.setItem(index, column, item)
        table.blockSignals(False)

    def _render_profile(self, profile):
        selected = self._selected_source_id()
        scroll = self.protocol_table.verticalScrollBar().value()
        self.identity_label.setText(
            f"Проект: {profile.project_id}\nSource fingerprint: {profile.source_fingerprint}"
            f"\nSHA-256 профиля: {profile.profile_sha256}\nСвидетельство: SOURCE_PROFILE; расчёты: NOT_RUN")
        protocol_rows = []
        for p in profile.protocols:
            details = (
                f"{p.source_id} — {p.title_ru}\nПротокол: {p.protocol_id}\nРедакция: {p.revision}"
                f"\nДокумент: {p.document_status.text}\nНаучный статус: {p.scientific_status.text}"
                f"\nВыполнение: {p.execution_status.text}\nJSON: {p.path}\nHTML: {p.html_path}"
                f"\nSHA-256: {p.sha256}\nТребования: {', '.join(p.requirement_ids)}"
                f"\nОснование: {p.authority_note}")
            protocol_rows.append((
                [p.source_id, p.title_ru, p.revision, p.document_status.text,
                 p.scientific_status.text, p.execution_status.text, ", ".join(p.requirement_ids)],
                p.source_id, details))
        self._fill(self.protocol_table, protocol_rows)
        decisions = []
        for group, rows in [("Решение владельца", profile.accepted_decisions),
                            ("Уточнение / предложение", profile.scoped_decisions)]:
            for d in rows:
                decisions.append(([d.id, group, d.status.text, d.text,
                                   ", ".join(d.protocol_ids), ", ".join(d.task_ids + d.requirement_ids)],
                                  d.id, d.details_json))
        self._fill(self.decisions_table, decisions)
        self._fill(self.questions_table, [
            ([q.id, q.status.text, "Да" if q.resolved else "Нет", q.missing, ", ".join(q.task_ids)],
             q.id, f"{q.id}\n{q.status.text}\nРазрешён: {'Да' if q.resolved else 'Нет'}"
             f"\nПредложение: {q.proposal}\nНе хватает: {q.missing}"
             f"\nОтветственный и независимая работа: {q.next_action}\nГраница: {q.boundary}")
            for q in profile.open_questions])
        self._fill(self.rules_table, [
            ([r.id, r.title_ru], r.id, r.text) for r in profile.integration_rules])
        self._fill(self.inputs_table, [
            ([path, checksum], path, f"{path}\nSHA-256: {checksum}")
            for path, checksum in profile.input_hashes])
        self._filter_sources(self.filter_edit.text())
        for index, p in enumerate(profile.protocols):
            if p.source_id == selected:
                self.protocol_table.selectRow(index)
                break
        self.protocol_table.verticalScrollBar().setValue(scroll)
        self._tab_changed(self.tabs.currentIndex())

    def _selected_source_id(self):
        row = self.protocol_table.currentRow()
        item = self.protocol_table.item(row, 0) if row >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    @Slot(str)
    def _filter_sources(self, text):
        needle = text.casefold().strip()
        for row in range(self.protocol_table.rowCount()):
            content = " ".join(self.protocol_table.item(row, c).text()
                               for c in range(self.protocol_table.columnCount()))
            self.protocol_table.setRowHidden(row, bool(needle and needle not in content.casefold()))
        self._update_source_buttons()

    def _show_details(self, table):
        if self.tabs.currentWidget() is not table:
            return
        row = table.currentRow()
        item = table.item(row, 0) if row >= 0 else None
        empty = "В этом реестре нет зарегистрированных строк (valid-empty)." if (self.state.profile is not None and table.rowCount() == 0) else ""
        self.details.setPlainText(item.data(Qt.ItemDataRole.UserRole + 1) if item else empty)
        self._update_source_buttons()

    @Slot(int)
    def _tab_changed(self, index):
        self._show_details(self.tabs.widget(index))

    def _update_source_buttons(self):
        row = self.protocol_table.currentRow()
        enabled = (
            self.state.phase == ProfilePhase.LOADED
            and self.tabs.currentWidget() is self.protocol_table
            and self._selected_source_id() is not None
            and not self.protocol_table.isRowHidden(row))
        self.open_json_button.setEnabled(enabled)
        self.open_html_button.setEnabled(enabled)

    def open_selected_source(self, *, html=False):
        if not self.open_json_button.isEnabled() or self.state.profile is None:
            return False
        try:
            path = self.state.profile.source_file(self._selected_source_id(), html=html)
            # Only the actual document formats are delegated to the desktop reader.
            if path.suffix.lower() not in {".json", ".html", ".htm"}:
                raise ValueError("Недопустимый формат документа")
            opened = bool(self._opener(path))
            if not opened:
                raise OSError("Системное приложение не подтвердило открытие документа")
        except Exception as exc:
            self.details.setPlainText(f"Не удалось открыть источник: {exc}")
            self.readFailed.emit(getattr(exc, "code", "SOURCE_OPEN_FAILED"))
            return False
        self.sourceOpened.emit(str(path))
        return True
