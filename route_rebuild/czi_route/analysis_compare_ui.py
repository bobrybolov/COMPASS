"""Explicit saved-version comparison; no inference, refitting or CHECK selection."""

from .ui_text import ui, join_text, diagnostic
import json,uuid
from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout
from .qt_text import text_value, QDialog, QComboBox, QPushButton, QLabel, QTableWidget, QTableWidgetItem, QPlainTextEdit, QFileDialog
from .adaptive_ui import Task
from .analysis_compare import compare,options
from .analysis_gui_reads import external
from .analysis_query import export_view
from .analysis_report_jobs import execute as report_job
from .route_layout import fit_available,compact_combo,guard_form_wheels
from . import analysis_file_dialogs as pick

class AnalysisCompareDialog(QDialog):
    def __init__(self,runs,current,parent=None):
        super().__init__(parent);self.setWindowTitle(ui('Сравнить версии и выборки · один biological n'));self.resize(1200,780);self.task=None;self.query=None;self.viewers=[];layout=QVBoxLayout(self);self.note=QLabel(ui('Разность B − A на пересечении выбранных сцен и одинаковых физических областей. Отдельные сводки A/B сохраняют собственные знаменатели. Это описательное сравнение; CHECK не выбирает модели.'));self.note.setWordWrap(True);layout.addWidget(self.note);self.sides=[]
        for name in ('A','B'):
            line=QHBoxLayout();line.addWidget(QLabel(name));run=QComboBox();cohort=QComboBox();group=QComboBox()
            for title,path in runs:run.addItem(title,str(path))
            run.setCurrentIndex(max(0,run.findData(str(current))));self.sides.append((run,cohort,group))
            for w in (run,cohort,group):compact_combo(w);line.addWidget(w,1)
            layout.addLayout(line);run.currentIndexChanged.connect(lambda _,s=len(self.sides)-1:self.fill(s));self.fill(len(self.sides)-1)
        line=QHBoxLayout();self.calculate=QPushButton(ui('Сравнить сохранённые числа'));self.save=QPushButton(ui('Экспорт полного сравнения'));self.inspectA=QPushButton(ui('Открыть сцену A'));self.inspectB=QPushButton(ui('Открыть сцену B'))
        for w in (self.calculate,self.save,self.inspectA,self.inspectB):line.addWidget(w)
        layout.addLayout(line);self.search=__import__('PySide6.QtWidgets',fromlist=['QLineEdit']).QLineEdit();self.search.setPlaceholderText(ui('Поиск по точным строкам сравнения'));layout.addWidget(self.search);self.table=QTableWidget();self.table.setEditTriggers(QTableWidget.NoEditTriggers);self.table.setSelectionBehavior(QTableWidget.SelectRows);layout.addWidget(self.table,1);self.detail=QPlainTextEdit();self.detail.setReadOnly(True);self.detail.setMaximumHeight(160);layout.addWidget(self.detail);self.calculate.clicked.connect(self.run);self.save.clicked.connect(self.export);self.inspectA.clicked.connect(lambda:self.inspect(0));self.inspectB.clicked.connect(lambda:self.inspect(1));self.search.textChanged.connect(self.render);self.table.currentCellChanged.connect(self.details);self.rows=[];self.buttons()
        for widgets in self.sides:
            for widget in widgets:widget.currentIndexChanged.connect(self.invalidate)
        self.search.setClearButtonEnabled(True);fit_available(self,1200,780);guard_form_wheels(self)
    def invalidate(self,*_):
        self.render_generation=getattr(self,'render_generation',0)+1;self.query=None;self.rows=[];self.table.setRowCount(0);self.detail.clear();self.note.setText(ui('Условия изменились. Нажмите «Сравнить сохранённые числа». Фильтр действует на показ; экспорт сохраняет полное сравнение.'));self.buttons()
    def fill(self,index):
        run,cohort,group=self.sides[index];cohort.clear();group.clear()
        if not run.currentData():return
        try:
            data=external('compare_options',root=run.currentData())
            for c in data['cohorts']:cohort.addItem(c['kind']+' · '+c['id'][:10]+' · '+str(len(c['included_scenes']))+ui(' сцен'),c['id'])
            for g in data['groups']:group.addItem(g[:20],g)
        except Exception as error:self.note.setText(diagnostic(error))
    def buttons(self):
        busy=bool(self.task and self.task.isRunning());self.calculate.setEnabled(not busy);self.save.setEnabled(self.query is not None and not busy);self.inspectA.setEnabled(bool(self.rows) and not busy);self.inspectB.setEnabled(bool(self.rows) and not busy)
        for widgets in self.sides:
            for widget in widgets:widget.setEnabled(not busy)
    def run(self):
        args=[(r.currentData(),c.currentData(),g.currentData()) for r,c,g in self.sides];a,b=args;self.compared_roots=[a[0],b[0]];self.task=Task(lambda:external('compare',first=a[0],second=b[0],first_cohort=a[1],second_cohort=b[1],first_group=a[2],second_group=b[2]),self);self.task.done.connect(self.done);self.task.failed.connect(lambda e:self.note.setText(diagnostic(e)));self.task.finished.connect(self.buttons);self.task.start();self.buttons()
    def done(self,q):self.query=q;self.note.setText(ui('B − A · доступно численных пар ')+str(sum(r['delta_B_minus_A'] is not None for r in q['rows']))+'/'+str(len(q['rows']))+ui(' · изменились: ')+(join_text(', ', (q['comparison']['changed_factors'])) or ui('только выборка/профили анализа'))+' · biological n=1');self.render()
    def render(self,*_):
        self.render_generation=getattr(self,'render_generation',0)+1;generation=self.render_generation
        self.rows=[r for r in (self.query or {}).get('rows',[]) if self.search.text().casefold() in json.dumps(r,ensure_ascii=False).casefold()];columns=['scene_id','target','metric_id','A','B','delta_B_minus_A','unit','reason'];self.table.setColumnCount(len(columns));self.table.setHorizontalHeaderLabels(columns);self.table.setRowCount(min(1000,len(self.rows)))
        def batch(offset=0):
            if generation!=self.render_generation:return
            end=min(offset+75,1000,len(self.rows))
            for i in range(offset,end):
                r=self.rows[i]
                for j,k in enumerate(columns):self.table.setItem(i,j,QTableWidgetItem(text_value(r[k]) if r.get(k) is not None else '—'))
            if end<min(1000,len(self.rows)):QTimer.singleShot(0,lambda:batch(end));return
            self.table.resizeColumnsToContents()
            if self.rows:self.table.setCurrentCell(0,0)
        batch();self.detail.setToolTip(ui('Показано ')+str(min(1000,len(self.rows)))+'/'+str(len(self.rows))+ui(' после фильтра. Полный экспорт содержит все ')+str(len((self.query or {}).get('rows',[])))+ui(' строк.'))
        self.buttons()
    def details(self,*_):
        i=self.table.currentRow();r=self.rows[i] if 0<=i<len(self.rows) else {};self.detail.setPlainText(json.dumps(r,ensure_ascii=False,indent=2,sort_keys=True))
    def inspect(self,index):
        i=self.table.currentRow()
        if not 0<=i<len(self.rows):return
        from .analysis_viewer import AnalysisInspector
        key=self.rows[i]['A_unit_key' if index==0 else 'B_unit_key'];root=self.compared_roots[index]
        try:
            dialog=AnalysisInspector(external('inspection',root=root,unit_key=key),self);self.viewers.append(dialog);dialog.show()
        except Exception as error:self.note.setText(diagnostic(error))
    def export(self):
        folder=pick.directory(self,ui('Родительская папка нового экспорта сравнения'))
        if folder:
            query=self.query;destination=Path(folder)/('analysis-compare-'+str(uuid.uuid4()))
            self.task=Task(lambda:report_job('export_view',query=query,destination=destination),self);self.task.done.connect(lambda dest:self.note.setText(ui('Полное сравнение, включая сводки и все строки: ')+str(dest)));self.task.failed.connect(lambda e:self.note.setText(diagnostic(e)));self.task.finished.connect(self.buttons);self.task.start();self.buttons()
    def closeEvent(self,event):
        if self.task and self.task.isRunning():event.ignore();return
        self.render_generation=getattr(self,'render_generation',0)+1
        for d in self.viewers:d.close()
        event.accept()
