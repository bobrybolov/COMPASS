"""S01 immutable read-only projection of existing registry declarations, not reader/science evidence."""
from dataclasses import dataclass
import json

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)
from compass_czi63x.contracts import canonical, identifier, text
from compass_czi63x.biological_identity import validate_biological_unit
from compass_czi63x.records import sha
from .foundation_client import ClientError, Snapshot
from .platform_panel import label


@dataclass(frozen=True)
class ProjectProvenanceView:
    snapshot: Snapshot
    project_json: str
    unit_json: str
    groups_json: str | None

    @property
    def project(self):
        return json.loads(self.project_json)

    @property
    def unit(self):
        return json.loads(self.unit_json)

    @property
    def groups(self):
        return None if self.groups_json is None else json.loads(self.groups_json)

    @classmethod
    def parse(cls, snapshot, project_id):
        try:
            if (not isinstance(snapshot, Snapshot) or snapshot.resource_id != "registry"
                    or snapshot.state != "READY" or snapshot.blockers or not sha(snapshot.revision)
                    or snapshot.data.get("environment_kind") != snapshot.environment_kind
                    or not identifier(project_id)):
                raise ValueError("current bound registry required")
            data = snapshot.data
            project = data["projects"][project_id]
            uid = project["biological_unit_id"]
            unit = validate_biological_unit(data["biological_units"][uid])
            if (project["id"] != project_id or not identifier(uid) or unit["id"] != uid
                    or not text(project["title"]) or not text(project["exposure"])
                    or type(project["week"]) is not int or project["week"] <= 0
                    or type(project["expected_scope_known"]) is not bool
                    or not text(project["gt_registration_status"])
                    or project["source_manifest_revision"] is not None
                    and not sha(project["source_manifest_revision"])):
                raise ValueError("project and declared biological unit are inconsistent")
            groups = None
            if "source_groups" in data:
                if not isinstance(data["source_groups"], dict):
                    raise ValueError("source groups must be explicit mapping")
                groups = []
                for key, group in data["source_groups"].items():
                    if (not isinstance(group, dict) or group["id"] != key
                            or not identifier(key) or not identifier(group["biological_unit_id"])):
                        raise ValueError("unbound source group")
                    if group["biological_unit_id"] != uid:
                        continue
                    if (not text(group["provenance"])
                            or any(not isinstance(group[k], list) or not all(text(x) for x in group[k])
                                   or len(set(group[k])) != len(group[k]) for k in ("source_ids", "alias_ids"))
                            or not group["source_ids"]
                            or group["closure_policy_revision"] is not None and not text(group["closure_policy_revision"])
                            or not text(group["split_eligibility"]) or not text(group["scientific_qualification"])):
                        raise ValueError("unsupported acquisition source declaration")
                    groups.append(group)
            return cls(snapshot, canonical(project), canonical(unit),
                       None if groups is None else canonical(groups))
        except (ValueError, TypeError, KeyError, RecursionError) as error:
            raise ClientError("UI_INVALID_PROJECT_PROVENANCE",
                              "Проект, биологическая единица и происхождение не связаны с этой ревизией.") from error

    @property
    def rows(self):
        project, unit = self.project, self.unit
        gt = {"NOT_REGISTERED":"Не зарегистрирована", "NOT_PROVIDED":"Не предоставлена"}.get(
            project["gt_registration_status"], "Неподдерживаемый код [" + project["gt_registration_status"] + "]")
        identity_rows = ()
        specimen = unit["specimen_identifier"]
        if unit.get("schema_version") == "biological-unit/2":
            specimen = "Не предоставлен владельцем [NOT_PROVIDED_BY_OWNER]"
            identity_rows = (
                ("Подпись образца со слов владельца", unit["declared_label"]),
                ("Статус внешней идентичности", "OWNER_DECLARED_EXTERNAL_ID_UNKNOWN; независимость не подтверждена"),
            )
        return (
            ("Проект", project["title"] + " [" + project["id"] + "]"),
            ("Биологическая единица", unit["id"]),
            ("Заявленный референс образца", specimen),
        ) + identity_rows + (
            ("Алиасы в реестре", "\n".join(unit["aliases"]) if unit["aliases"] else "Не зарегистрированы"),
            ("Воздействие / срок, недели", project["exposure"] + " / " + str(project["week"])),
            ("Ожидаемый состав исходников", "Определён" if project["expected_scope_known"] else "Не установлен"),
            ("Манифест деклараций источников", project["source_manifest_revision"] or "Не зарегистрирован"),
            ("GT в реестре", gt),
            ("Ревизия реестра", self.snapshot.revision),
        )

    @property
    def details(self):
        return canonical(dict(registry_revision=self.snapshot.revision,
                              environment_kind=self.snapshot.environment_kind,
                              project=self.project, biological_unit=self.unit, source_groups=self.groups))


class ProjectProvenancePanel(QWidget):
    openSourcesRequested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.view = None
        self.phase = "NOT_SELECTED"
        self.current = False
        layout = QVBoxLayout(self)
        layout.addWidget(label("Происхождение выбранного проекта"))
        self.state_label = label("Выберите зарегистрированный проект на вкладке проектов.")
        layout.addWidget(self.state_label)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Поле", "Подтверждённые регистрационные сведения"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)
        layout.addWidget(label("Основание биологической привязки — как зарегистрировано"))
        self.provenance = QPlainTextEdit()
        self.provenance.setReadOnly(True)
        self.provenance.setMaximumHeight(120)
        layout.addWidget(self.provenance)
        self.groups_label = label()
        layout.addWidget(self.groups_label)
        self.groups = QTableWidget(0, 6)
        self.groups.setHorizontalHeaderLabels([
            "Группа", "Заявленные source ID", "Alias ID", "Основание регистрации",
            "Ссылка правила closure", "Допустимость / квалификация"])
        self.groups.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.groups)
        self.open_button = QPushButton("Открыть текущие декларации источников в S02")
        self.open_button.clicked.connect(self._open)
        self.open_button.setEnabled(False)
        layout.addWidget(self.open_button)
        layout.addWidget(label(
            "Проект ссылается на одну зарегистрированную биологическую единицу. "
            "Референс образца показан в исходном виде; идентификатор животного не выводится из имени или пути. "
            "Файлы, группы и алиасы не увеличивают biological n. Регистрация манифеста не подтверждает "
            "чтение CZI, полноту обработки, TRAIN/CHECK, наличие GT или научную квалификацию."))

    def clear(self):
        self.view = None
        self.current = False
        self.phase = "NOT_SELECTED"
        self.table.setRowCount(0)
        self.groups.setRowCount(0)
        self.provenance.clear()
        self.groups_label.clear()
        self.open_button.setEnabled(False)
        self.state_label.setText("Выберите зарегистрированный проект на вкладке проектов.")
        self.state_label.setToolTip("")

    def set_snapshot(self, snapshot, project_id, *, current):
        if snapshot is None or project_id is None:
            self.clear()
            return
        try:
            view = ProjectProvenanceView.parse(snapshot, project_id)
        except ClientError as error:
            if self.view is None or self.view.project["id"] != project_id:
                self.clear()
            self.current, self.phase = False, "ERROR"
            self.open_button.setEnabled(False)
            self.state_label.setText(
                "Текущее происхождение проекта не подтверждено. "
                + ("Показаны исторические сведения последнего связанного ответа." if self.view is not None else ""))
            self.state_label.setToolTip(str(error))
            return
        self.view = view
        self.phase = "CURRENT" if current else "HISTORICAL"
        self.table.setRowCount(len(view.rows))
        for row, values in enumerate(view.rows):
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(row, column, item)
        self.table.resizeColumnsToContents()
        self.table.setColumnWidth(0, min(self.table.columnWidth(0), 290))
        self.table.resizeRowsToContents()
        self.provenance.setPlainText(view.unit["provenance"])
        groups = view.groups
        self.groups_label.setText(
            "Сведения о группах acquisitions не предоставлены."
            if groups is None else "Группы acquisitions для этой биологической единицы не зарегистрированы."
            if not groups else "Зарегистрированные группы этой биологической единицы: " + str(len(groups)))
        self.groups.setRowCount(0 if groups is None else len(groups))
        for row, group in enumerate(groups or []):
            eligibility = ("Заблокировано: правило O03 не принято"
                           if group["split_eligibility"] == "BLOCKED_O03_POLICY"
                           else "Неподдерживаемый код [" + group["split_eligibility"] + "]")
            qualification = ("Не квалифицировано"
                             if group["scientific_qualification"] == "NOT_QUALIFIED"
                             else "Неподдерживаемый код [" + group["scientific_qualification"] + "]")
            values = (group["id"], "\n".join(group["source_ids"]),
                      "\n".join(group["alias_ids"]) or "Не зарегистрированы",
                      group["provenance"], group["closure_policy_revision"] or "Не предоставлена",
                      eligibility + " / " + qualification)
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.groups.setItem(row, column, item)
        self.groups.resizeColumnsToContents()
        for column in range(self.groups.columnCount()):
            self.groups.setColumnWidth(column, min(self.groups.columnWidth(column), 260))
        self.groups.resizeRowsToContents()
        self.state_label.setToolTip("")
        self.set_current(current)

    def set_current(self, current):
        if self.view is None or self.phase == "ERROR":
            return
        self.current = bool(current)
        self.phase = "CURRENT" if self.current else "HISTORICAL"
        self.state_label.setText(
            "Регистрационные сведения связаны с выбранным проектом и ревизией."
            if self.current else "Исторические регистрационные сведения; текущий ответ реестра не подтверждён.")
        if self.view.unit.get("schema_version") == "biological-unit/2":
            self.state_label.setText(self.state_label.text() +
                " Внешний ID не предоставлен владельцем; подпись со слов владельца не подтверждает независимость.")
        self.open_button.setEnabled(self.current)

    def _open(self):
        if self.open_button.isEnabled() and self.view is not None and self.current:
            self.openSourcesRequested.emit(self.view.project["id"])
