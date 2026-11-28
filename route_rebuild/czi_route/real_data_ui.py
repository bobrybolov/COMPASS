"""Owner-corrected TRAIN/CHECK inventory and explicit downstream readiness."""

from .ui_text import ui, join_text, diagnostic
from pathlib import Path
from PySide6.QtCore import Signal,QTimer,QUrl
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView, QAbstractItemView
from .qt_text import QWidget, QLabel, QPushButton, QFileDialog, QTableWidget, QTableWidgetItem, QPlainTextEdit, QTabWidget, QTextBrowser
from .real_data_adoption import readiness,write_report

NAMES={'488_soma':ui('AF488 · сомы'),'647_soma':ui('AF647 · сомы'),'DAPI_nucleus':ui('DAPI · ядра')}

class RealDataPage(QWidget):
 importRequested=Signal(object)
 annotationRequested=Signal(object)
 failed=Signal(object)
 def __init__(self):
  super().__init__();self.project=None;self.record=None;self.busy=False;self.row_tasks=[]
  layout=QVBoxLayout(self)
  note=QLabel(ui('Исправленные данные Mac: два TRAIN и четыре CHECK. Импортируются текущие маски с 3D-ID, support и отметками просмотра.\nCHECK используется после завершения обучения и фиксации профиля; в градиенты и подбор он не входит.'))
  note.setWordWrap(True);layout.addWidget(note)
  row=QHBoxLayout();self.import_button=QPushButton(ui('Подключить исправленный набор…'));self.open_button=QPushButton(ui('Открыть маску в аннотаторе'));self.report_button=QPushButton(ui('Обновить отчёт'));self.refresh_button=QPushButton(ui('Обновить состояние'))
  for w in (self.import_button,self.open_button,self.report_button,self.refresh_button):row.addWidget(w)
  layout.addLayout(row);self.summary=QLabel(ui('Набор ещё не подключён.'));self.summary.setWordWrap(True);layout.addWidget(self.summary)
  self.table=QTableWidget(0,7);self.table.setHorizontalHeaderLabels([ui('Стек'),ui('Роль'),ui('Канал'),ui('Число ID'),ui('Просмотрено'),ui('Неизв. пикс.'),ui('Разрывы Z / несвязн.')])
  self.table.setEditTriggers(QAbstractItemView.NoEditTriggers);self.table.setSelectionBehavior(QAbstractItemView.SelectRows);self.table.setSelectionMode(QAbstractItemView.SingleSelection)
  self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch);self.table.verticalHeader().setDefaultSectionSize(24);self.table.setMinimumHeight(230);layout.addWidget(self.table,3)
  self.tabs=QTabWidget();self.detail=QPlainTextEdit();self.detail.setReadOnly(True);self.report=QTextBrowser();self.report.setOpenExternalLinks(False)
  self.tabs.addTab(self.detail,ui('Дообучение и CHECK'));self.tabs.addTab(self.report,ui('Отчёт набора'));layout.addWidget(self.tabs,1)
  self.import_button.clicked.connect(self.choose);self.open_button.clicked.connect(self.open_annotation);self.table.cellDoubleClicked.connect(lambda *_:self.open_annotation())
  self.refresh_button.clicked.connect(self.refresh);self.report_button.clicked.connect(self.make_report)
  self.timer=QTimer(self);self.timer.setInterval(5000);self.timer.timeout.connect(self.refresh);self.timer.start();self.set_project(None)
 def choose(self):
  path,_=QFileDialog.getOpenFileName(self,ui('Исправленные TRAIN/CHECK · bundle.json'),'','JSON (*.json)')
  if path:self.importRequested.emit(path)
 def set_busy(self,busy):
  self.busy=busy;self.import_button.setEnabled(self.project is not None and not busy)
  self.open_button.setEnabled(self.record is not None and not busy);self.report_button.setEnabled(self.record is not None and not busy)
 def set_project(self,project):
  self.project=project;self.record=None;self.table.setRowCount(0);self.row_tasks=[];self.report.clear();self.detail.clear()
  if project:
   key=project.setting('owner_data_bundle_id','');self.record=project.get('owner_data_bundle',key) if key else None
  if self.record:
   rows=self.record['analysis']['rows'];self.table.setRowCount(len(rows));tasks=[project.get('annotation_task',tid) for tid in self.record['annotation_task_ids']]
   for i,r in enumerate(rows):
    role='TRAIN' if r['role'].startswith('TRAIN') else 'CHECK'
    self.row_tasks.append(next(t['id'] for t in tasks if t['scene_key']==r['scene_key'] and t['target']==r['target']))
    values=[r['scene_name'],role,NAMES[r['target']],str(r['IDs']),f"{r['reviewed_planes']}/{r['expected_planes']}",str(r['unknown_voxels']),f"{r['gapped_Z_IDs']} / {r['disconnected_26_IDs']}"]
    for j,value in enumerate(values):self.table.setItem(i,j,QTableWidgetItem(value))
   self.table.selectRow(0)
  self.set_busy(self.busy);self.refresh()
 def refresh(self):
  if self.project is None or not self.record:self.summary.setText(ui('Набор ещё не подключён.'));return
  try:
   status=readiness(self.project,self.record);rows=self.record['analysis']['rows'];check=[r for r in rows if r['role'].startswith('CHECK')]
   self.summary.setText(ui('Подключены 18 масок: 6 TRAIN и 12 CHECK. CHECK просмотрено {0}/108; актуальных GT {1}/12.', (sum((r['reviewed_planes'] for r in check))), (status['CHECK_references'])))
   lines=[ui('CHECK A/B/C: исходные веса + исходный сигнал / исходные веса + W / финальные поканальные модели + тот же W.'),
          ui('Точность ещё не рассчитана. CHECK не выбирает обработку, эпохи, остановку или веса.'),
          ui('TRAIN review flags сохранены как в Mac; готовность TRAIN заявлена владельцем.'),'']
   for run in status['runs']:
    names={'RUNNING':ui('выполняется'),'RESOURCE_LIMIT':ui('остановлен ограничителем ресурсов'),'COMPLETE':ui('завершён'),'PAUSED':ui('пауза'),'FAILED':ui('ошибка')}
    lines.append(ui('Запуск ')+run['run_id'][:8]+' · '+names.get(run['state'],run['state']))
    lines.append(ui('TRAIN совпадает с этим набором: ')+(ui('да') if run.get('compatible_TRAIN',{}).get('compatible') else ui('нет / не подтверждено')))
    for target,row in run.get('targets',{}).items():lines.append(NAMES[target]+ui(': {0}/2500; сохранено {1}', (row.get('update', 0)), (row.get('committed_update', 0))))
   if status.get('draft_changes'):lines.append(ui('Есть новые правки в Ubuntu. Обучение сохраняет прежний зафиксированный вход; для новых правок нужен новый набор/план.'))
   for row in status.get('model_sets',[]):lines.append(ui('Набор моделей: ')+row['origin']+' · '+row['state']+' · '+row['path'])
   if not status['runs'] and not status.get('model_sets'):lines.append(ui('Финальные реальные модели этого проекта ещё не обнаружены.'))
   lines.extend(['',ui('Флаги связности/разрывов не исправляют и не удаляют объекты. Scientific qualification не установлена.'),str(self.project.directory/self.record['path'])])
   text=join_text('\n', (lines))
   if self.detail.toPlainText()!=text:self.detail.setPlainText(text)
  except Exception as e:self.summary.setText(ui('Состояние недоступно: ')+diagnostic(e))
 def open_annotation(self):
  i=self.table.currentRow()
  if 0<=i<len(self.row_tasks):self.annotationRequested.emit(self.row_tasks[i])
 def make_report(self):
  if self.record:
   try:
    value=write_report(self.project,self.record);self.report.setSource(QUrl.fromLocalFile(value['html_path']));self.tabs.setCurrentIndex(1)
   except Exception as e:self.failed.emit(e)
