"""S15 actual read-only artifact list/detail API with explicit partial/corrupt states."""
from urllib.parse import quote
from time import monotonic
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QPlainTextEdit, QPushButton, QSplitter, QTableWidget,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)
from compass_czi63x.contracts import canonical, identifier
from .artifact_detail import ArtifactDetail
from .artifact_storage import STORAGE_RU, StorageListView, detail_status
from .byte_report_presentation import ByteReportPresentation
from .native_report_panel import NativeMetadataReportPanel
from .native_plane_report_panel import NativePlaneReportPanel
from .native_snapshot_panel import NativeSnapshotHeaderPanel
from .native_collection_header_panel import NativeCollectionHeaderPanel
from .native_stored_window_handoff import NativeStoredWindowHandoff
from .native_stored_window_supplier import NativeStoredWindowSupplier
from .report_file_panel import ReportFilePanel
from .input_copy_location_panel import InputCopyLocationPanel
from .cached_source_panel import CachedSourceDeclarationPanel
from .source_copy_lineage_panel import SourceCopyLineagePanel
from .source_command_submission_panel import SourceCommandSubmissionPanel
from .native_plane_original_capture_panel import NativePlaneOriginalCapturePanel
from compass_czi63x.artifact_report_contract import FORMAT
from compass_czi63x.native_metadata_report_contract import FORMAT as NATIVE_REPORT_FORMAT
from compass_czi63x.native_plane_report_contract import FORMAT as PLANE_REPORT_FORMAT
from .async_calls import AsyncCalls
from .error_presentation import ErrorPresentation
from .platform_panel import label
from .foundation_client import ClientError


class ArtifactStoragePanel(QWidget):
    def __init__(self, client, parent=None, *, expected_namespace_id=None, expected_fingerprint=None, history=None, profile_root=None):
        super().__init__(parent)
        self.client = client
        self.calls = AsyncCalls(self)
        self.calls.done.connect(self._done)
        self.calls.failed.connect(self._failed)
        self.serial = 0
        self.active_list = self.active_detail = None
        self.list_busy = self.detail_busy = False
        self.view = None
        self.current_status = None
        self.active_report = None
        self.report_busy = False
        self.report_view = None
        self.scope_source_id = self.scope_artifact_ids = self.scope_job_id = None
        self.selected_id = None
        self.phase = "NOT_LOADED"
        layout = QVBoxLayout(self)
        self.state_label = label("Состояние хранилища ещё не запрошено.")
        layout.addWidget(self.state_label)
        self.environment_label = label()
        layout.addWidget(self.environment_label)
        layout.addWidget(label("Состояние строки — последнее чтение detail либо snapshot списка."))
        self.refresh_button = QPushButton("Обновить состояние артефактов")
        self.refresh_button.clicked.connect(self.refresh)
        layout.addWidget(self.refresh_button)
        self.scope_label = label("Показано всё хранилище; это не scientific coverage.")
        layout.addWidget(self.scope_label)
        self.clear_scope_button = QPushButton("Показать всё хранилище")
        self.clear_scope_button.clicked.connect(lambda: self.focus_scope())
        self.clear_scope_button.hide()
        layout.addWidget(self.clear_scope_button)
        split = QSplitter(Qt.Orientation.Vertical)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Artifact", "Сохранение", "Role", "Attempt", "Причина"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.itemSelectionChanged.connect(self._selected)
        split.addWidget(self.table)
        self.storage_details = QPlainTextEdit()
        self.storage_details.setReadOnly(True)
        self.storage_details.setMaximumHeight(160)
        self.storage_toggle = QPushButton("Технические сведения об артефакте")
        self.storage_toggle.setCheckable(True)
        self.storage_toggle.toggled.connect(self.storage_details.setVisible)
        self.storage_details.hide()
        layout.addWidget(self.storage_toggle)
        split.addWidget(self.storage_details)
        self.detail = ArtifactDetail()
        self.tabs = tabs = QTabWidget()
        tabs.addTab(self.detail, "Метаданные артефакта")
        report_page = QWidget()
        report_layout = QVBoxLayout(report_page)
        self.read_report_button = QPushButton("Прочитать JSON-отчёт сверки байтов")
        self.read_report_button.clicked.connect(self.read_report)
        report_layout.addWidget(self.read_report_button)
        self.report_summary = label("Отчёт не запрошен [NOT_PROVIDED].")
        report_layout.addWidget(self.report_summary)
        self.report_fields = QTableWidget(0, 2)
        self.report_fields.setHorizontalHeaderLabels(["Сведения", "Сохранённое значение"])
        self.report_fields.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        report_layout.addWidget(self.report_fields, 1)
        self.report_toggle = QPushButton("Полный JSON / подробности")
        self.report_toggle.setCheckable(True)
        report_layout.addWidget(self.report_toggle)
        self.report_details = QPlainTextEdit()
        self.report_details.setReadOnly(True)
        self.report_details.setMaximumHeight(220)
        self.report_toggle.toggled.connect(self.report_details.setVisible)
        self.report_details.hide()
        report_layout.addWidget(self.report_details)
        report_layout.addWidget(label(
            "Читается только принятый сохранённый отчёт. Исходный файл не открывается и не "
            "перепроверяется; CZI/metadata/pixels/scientific execution NOT_RUN."))
        tabs.addTab(report_page, "Сверка байтов — сохранённый отчёт")
        self.native_report = NativeMetadataReportPanel(
            client, namespace_id=expected_namespace_id, fingerprint=expected_fingerprint,
            history=history, profile_root=profile_root)
        tabs.addTab(self.native_report, "Native metadata — сохранённый отчёт")
        self.native_plane_report = NativePlaneReportPanel(
            client, namespace_id=expected_namespace_id, fingerprint=expected_fingerprint, history=history)
        tabs.addTab(self.native_plane_report, "Отчёт чтения плоскости")
        self.native_snapshot = NativeSnapshotHeaderPanel(client, namespace_id=expected_namespace_id,
            fingerprint=expected_fingerprint, profile_root=profile_root, history=history)
        tabs.addTab(self.native_snapshot, "RAW_NATIVE — сохранённый заголовок")
        self.collection_header = NativeCollectionHeaderPanel(client,
            namespace_id=expected_namespace_id, fingerprint=expected_fingerprint,
            profile_root=profile_root, history=history)
        tabs.addTab(self.collection_header, "Коллекция — сохранённые metadata")
        self.stored_window = NativeStoredWindowHandoff(client,
            current_original=self.collection_header.current_read_result,
            current_receipt=self.collection_header.current_read_token,
            selection_guard=self._stored_window_selection,
            current_tab=lambda:self.tabs.currentWidget() is self.stored_window,
            monotonic=monotonic)
        tabs.addTab(self.stored_window, "Значения сохранённого окна — локально")
        if profile_root is not None:
            self.stored_window.set_supplier(NativeStoredWindowSupplier(client,profile_root,self.stored_window))
        self.collection_header.bindingInvalidated.connect(self.stored_window.invalidate_original)
        self.collection_header.resultReady.connect(self.stored_window.set_original)
        self.tabs.currentChanged.connect(self._stored_window_tab_changed)
        self._stored_window_tab_changed()
        self.plane_originals = NativePlaneOriginalCapturePanel(client,namespace_id=expected_namespace_id,
            source_fingerprint=expected_fingerprint,profile_root=profile_root,history=history)
        self.plane_originals.bindingInvalidated.connect(self.native_plane_report.clear_original)
        self.plane_originals.consumer=self._bind_plane_original
        tabs.addTab(self.plane_originals,"Исходные сведения плоскости")
        self.copy_location = InputCopyLocationPanel(client,namespace_id=expected_namespace_id,
            expected_fingerprint=expected_fingerprint,history=history,profile_root=profile_root)
        tabs.addTab(self.copy_location,"Место byte-копии — stat")
        self.cached_source = CachedSourceDeclarationPanel(client,namespace_id=expected_namespace_id,
            expected_fingerprint=expected_fingerprint,history=history)
        self.copy_location.originInvalidated.connect(self.cached_source.clear)
        self.copy_location.declarationRequested.connect(self._bind_cached_source)
        tabs.addTab(self.cached_source,"Предварительный источник — без отправки")
        self.source_copy_lineage=SourceCopyLineagePanel(client,namespace_id=expected_namespace_id,
            expected_fingerprint=expected_fingerprint,history=history)
        tabs.addTab(self.source_copy_lineage,"Связь источника с копией — только чтение")
        self.source_submission=SourceCommandSubmissionPanel(client,namespace_id=expected_namespace_id,
            expected_fingerprint=expected_fingerprint,profile_root=profile_root,history=history)
        tabs.addTab(self.source_submission,"Регистрация декларации / квитанция")
        self.cached_source.draftInvalidated.connect(self.source_submission.invalidate_draft)
        self.cached_source.submissionRequested.connect(self._bind_source_submission)
        self.source_submission.lineageReady.connect(self._bind_source_copy_lineage)
        self.report_file = ReportFilePanel(client,namespace_id=expected_namespace_id,
            source_fingerprint=expected_fingerprint,history=history)
        tabs.addTab(self.report_file,"Bytes сохранённого отчёта")
        split.addWidget(tabs)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(2, 3)
        layout.addWidget(split, 1)
        self.error_details = QPlainTextEdit()
        self.error_details.setReadOnly(True)
        self.error_details.setMaximumHeight(160)
        self.error_details.hide()
        layout.addWidget(self.error_details)
        self._controls()
        layout.addWidget(label(
            "Список описывает хранилище, а не полноту научного проекта. "
            "Scientific qualification: NOT_RUN. Доступно ограниченное чтение REPORT JSON. "
            "Карточка не запускает расчёт, repair/recovery или удаление артефактов."))

    @property
    def busy(self):
        return self.list_busy or self.detail_busy or self.report_busy

    def _controls(self):
        self.refresh_button.setEnabled(not self.busy)
        self.table.setEnabled(not self.list_busy)
        data = self.current_status.to_dict() if self.current_status else None
        self.read_report_button.setEnabled(bool(not self.busy and data
            and data["state"] == "COMMITTED" and data["spec"]["metadata"]["format"] == FORMAT))
        self.report_toggle.setEnabled(not self.report_busy and bool(self.report_details.toPlainText()))

    def focus_scope(self, *, source_id=None, artifact_ids=None, job_id=None):
        if (source_id is not None and (not identifier(source_id) or artifact_ids is not None)
                or artifact_ids is not None and (not isinstance(artifact_ids, (tuple, list))
                    or not all(identifier(value) for value in artifact_ids)
                    or len(set(artifact_ids)) != len(artifact_ids))
                or job_id is not None and not identifier(job_id)):
            raise ClientError("UI_INVALID_ARTIFACT_SCOPE", "Область артефактов не связана с явными IDs.")
        self.scope_source_id = source_id
        self.scope_artifact_ids = None if artifact_ids is None else tuple(artifact_ids)
        self.scope_job_id = job_id
        self.native_report.set_source_context(source_id)
        self.native_plane_report.set_source_context(source_id)
        self.report_file.set_scope(source_id=source_id,job_id=job_id,artifact_ids=artifact_ids)
        self.plane_originals.set_source_scope(source_id)
        self.collection_header.set_source_scope(source_id)
        self.copy_location.set_scope(source_id=source_id,job_id=job_id)
        scoped = source_id is not None or artifact_ids is not None
        self.clear_scope_button.setVisible(scoped)
        self.scope_label.setText(
            "Кандидаты сохранённых отчётов для проверки декларации " + source_id +
            ". Список не предоставляет source ID; связь NOT_PROVIDED до явного чтения payload."
            if source_id is not None else
            "Заявленные artifact IDs из immutable spec задачи " + (job_id or "[не предоставлена]") +
            ": " + str(len(artifact_ids)) + ". Это не доказательство их создания этой задачей."
            if artifact_ids is not None else "Показано всё хранилище; это не scientific coverage.")
        self.refresh()

    def _stored_window_selection(self):
        result = self.collection_header.current_read_result()
        if result is None or self.busy or self.current_status is None:
            return False
        parent = result.presentation.parent.to_dict()
        return (self.selected_id == parent["spec"]["metadata"]["id"]
            and self.current_status.to_dict() == parent and self._in_scope(self.current_status))

    def _stored_window_tab_changed(self, *_):
        self.stored_window.set_current(self.tabs.currentWidget() is self.stored_window)

    def set_stored_window_profile_getter(self, getter):
        """The root supplies its accepted cached SourceProfile; no disk or HTTP read."""
        self.stored_window.set_profile_getter(getter)

    def _bind_source_submission(self, view):
        self.source_submission.set_draft(view)
        self.tabs.setCurrentWidget(self.source_submission)

    def _bind_source_copy_lineage(self, original):
        self.source_copy_lineage.set_original(original)
        self.tabs.setCurrentWidget(self.source_copy_lineage)

    def _bind_cached_source(self, original, location):
        self.cached_source.set_original(original,location)
        self.tabs.setCurrentWidget(self.cached_source)

    def _bind_plane_original(self, attempt):
        # This action is explicit; it changes only the read-only report view, never GETs the report.
        self.native_plane_report.set_project_context(attempt.context.biological_project_id)
        self.native_plane_report.set_source_context(attempt.context.source.to_dict()["id"])
        self.native_plane_report.set_original_attempt(attempt)
        self.tabs.setCurrentWidget(self.native_plane_report)

    def set_native_plane_original(self, attempt):
        """Caller supplies independently captured originals; never build them from report data."""
        self.native_plane_report.set_original_attempt(attempt)

    def _in_scope(self, status):
        data = status.to_dict()
        if self.scope_source_id is not None:
            # Artifact list exposes frozen dependency hashes, not a source ID index.
            # Keep candidate report rows; only explicit payload read can match the source.
            return data["spec"]["metadata"]["format"] in {FORMAT, NATIVE_REPORT_FORMAT, PLANE_REPORT_FORMAT, "raw-native-plane-collection/1"}
        return self.scope_artifact_ids is None or data["spec"]["metadata"]["id"] in self.scope_artifact_ids

    def refresh(self):
        previous = self.selected_id
        self.serial += 1
        token = ("list", self.serial, previous)
        self.active_list, self.active_detail = token, None
        self.list_busy, self.detail_busy = True, False
        self.phase = "LOADING"
        self.current_status = None
        self.native_report.begin_parent(previous)
        self.native_plane_report.begin_parent(previous)
        self.native_snapshot.begin_parent(previous)
        self.collection_header.begin_parent(previous)
        self.plane_originals.begin_parent(previous)
        self.copy_location.begin_parent(previous)
        self.report_file.begin_parent(previous)
        self._clear_report()
        self.detail.clear_context()
        self.storage_details.clear()
        self.error_details.hide()
        self.state_label.setText("Чтение фактического списка artifacts…")
        self._controls()
        self.calls.submit_latest(token, lambda: StorageListView.from_snapshot(
            self.client.snapshot("/v1/artifacts", force=True)))

    def _selected(self):
        if self.view is None or self.list_busy:
            return
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        artifact_id = item.data(Qt.ItemDataRole.UserRole) if item is not None and item.isSelected() else None
        status = next((s for s in self.view.statuses if s.to_dict()["spec"]["metadata"]["id"] == artifact_id), None)
        if status is None or not self._in_scope(status):
            self.current_status = None
            self.native_report.begin_parent(None)
            self.native_plane_report.begin_parent(None)
            self.native_snapshot.begin_parent(None)
            self.collection_header.begin_parent(None)
            self.plane_originals.begin_parent(None)
            self.copy_location.begin_parent(None)
            self.report_file.begin_parent(None)
            self._clear_report()
            self.detail.clear_context()
            self._controls()
            return
        self.selected_id = artifact_id
        self.native_report.begin_parent(artifact_id)
        self.native_plane_report.begin_parent(artifact_id)
        self.native_snapshot.begin_parent(artifact_id)
        self.collection_header.begin_parent(artifact_id)
        self.plane_originals.begin_parent(artifact_id)
        self.copy_location.begin_parent(artifact_id)
        self.report_file.begin_parent(artifact_id)
        self.serial += 1
        token = ("detail", self.serial, artifact_id, self.view.environment)
        self.active_detail = token
        self.detail_busy = True
        self.current_status = None
        self._clear_report()
        self.detail.clear_context()
        self.storage_details.clear()
        self.state_label.setText("Повторная проверка текущего состояния artifact: " + artifact_id)
        self._controls()
        self.calls.submit_latest(token, lambda: detail_status(
            self.client.snapshot("/v1/artifacts/" + quote(artifact_id, safe=""), force=True),
            artifact_id=artifact_id, environment=token[3]))

    def _clear_report(self):
        self.active_report = None
        self.report_busy = False
        self.report_view = None
        self.report_summary.setText("Отчёт не запрошен [NOT_PROVIDED].")
        self.report_details.clear()
        self.report_fields.setRowCount(0)
        self.report_toggle.setChecked(False)
        self.report_details.hide()

    def read_report(self):
        self._controls()
        if not self.read_report_button.isEnabled():
            return
        parent, environment = self.current_status, self.view.environment
        artifact_id = parent.to_dict()["spec"]["metadata"]["id"]
        self.serial += 1
        token = ("report", self.serial, artifact_id, environment)
        self._clear_report()
        self.active_report, self.report_busy = token, True
        self.report_summary.setText("Чтение сохранённого JSON-отчёта…")
        self._controls()
        self.calls.submit_latest(token, lambda: ByteReportPresentation.from_snapshot(
            self.client.snapshot("/v1/artifacts/" + quote(artifact_id, safe="") + "/report", force=True),
            parent=parent, environment=environment))

    def _done(self, token, value):
        if token[0] == "report":
            if token != self.active_report:
                return
            self.report_busy, self.report_view = False, value
            self.report_summary.setText(value.summary)
            self.report_details.setPlainText(value.details)
            self.report_fields.setRowCount(len(value.rows))
            for row, values in enumerate(value.rows):
                for col, text in enumerate(values):
                    item = QTableWidgetItem(text)
                    item.setToolTip(text)
                    self.report_fields.setItem(row, col, item)
            self.report_fields.resizeColumnsToContents()
            self.report_fields.setColumnWidth(1, min(650, self.report_fields.columnWidth(1)))
            self._controls()
            return
        if token[0] == "list":
            if token != self.active_list:
                return
            self.view, self.list_busy = value, False
            self.table.blockSignals(True)
            sorting = self.table.isSortingEnabled()
            self.table.setSortingEnabled(False)
            statuses = tuple(status for status in value.statuses if self._in_scope(status))
            self.table.setRowCount(len(statuses))
            for row, status in enumerate(statuses):
                data = status.to_dict()
                metadata = data["spec"]["metadata"]
                cells = [metadata["id"], STORAGE_RU[data["state"]] + " [" + data["state"] + "]",
                         metadata["role"], data["attempt_id"], data["reason_code"] or "Не предоставлена"]
                for column, cell in enumerate(cells):
                    item = QTableWidgetItem(cell)
                    item.setData(Qt.ItemDataRole.UserRole, metadata["id"])
                    item.setToolTip(cell)
                    self.table.setItem(row, column, item)
            self.table.resizeColumnsToContents()
            for column in range(self.table.columnCount()):
                self.table.setColumnWidth(column, min(self.table.columnWidth(column), 360))
            self.table.setSortingEnabled(sorting)
            self.table.blockSignals(False)
            self.environment_label.setText(
                f"Namespace: {value.environment}; list revision: {value.revision}")
            self.phase = "LOADED" if statuses else "EMPTY_SCOPE" if value.statuses else "EMPTY_STORAGE"
            self.state_label.setText(
                f"Показано артефактов: {len(statuses)} из {len(value.statuses)} в snapshot хранилища. "
                "Это не scientific coverage или valid-empty результата.")
            self._controls()
            if statuses:
                ids = [s.to_dict()["spec"]["metadata"]["id"] for s in statuses]
                selected = token[2] if token[2] in ids else ids[0]
                index = next(i for i in range(self.table.rowCount())
                             if self.table.item(i, 0).data(Qt.ItemDataRole.UserRole) == selected)
                self.table.blockSignals(True)
                self.table.selectRow(index)
                self.table.blockSignals(False)
                self._selected()
            else:
                self.selected_id = None
                self.native_report.clear()
                self.native_plane_report.clear()
                self.native_snapshot.bind_parent(None, current=False)
                self.collection_header.bind_parent(None, current=False)
                self.plane_originals.clear()
                self.copy_location.clear()
                self.report_file.clear()
            return
        if token != self.active_detail:
            return
        data = value.to_dict()
        self.current_status, self.detail_busy = value, False
        self.native_report.bind_parent(value)
        self.native_plane_report.bind_parent(value)
        self.native_snapshot.bind_parent(value, current=True)
        self.collection_header.bind_parent(value, current=True)
        self.plane_originals.bind_parent(value)
        self.copy_location.bind_parent(value)
        self.report_file.bind_parent(value)
        self.phase = data["state"]
        for row in range(self.table.rowCount()):
            if self.table.item(row, 0).text() == token[2]:
                self.table.setItem(row, 1, QTableWidgetItem(
                    STORAGE_RU[data["state"]] + " [" + data["state"] + "]"))
                self.table.setItem(row, 4, QTableWidgetItem(data["reason_code"] or "Не предоставлена"))
                break
        spec = data["spec"]
        self.storage_details.setPlainText(canonical({
            "artifact_id": token[2], "state": data["state"], "reason_code": data["reason_code"],
            "attempt_id": data["attempt_id"], "job_id": data["job_id"],
            "fencing_token": data["fencing_token"], "manifest_sha256": data["manifest_sha256"],
            "logical_key": spec["logical_key"], "task_spec_sha256": spec["task_spec_sha256"],
            "expected_unit_key": spec["expected_unit_key"], "validator_id": spec["validator_id"],
            "spec_byte_limit_not_read_grant": spec["byte_limit"],
            "declared_spec": spec,
        }))
        if data["descriptor"] is not None:
            self.detail.set_descriptor(data["descriptor"], expected_artifact_id=token[2],
                                       expected_environment=token[3])
        else:
            self.detail.clear_context()
            self.detail.state_label.setText(
                "Готовый descriptor отсутствует: " + data["state"] + " / " + data["reason_code"])
        self.state_label.setText(STORAGE_RU[data["state"]] + " [" + data["state"] + "]")
        self._controls()

    def _failed(self, token, error):
        if token[0] == "report":
            if token != self.active_report:
                return
            self.report_busy, self.report_view = False, None
            self.report_fields.setRowCount(0)
            self.report_details.clear()
            self.report_toggle.setChecked(True)
            self.report_details.show()
            self.report_summary.setText(ErrorPresentation.from_error(error).heading)
            self.report_details.setPlainText(ErrorPresentation.from_error(error).details)
            # Only this endpoint's known integrity conflict is a new parent
            # observation. Auth/transport/recipient errors cannot attest storage.
            if (isinstance(error, ClientError)
                    and type(error.status) is int and error.status == 409
                    and error.code == "ARTIFACT_REPORT_NOT_AVAILABLE"
                    and error.current_snapshot is not None):
                try:
                    status = detail_status(error.current_snapshot, artifact_id=token[2], environment=token[3])
                except (ClientError, ValueError, TypeError, KeyError):
                    status = None
                if status is not None and self.active_detail is not None:
                    self._done(self.active_detail, status)
            self._controls()
            return
        if token[0] == "list":
            if token != self.active_list:
                return
            self.list_busy = False
        else:
            if token != self.active_detail:
                return
            self.detail_busy = False
        self.phase = "ERROR"
        self.native_report.begin_parent(self.selected_id)
        self.native_plane_report.begin_parent(self.selected_id)
        self.native_snapshot.begin_parent(self.selected_id)
        self.collection_header.begin_parent(self.selected_id)
        self.plane_originals.begin_parent(self.selected_id)
        self.copy_location.begin_parent(self.selected_id)
        self.report_file.begin_parent(self.selected_id)
        self.current_status = None
        self._clear_report()
        self.detail.clear_context()
        self.storage_details.clear()
        self.state_label.setText(
            getattr(error, "code", "UI_STORAGE_ERROR") + ": " +
            getattr(error, "message_ru", "Состояние хранилища не подтверждено.") +
            (" Список отражает последнее подтверждённое чтение." if self.view else
             " Подтверждённого списка нет; это не пустое хранилище."))
        self.error_details.setPlainText(ErrorPresentation.from_error(error).details)
        self.error_details.show()
        self._controls()


    def closeEvent(self, event):
        self.native_report.close()
        self.native_plane_report.close()
        self.native_snapshot.close()
        self.collection_header.close()
        self.stored_window.close()
        self.plane_originals.close()
        self.copy_location.close()
        self.cached_source.close()
        self.source_copy_lineage.close()
        self.source_submission.close()
        self.report_file.close()
        self.calls.discard_pending_reads()
        super().closeEvent(event)
