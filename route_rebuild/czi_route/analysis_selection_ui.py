"""Inspect/export exact source sets for aggregate plots and heatmap cells."""

from .ui_text import ui, diagnostic
import json,uuid
from pathlib import Path
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout
from .qt_text import QDialog, QLabel, QTableWidget, QTableWidgetItem, QPlainTextEdit, QPushButton, QComboBox, QFileDialog
from .analysis_query import export_view
from .route_layout import fit_available,compact_combo,guard_form_wheels

class SelectionDialog(QDialog):
    objectRequested=Signal(str);unitRequested=Signal(str)
    def __init__(self,query,parent=None):
        super().__init__(parent);self.query=query;self.setWindowTitle(ui('Источник графической точки · ')+query['view_spec']['chart']);self.resize(1100,720);layout=QVBoxLayout(self);self.note=QLabel(str(query['total_rows'])+ui(' исходных строк · ')+str(query.get('selection_reason') or ui('Точный frozen source'))+' · biological n=1');self.note.setWordWrap(True);layout.addWidget(self.note);line=QHBoxLayout();self.objects=QComboBox();self.units=QComboBox();open_object=QPushButton(ui('Открыть объект'));open_unit=QPushButton(ui('Открыть сцену'));save=QPushButton(ui('Экспорт источника точки'))
        for box in (self.objects,self.units):compact_combo(box)
        for w in (self.objects,open_object,self.units,open_unit,save):line.addWidget(w)
        layout.addLayout(line);objects=set();units=set()
        for r in query['rows']:
            objects.update(r[k] for k in ('object_key','neun_object_key','soma_object_key','nucleus_object_key') if r.get(k));units.update(r[k] for k in ('source_unit_key','unit_key') if r.get(k))
        self.objects.addItems(sorted(objects));self.units.addItems(sorted(units));open_object.setEnabled(bool(objects));open_unit.setEnabled(bool(units));open_object.clicked.connect(lambda:self.objectRequested.emit(self.objects.currentText()));open_unit.clicked.connect(lambda:self.unitRequested.emit(self.units.currentText()));save.clicked.connect(self.export)
        table=QTableWidget();self.table=table;table.setEditTriggers(QTableWidget.NoEditTriggers);table.setSelectionBehavior(QTableWidget.SelectRows);columns=sorted({k for r in query['rows'] for k in r});table.setColumnCount(len(columns));table.setHorizontalHeaderLabels(columns);table.setRowCount(min(1000,len(query['rows'])))
        for i,r in enumerate(query['rows'][:1000]):
            for j,k in enumerate(columns):
                value=r.get(k);table.setItem(i,j,QTableWidgetItem(json.dumps(value,ensure_ascii=False) if isinstance(value,(dict,list)) else str(value) if value is not None else '—'))
        layout.addWidget(table,1);self.detail=QPlainTextEdit();self.detail.setReadOnly(True);self.detail.setMaximumHeight(180);layout.addWidget(self.detail);table.currentCellChanged.connect(self.details)
        if query['rows']:table.setCurrentCell(0,0)
        fit_available(self,1100,720);guard_form_wheels(self)
    def details(self,*_):
        i=self.table.currentRow()
        if 0<=i<len(self.query['rows']):self.detail.setPlainText(json.dumps(self.query['rows'][i],ensure_ascii=False,indent=2,sort_keys=True))
    def export(self):
        folder=QFileDialog.getExistingDirectory(self,ui('Родительская папка нового экспорта источника точки'))
        if folder:
            try:self.note.setText(ui('Сохранены все строки и selection manifest: ')+str(export_view(self.query,Path(folder)/('analysis-point-'+str(uuid.uuid4())))))
            except Exception as error:self.note.setText(diagnostic(error))
