"""Page 10: bounded read-only measurements, explicit units and null reasons."""
from __future__ import annotations

from .ui_text import ui, join_text, diagnostic

import json
import html
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor,QTransform
from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QHeaderView
from .qt_text import text_value, source_text, QWidget, QLabel, QPushButton, QComboBox, QTableWidget, QTableWidgetItem, QTabWidget, QPlainTextEdit, QSpinBox, QCheckBox, QLineEdit, QTextBrowser
import numpy as np
from .core import RouteError,file_hash
from .datasets import inside
from .application import read
from .application_ui import PredictionView
from .measurements import validate_measurement_plan,verify_measurement_unit,load_measurement_input,measurement_snapshot,assert_measurement_idle
from .measurement_contract import read_report

STATE_NAMES={'DONE':ui('Завершено'),'BLOCKED':ui('Заблокировано'),'PENDING':ui('Ожидает расчёта'),'FAILED':ui('Ошибка')}
RAW_NAMES={'OBSERVED_UNCALIBRATED':ui('Нативный сигнал · без калибровки'),'PARTIAL_NATIVE_SUPPORT':ui('Частичная поддержка raw'),'UNAVAILABLE':ui('Недоступен')}
SOURCE_NAMES={'ANALYTIC_CUBOID_AND_CENSORED':ui('Фантом: полный и граничный объект'),'ANALYTIC_VALID_EMPTY':ui('Фантом: пустая маска'),'EXPECTED_MISSING_MASK':ui('Ожидаемая отсутствующая маска')}

REASONS={'NATIVE_RAW_NOT_AVAILABLE':ui('Native raw не сохранён; W не является измерительным источником'),
         'NO_COMPLETE_GUARD_REFERENCE':ui('O08: нет frozen 3D guard-эталона'),
         'OBSERVED_BOUNDARY_OR_INVALID_SUPPORT':ui('Объект обрезан наблюдаемой границей или неизвестной поддержкой'),
         'MESH_BACKGROUND_SUPPORT_UNKNOWN':ui('Окружение поверхности содержит неизвестные voxel; искусственное закрытие запрещено'),
         'MEASUREMENT_NO_OBSERVED_CORE':ui('Нет наблюдаемой core-поддержки; число объектов неизвестно'),
         'NATIVE_RAW_NONFINITE_OBSERVED':ui('NaN/Inf в наблюдаемом raw; нулём не заменяются'),
         'LOW_AXIAL_SUPPORT':ui('Менее трёх приобретённых Z с объектом'),
         'PREDICTION_NOT_AVAILABLE':ui('Нет завершённого предсказания'),
         'MISSING_SOURCE_CHANNEL':ui('Исходный канал отсутствует'),
         'MISSING_TARGET_SPECIFIC_FINAL_MODEL':ui('Нет финальной модели данного канала'),
         'BLOCKED_NORMALIZATION_PROFILE':ui('O06: модельная нормализация не квалифицирована'),
         'O15_ROUTE_NOT_QUALIFIED':ui('O15: маршрут сегментации не квалифицирован'),
         'PREDICTION_GRID_NOT_QUALIFIED':ui('Сетка предсказания не квалифицирована'),
         'MISSING_OR_STALE_COMMON_WINDOW':ui('Общее Z-окно отсутствует или устарело'),
         'WAITING_UPSTREAM_P05_PREPARATION':ui('Нет завершённой подготовки P05'),
         'PREPARATION_LINEAGE_INCOMPLETE':ui('Нет полного происхождения подготовки'),
         'PREPARATION_BINDING_MISMATCH':ui('Подготовка относится к другой редакции входов'),
         'BLOCKED_NORMALIZATION_DEGENERATE':ui('Постоянный сигнал: модельная нормализация неопределена'),
         'LOCAL_SHELL_NOT_IMPLEMENTED_AND_O09_UNQUALIFIED':ui('Локальный фон ещё не реализован; O09 не квалифицирован'),
         'UNCALIBRATED_INSTRUMENT':ui('Нет измеренного инструментального стандарта')}


def metric(value,reason=None):
    return '— · '+REASONS.get(reason,reason or ui('Недоступно')) if value is None else format(value,'.6g')


class MeasurementPage(QWidget):
    freezeRequested=Signal(object)
    executeRequested=Signal(object)
    failed=Signal(object)
    statusChanged=Signal(object)
    def __init__(self,target_names):
        super().__init__();self.project=None;self.names=target_names;self.plan=self.payload=None;self.selected=None;self.rows=[];self.arrays=None
        root=QVBoxLayout(self)
        note=QLabel(ui('Измерения неизменённых 3D-масок. Геометрия — в мкм; сигнал — только из native raw. '
                    'Guard O08, фон/калибровка O09, ткань O10 и научный QC488 ещё недоступны.'));note.setWordWrap(True);root.addWidget(note)
        row=QHBoxLayout();self.applications=QComboBox();row.addWidget(QLabel(ui('Результат шага 9')));row.addWidget(self.applications,1)
        self.freeze=QPushButton(ui('Зафиксировать измерения'));row.addWidget(self.freeze);root.addLayout(row)
        row=QHBoxLayout();self.analytic=QPushButton(ui('Аналитическая 3D-проверка · отдельный native raw'))
        self.runs=QComboBox();self.execute=QPushButton(ui('Рассчитать / продолжить'))
        for w in [self.analytic,self.runs,self.execute]:row.addWidget(w,1)
        self.new_version=QPushButton(ui('Новая версия · те же входы'));row.addWidget(self.new_version)
        root.addLayout(row)
        self.preflight=QLabel();self.preflight.setWordWrap(True);root.addWidget(self.preflight)
        self.summary=QLabel(ui('Выберите сохранённое применение либо создайте аналитическую проверку без GT.'));self.summary.setWordWrap(True);root.addWidget(self.summary)
        controls=QHBoxLayout();self.filter=QComboBox()
        for text,key in [(ui('Все единицы'),None),(ui('Завершённые'),'DONE'),(ui('Заблокированные'),'BLOCKED'),(ui('Ошибки'),'FAILED')]:self.filter.addItem(text,key)
        self.search=QLineEdit();self.search.setPlaceholderText(ui('Поиск стека или канала · состав не меняется'))
        self.page=QSpinBox();self.page.setMinimum(1);self.page.setPrefix(ui('Страница '));self.position=QLabel()
        for w in [self.filter,self.search,self.page,self.position]:controls.addWidget(w)
        root.addLayout(controls)
        self.units=QTableWidget(0,7);self.units.setHorizontalHeaderLabels([ui('Стек'),ui('Канал'),ui('Состояние'),'N intersect',ui('V core, мкм³'),'Native raw',ui('Причина')])
        self.units.setEditTriggers(QTableWidget.NoEditTriggers);self.units.setSelectionBehavior(QTableWidget.SelectRows)
        self.units.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);self.units.horizontalHeader().setStretchLastSection(True)
        self.units.setMaximumHeight(220);root.addWidget(self.units)
        self.views=QTabWidget();root.addWidget(self.views,1)
        objects=QWidget();layout=QVBoxLayout(objects)
        self.object_info=QLabel(ui('Выберите единицу. ID и маски доступны только для чтения.'));self.object_info.setWordWrap(True);layout.addWidget(self.object_info)
        pages=QHBoxLayout();self.object_page=QSpinBox();self.object_page.setRange(1,1);self.object_page.setPrefix(ui('Объекты · страница '));self.object_position=QLabel();pages.addWidget(self.object_page);pages.addWidget(self.object_position,1);self.find_id=QLineEdit();self.find_id.setPlaceholderText('3D ID');self.find_id.setMaximumWidth(130);self.go_id=QPushButton(ui('Перейти к ID'));pages.addWidget(self.find_id);pages.addWidget(self.go_id);layout.addLayout(pages)
        self.objects=QTableWidget(0,8);self.objects.setHorizontalHeaderLabels(['ID',ui('Core, мкм³'),ui('Контекст, мкм³'),ui('Полнота'),'Z','RAW mean core',ui('Mesh, мкм²'),ui('Guard / причина')])
        self.objects.setEditTriggers(QTableWidget.NoEditTriggers);self.objects.setSelectionBehavior(QTableWidget.SelectRows)
        self.objects.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents);self.objects.horizontalHeader().setStretchLastSection(True)
        self.objects.setMaximumHeight(170);layout.addWidget(self.objects)
        self.mesh_info=QLabel(ui('Поверхность: нет выбранного объекта'));self.mesh_info.setWordWrap(True);layout.addWidget(self.mesh_info)
        self.object_page.valueChanged.connect(self.render_objects)
        row=QHBoxLayout();self.z=QSpinBox();self.z.setMinimum(1);self.z.setMaximum(1)
        self.only=QCheckBox(ui('Только выбранный ID'));self.only.setChecked(True);self.ids=QCheckBox('ID');self.ids.setChecked(True)
        self.plane=QLabel(ui('Приобретённый Z · без интерполяции'))
        for w in [QLabel(ui('Слой контекста')),self.z,self.only,self.ids,self.plane]:row.addWidget(w)
        layout.addLayout(row);self.image=PredictionView();layout.addWidget(self.image,1)
        self.views.addTab(objects,ui('Объекты и положение'))
        self.details=QPlainTextEdit();self.details.setReadOnly(True);self.views.addTab(self.details,ui('Метрики и причины · JSON'))
        self.report=QTextBrowser();self.report.setOpenExternalLinks(False);self.report.setStyleSheet('font-size: 11pt;');self.views.addTab(self.report,ui('Отчёт и файлы'))
        self.freeze.clicked.connect(lambda:self.freezeRequested.emit({'application':self.applications.currentData()}))
        self.analytic.clicked.connect(lambda:self.freezeRequested.emit({'analytic':True}))
        self.new_version.clicked.connect(lambda:self.freezeRequested.emit({'previous':self.runs.currentData()}))
        self.go_id.clicked.connect(self.locate_id);self.find_id.returnPressed.connect(self.locate_id)
        self.execute.clicked.connect(lambda:self.executeRequested.emit(self.runs.currentData()))
        self.runs.currentIndexChanged.connect(self.refresh)
        self.filter.currentIndexChanged.connect(self.reset_page);self.search.textChanged.connect(self.reset_page);self.page.valueChanged.connect(self.render_units)
        self.units.currentCellChanged.connect(self.select_unit);self.objects.currentCellChanged.connect(self.select_object)
        self.z.valueChanged.connect(self.render_plane);self.only.toggled.connect(self.render_plane);self.ids.toggled.connect(self.render_plane)
        self.set_project(None)

    def set_project(self,project):
        changed=project is not self.project;self.project=project
        chosen=self.applications.currentData();self.applications.blockSignals(True);self.applications.clear()
        if project:
            for r in sorted(project.list('project_application'),key=lambda r:r['created_at']):
                self.applications.addItem(r['id'][:8]+' · '+(ui('SYN · полный Cellpose') if r['scope'].startswith('ENGINEERING') else ui('Реальный состав')),r['path'])
        i=self.applications.findData(chosen);self.applications.setCurrentIndex(i if i>=0 else self.applications.count()-1);self.applications.blockSignals(False)
        self.freeze.setEnabled(bool(project and self.applications.count()));self.analytic.setEnabled(project is not None)
        selected=None if changed else self.runs.currentData();self.runs.blockSignals(True);self.runs.clear()
        if project:
            for r in sorted(project.list('measurement_run'),key=lambda r:r['created_at']):
                self.runs.addItem((ui('АНАЛИТИКА · ') if r['analytic'] else ui('ПРИМЕНЕНИЕ · '))+r['id'][:8],r['path'])
        i=self.runs.findData(selected);self.runs.setCurrentIndex(i if i>=0 else self.runs.count()-1);self.runs.blockSignals(False);self.refresh()

    def refresh(self,*_):
        self.plan=self.payload=None;self.execute.setEnabled(False);self.new_version.setEnabled(False);self.preflight.clear();self.clear_selection();self.units.setRowCount(0);self.report.clear()
        try:
            relative=self.runs.currentData()
            if self.project is None or not relative:
                self.summary.setText(ui('Нет версии измерений. Зафиксируйте результат шага 9 или создайте аналитическую проверку.'));return
            root=inside(self.project.directory,relative);plan=read(root/'plan.json');validate_measurement_plan(plan,executing=False)
            if root.name!=plan['run_id']:raise RouteError('MEASUREMENT_PLAN_CHANGED',ui('Не совпала версия измерений.'))
            actual,counts,ledger=measurement_snapshot(root,plan);self.plan=plan;state={'state':actual}
            self.new_version.setEnabled(True)
            try:
                validate_measurement_plan(plan);assert_measurement_idle(root)
                if plan['project_id']!=self.project.meta('id'):raise RouteError('MEASUREMENT_PROJECT_CHANGED',ui('Версия принадлежит прежней копии проекта.'))
                self.execute.setEnabled(True);self.preflight.setText(ui('Продолжение проверяет входы и готовые единицы. Открытие страницы расчёт не запускает.'))
            except RouteError as error:
                self.preflight.setText(ui('Только просмотр · ')+diagnostic(error)+ui(' Для расчёта создайте новую версию с теми же входами.'))
            if (root/'report_commit.json').exists():
                try:self.payload,report_folder,aliases=read_report(root,plan,ledger)
                except RouteError as error:
                    if error.code!='MEASUREMENT_REPORT_STALE':raise
                    self.preflight.setText(self.preflight.text()+ui(' Отчёт недоступен: ')+diagnostic(error))
                    self.summary.setText(ui('{0} · {1} · завершено {2}/{3}; отчёт требует восстановления', (root.name[:8]), (actual), (counts['DONE']), (counts['expected'])))
                    self.reset_page();return
                if aliases:self.preflight.setText(self.preflight.text()+ui(' Экспортные копии повреждены/не завершены: ')+join_text(', ', (aliases))+ui('. Immutable отчёт проверен; продолжение восстановит копии.'))
                c=self.payload['counts'];title=ui('{0} · {1} · завершено {2}/{3}, заблокировано {4}, ошибок {5}', (root.name[:8]), (state['state']), (c['DONE']), (c['expected']), (c['BLOCKED']), (c['FAILED']))
                self.summary.setText(title+ui(' · инженерные измерения; модель C не квалифицирована; n=')+str(plan['biological_n']))
                available=self.payload['metric_coverage']['whole_core_raw_units']['numeric']
                coverage=self.payload['metric_coverage']
                labels={'geometry_units':ui('Геометрия · единицы'),'whole_core_raw_units':ui('Сигнал полного core · единицы'),
                        'object_core_raw':ui('Сигнал объектов в core'),'object_context_raw':ui('Сигнал объектов в контексте'),
                        'surface_objects':ui('Поверхность · объекты'),'mesh_artifacts':ui('Сохранённые mesh · объекты'),'guarded_objects':ui('Guard-когорта · объекты'),'net_objects':ui('Net-сигнал · объекты')}
                text='<h2>'+html.escape(title)+ui('</h2><p>Наблюдаемые инженерные измерения. Модель C и научная квалификация не подтверждены.</p>')
                text+=ui('<table cellpadding="6" border="1"><tr><th>Показатель</th><th>Числовых / знаменатель</th><th>Ограничение</th></tr>')
                for key,v in coverage.items():
                    reason=REASONS.get(v.get('reason'),v.get('reason') or '—')
                    denominator=str(v['expected']) if 'expected' in v else str(v['expected_intersect_objects'])+ui(' наблюдаемых')
                    text+='<tr><td>'+html.escape(labels.get(key,key))+'</td><td>'+str(v['numeric'])+' / '+denominator+'</td><td>'+html.escape(reason)+'</td></tr>'
                text+=ui('</table><p><b>Знаменатели.</b> Для единиц — весь замороженный состав; для объектов — только известные ID в завершённых единицах. ')
                missing=c['expected']-c['DONE']
                if missing:text+=ui('В остальных {0} единицах число объектов неизвестно (UNKNOWN), а не равно нулю. ', (missing))
                text+=ui('</p><p><b>Смысл величин.</b> Core и контекст измеряются отдельно. Объекты, сцены и сечения не увеличивают biological n. ')
                text+=ui('При неизвестном перекрытии полей число уникальных клеток не установлено. Для сигнала W/V не заменяют native raw.</p>')
                text+=ui('<p><b>Ещё недоступно.</b> Guard O08; локальный фон, линейность и стандарты O09; тканевая область O10. ')
                text+=ui('QC488, split/merge и сравнение A/B/C не выполнялись.</p><h3>Сохранённые файлы</h3>')
                text+=join_text('', ('<p>'+html.escape(str((root if n=='plan.json' else report_folder)/n))+'</p>' for n in ['report.json','report.html','objects.csv','plan.json']))
                text+=ui('<p>Хэши и происхождение: plan.json и report_commit.json. Полный отчёт сохранён отдельной неизменяемой версией.</p>')
                self.report.setHtml(text)
            else:
                self.summary.setText(root.name[:8]+' · '+state['state']+ui(' · ожидаемых единиц ')+str(len(plan['units']))+ui('; расчёт ещё не завершён'))
            self.reset_page()
        except Exception as error:
            self.plan=self.payload=None;self.summary.setText(ui('Недоступная версия: ')+diagnostic(error));self.execute.setEnabled(False)
        finally:self.statusChanged.emit(source_text(self.summary))

    def reset_page(self,*_):
        self.page.blockSignals(True);self.page.setValue(1);self.page.blockSignals(False);self.render_units()

    def render_units(self,*_):
        self.clear_selection();self.units.blockSignals(True);self.units.setRowCount(0)
        if not self.plan:self.units.blockSignals(False);return
        root=inside(self.project.directory,self.runs.currentData());ledger=read(root/'ledger.json')
        entries={v['key']:v for v in (self.payload or {}).get('units',[])}
        query=self.search.text().casefold();selected=self.filter.currentData()
        visible=[u for u in self.plan['units'] if (not selected or ledger['units'][u['key']]['state']==selected)
                 and (not query or query in (u['name']+' '+SOURCE_NAMES.get(u['name'],'')+' '+u['target']+' '+self.names.get(u['target'],'')).casefold())]
        pages=max(1,(len(visible)+24)//25);self.page.blockSignals(True);self.page.setMaximum(pages);self.page.blockSignals(False)
        start=(self.page.value()-1)*25;shown=visible[start:start+25];self.units.setRowCount(len(shown))
        for i,u in enumerate(shown):
            status=ledger['units'][u['key']];v=entries.get(u['key'],{});s=v.get('summary',{});g=s.get('geometry',{});raw=s.get('raw',{})
            reasons=status.get('reasons',[]) or ([raw['reason']] if raw.get('reason') else [])
            values=[SOURCE_NAMES.get(u['name'],u['name']),self.names.get(u['target'],u['target']),STATE_NAMES.get(status['state'],status['state']),g.get('N_intersect','—'),g.get('V_full_um3','—'),
                    RAW_NAMES.get(raw.get('state'),raw.get('state','—')),join_text('; ', (REASONS.get(r,r) for r in reasons))]
            for j,x in enumerate(values):
                item=QTableWidgetItem(text_value(x));item.setData(Qt.UserRole,u['key']);item.setToolTip(text_value(x));self.units.setItem(i,j,item)
        self.position.setText(ui('Показано {0} из {1}; ожидается {2}', (len(shown)), (len(visible)), (len(self.plan['units']))))
        self.units.blockSignals(False)
        if shown:self.units.setCurrentCell(0,0)

    def clear_selection(self):
        self.selected=None;self.rows=[];self.arrays=None;self.objects.setRowCount(0);self.image.clear_image();self.details.clear();self.mesh_info.setText(ui('Поверхность: нет выбранного объекта'))
        self.objects.setHorizontalHeaderItem(5,QTableWidgetItem('RAW mean core'));self.object_position.setText(ui('Нет выбранных объектов'))
        self.object_info.setText(ui('Выберите завершённую единицу. Неполный состав остаётся в знаменателе.'))

    def select_unit(self,row,*_):
        self.clear_selection()
        if row<0 or not self.plan or not self.units.item(row,0):return
        key=self.units.item(row,0).data(Qt.UserRole);u=next(u for u in self.plan['units'] if u['key']==key);self.selected=u
        root=inside(self.project.directory,self.runs.currentData());_,_,ledger=measurement_snapshot(root,self.plan);entry=ledger['units'][key]
        if entry['state']!='DONE':self.details.setPlainText(json.dumps(entry,ensure_ascii=False,indent=2));return
        try:
            root=inside(self.project.directory,self.runs.currentData());summary,rows=verify_measurement_unit(root/'units'/key,u,self.plan['plan_id'],expected_commit=entry['commit_sha256'])
            labels,support,raw,raw_support,native=load_measurement_input(self.project.directory,u)
            self.arrays=(labels,raw,native);self.rows=rows
            self.object_info.setText(ui('{0} · объектов в core: {1} · ', (SOURCE_NAMES.get(u['name'], u['name'])), (len(rows)))+(ui('Аналитические маски без модели') if u['source_kind']=='ANALYTIC_FIXTURE' else ui('Сохранённые предсказания модели'))+' · RAW: '+
                                    (REASONS.get(summary['raw'].get('reason'),RAW_NAMES.get(summary['raw'].get('state'),summary['raw'].get('state','—'))))+
                                    (' · '+summary['raw']['unit'] if summary['raw'].get('unit') else '')+
                                    ui(' · guard O08: недоступен; только наблюдаемые формы'))
            self.z.setMaximum(labels.shape[0]);self.z.setValue(1)
            self.object_page.blockSignals(True);self.object_page.setValue(1);self.object_page.blockSignals(False)
            self.objects.setHorizontalHeaderItem(5,QTableWidgetItem('RAW mean core'+(', '+summary['raw']['unit'] if summary['raw'].get('unit') else ui(' · недоступен'))))
            self.render_objects()
            self.details.setPlainText(json.dumps(summary,ensure_ascii=False,indent=2))
            if rows:self.objects.setCurrentCell(0,0);self.select_object(0)
            else:self.render_plane()
        except Exception as error:self.clear_selection();self.details.setPlainText(ui('Недоступны исходные/committed артефакты: ')+diagnostic(error))

    def render_objects(self,*_):
        rows=self.rows
        self.object_page.blockSignals(True);self.object_page.setMaximum(max(1,(len(rows)+99)//100));self.object_page.blockSignals(False)
        start=(self.object_page.value()-1)*100;shown=rows[start:start+100]
        self.objects.blockSignals(True);self.objects.setRowCount(len(shown))
        for i,o in enumerate(shown):
            f=o['fluorescence'];r=f.get('core') or {};m=o['surface']
            vals=[o['id'],metric(o['core']['volume_um3']),metric(o['context']['volume_um3']),
                  ui('Полный в контексте') if o['observed_complete'] else ui('Наблюдаемый фрагмент'),len(o['context']['occupied_source_z']),
                  metric(r.get('mean'),f.get('reason')),metric(m['area_um2'],m.get('reason')),'— · O08']
            for j,v in enumerate(vals):
                item=QTableWidgetItem(text_value(v));item.setToolTip(text_value(v));self.objects.setItem(i,j,item)
        self.objects.blockSignals(False)
        self.object_position.setText(ui('{0}–{1} из {2}; полный реестр сохранён', (start + 1 if shown else 0), (start + len(shown)), (len(rows))))
        if shown:self.objects.setCurrentCell(0,0)


    def locate_id(self):
        text=self.find_id.text().strip()
        if not text.isdecimal() or not 0<int(text)<2**32:self.mesh_info.setText(ui('Нужен целый 3D ID от1 до4294967295.'));return
        index=next((i for i,o in enumerate(self.rows) if o['id']==int(text)),None)
        if index is None:self.mesh_info.setText(ui('ID не найден в выбранной единице. Полный реестр и фильтры сохранены.'));return
        self.object_page.setValue(index//100+1);self.objects.setCurrentCell(index%100,0);self.select_object(index%100)

    def select_object(self,row,*_):
        if row<0:return
        row+=(self.object_page.value()-1)*100
        if not self.rows or row<0 or row>=len(self.rows):return
        o=self.rows[row];z=o['context']['occupied_source_z'][0];artifact=o['surface'].get('artifact')
        if artifact:
            root=inside(self.project.directory,self.runs.currentData());path=root/'units'/self.selected['key']/artifact['path']
            self.mesh_info.setText(ui('Mesh ID{0} · XYZ/мкм · {1} вершин, {2} треугольников · Vmesh={3:.6g} мкм³ ≠ voxel volume.',
                                       (o['id']), (o['surface']['vertices']), (o['surface']['faces']), (o['surface']['enclosed_volume_um3'])))
            self.mesh_info.setToolTip(str(path)+'\nSHA256 '+artifact['sha256'])
        else:self.mesh_info.setText(ui('Поверхность: ')+REASONS.get(o['surface'].get('reason'),o['surface'].get('reason') or ui('Прежняя версия без mesh-файла; создайте новую версию.')))
        self.z.setValue(self.selected['grid']['context_source_z'].index(z)+1)
        self.details.setPlainText(json.dumps(o,ensure_ascii=False,indent=2));self.render_plane()

    def render_plane(self,*_):
        if self.arrays is None or self.selected is None:return
        labels,raw,native=self.arrays;i=self.z.value()-1;plane=labels[i];selected_row=self.objects.currentRow();row=selected_row+(self.object_page.value()-1)*100 if selected_row>=0 else -1
        if self.only.isChecked() and 0<=row<len(self.rows):plane=np.where(plane==self.rows[row]['id'],plane,0)
        # Geometric label thumbnail only. Native values are in numeric tables; no W→RAW conversion exists.
        image=np.full(plane.shape,.12,np.float32);image[labels[i]>0]=.35
        self.image.display(image,plane,True,self.ids.isChecked())
        dz,sy,sx=self.selected['grid']['spacing_zyx_um']
        for item in self.image.graphics.items():
            p=item.pos();item.setPos(p.x()*sx,p.y()*sy);item.setTransform(QTransform().scale(sx,sy))
        self.image.setSceneRect(0,0,plane.shape[1]*sx,plane.shape[0]*sy);self.image.fitInView(self.image.sceneRect(),Qt.KeepAspectRatio)
        z=self.selected['grid']['context_source_z'][i]
        domain='CORE' if z in self.selected['grid']['core_source_z'] else ui('НАБЛЮДАЕМЫЙ HALO')
        self.plane.setText(ui('{0} · Source Z={1} (0-based) · центр {2:g} мкм · XY {3:g}×{4:g} мкм · маски', (domain), (z), (self.selected['grid']['origin_xyz_um'][2] + (z + 0.5) * dz), (sx), (sy)))
