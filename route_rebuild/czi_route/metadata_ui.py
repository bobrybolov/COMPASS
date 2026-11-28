"""Read-only scoped metadata table. Raw values and reasons remain accessible."""

from .ui_text import ui, join_text
import json
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView, QSplitter
from .qt_text import text_value, QDialog, QLabel, QLineEdit, QCheckBox, QTableWidget, QTableWidgetItem, QPlainTextEdit, QTabWidget, QWidget, QPushButton

STATES={'RECORDED':ui('Присутствует'),'ABSENT':ui('Отсутствует'),'EMPTY':ui('Присутствует, пустое'),
        'NOT_XML_FIELD':ui('Бинарное / производное поле')}
LABELS={'scale_x':ui('Физический шаг X'),'scale_y':ui('Физический шаг Y'),'scale_z':ui('Физический шаг Z'),
        'binary_dimension_ranges':ui('Диапазоны измерений CZI'),'binary_pixel_type':ui('Тип пикселя')}

class MetadataDialog(QDialog):
 def __init__(self,scene,file_record,parent=None):
  super().__init__(parent);self.resize(1200,820);self.setWindowTitle(ui('Метаданные · значения, происхождение и пропуски'))
  self.fields=(file_record or {}).get('field_dictionary',{});self.keys=list(self.fields)
  layout=QVBoxLayout(self);name=scene.get('file_name','')+' · '+scene.get('name','')
  note=QLabel(name+ui(' · исходные метаданные; сцены не увеличивают biological n.'));note.setWordWrap(True);layout.addWidget(note)
  tabs=QTabWidget();layout.addWidget(tabs,1);page=QWidget();body=QVBoxLayout(page)
  row=QHBoxLayout();self.search=QLineEdit();self.search.setPlaceholderText(ui('Найти поле, значение, единицы или источник…'))
  self.missing=QCheckBox(ui('Только отсутствующие / пустые'));row.addWidget(self.search,1);row.addWidget(self.missing);body.addLayout(row)
  self.count=QLabel();body.addWidget(self.count);split=QSplitter(Qt.Vertical)
  self.table=QTableWidget(len(self.keys),6);self.table.setHorizontalHeaderLabels([ui('Поле'),ui('Значение'),ui('Состояние'),ui('Область источника'),ui('Единицы / правило'),ui('Источник / причина')])
  self.table.setEditTriggers(QTableWidget.NoEditTriggers);self.table.setSelectionBehavior(QTableWidget.SelectRows)
  self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive);self.table.horizontalHeader().setStretchLastSection(True)
  for col,width in enumerate([185,180,160,150,210,290]):self.table.setColumnWidth(col,width)
  self.detail=QPlainTextEdit();self.detail.setReadOnly(True);split.addWidget(self.table);split.addWidget(self.detail);split.setSizes([500,180]);body.addWidget(split,1)
  for i,key in enumerate(self.keys):
   value=self.fields[key];values=value.get('values',[])
   if any(isinstance(v,dict) for v in values):
    display=ui('{0} записей по плоскостям; подробности ниже', (len(values))) if value.get('scope')=='subblock / plane' else ui('{0} структурированных записей; подробности ниже', (len(values)))
   else:display=join_text('; ', (str(v) if v!='' else ui('⟨пустая строка⟩') for v in values)) or '—'
   columns=[LABELS.get(key,key),display,STATES.get(value.get('state'),value.get('state',ui('Неизвестно'))),
            value.get('scope','—'),value.get('unit_policy','—'),value.get('reason') or value.get('source_path','—')]
   for j,v in enumerate(columns):
    item=QTableWidgetItem(text_value(v));item.setToolTip(key+'\n'+str(v));self.table.setItem(i,j,item)
  self.search.textChanged.connect(self.filter);self.missing.toggled.connect(self.filter);self.table.currentCellChanged.connect(self.select)
  tabs.addTab(page,ui('76 полей и поиск'))
  raw=QPlainTextEdit();raw.setReadOnly(True)
  provenance=({k:file_record.get(k) for k in ['id','path','identity','content_sha256','metadata_sha256']} if file_record else
              {'state':'NATIVE_SOURCE_NOT_IMPORTED','reason':ui('Добавьте исходный CZI для полного извлечения полей.')})
  raw.setPlainText(json.dumps({'scene':scene,'source_file':provenance,'76_fields':self.fields or None,
                              'channels':(file_record or {}).get('channels'),'reader':(file_record or {}).get('reader')},ensure_ascii=False,indent=2))
  tabs.addTab(raw,ui('Исходный JSON / происхождение'));close=QPushButton(ui('Закрыть'));close.clicked.connect(self.accept);layout.addWidget(close)
  self.filter()
  if self.keys:self.table.setCurrentCell(0,0)
 def filter(self,*_):
  query=self.search.text().casefold().strip();visible=[]
  for i,key in enumerate(self.keys):
   value=self.fields[key];text=key+' '+json.dumps(value,ensure_ascii=False)+' '+self.table.item(i,0).text()
   show=(not query or query in text.casefold()) and (not self.missing.isChecked() or value.get('state') in ('ABSENT','EMPTY'))
   self.table.setRowHidden(i,not show)
   if show:visible.append(i)
  self.count.setText(ui('Показано {0} из {1} полей. Пустое значение и отсутствие различаются.', (len(visible)), (len(self.keys))) if self.keys else ui('Исходный CZI не импортирован; полный словарь пока недоступен.'))
  if not visible:self.table.clearSelection();self.detail.clear()
  elif self.table.currentRow() not in visible:self.table.setCurrentCell(visible[0],0)
 def select(self,*_):
  i=self.table.currentRow()
  if 0<=i<len(self.keys) and not self.table.isRowHidden(i):
   key=self.keys[i];self.detail.setPlainText(key+'\n'+json.dumps(self.fields[key],ensure_ascii=False,indent=2))

def rating_coverage(row):
 """Presentation only: keep whole acquired-stack and selected-core support separate."""
 def text(key):
  d=row.get(key,{}).get('distribution',{})
  return str(d.get('numeric_count','?'))+'/'+str(d.get('expected_count','?'))
 return 'Q Z: '+text('full')+'; core H: '+text('window')
